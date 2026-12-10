import math

import pytest
import structlog

from app import tasks
from app.catalogs import layer1
from app.lib.storage import postgres
from app.specs import fieldapi as fieldapi_spec
from app.tasks import layer2_import_distance
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


class _FakeDistance:
    def __init__(self) -> None:
        self.redshifts: list[float] = []

    def sample_sfd_ebv(self, coordinates: list[object]) -> list[float]:
        return [0.0 for _ in coordinates]

    def calculate_cf4pp_distance(
        self, targets: list[fieldapi_spec.DistanceTarget]
    ) -> list[list[fieldapi_spec.DistanceSolution]]:
        self.redshifts = [target.z for target in targets]
        results: list[list[fieldapi_spec.DistanceSolution]] = []
        for target in targets:
            if target.z > 0.02:
                results.append(
                    [
                        fieldapi_spec.DistanceSolution(distance_mpc=8.0, e_distance_mpc=1.0),
                        fieldapi_spec.DistanceSolution(distance_mpc=20.0, e_distance_mpc=2.0),
                    ]
                )
            else:
                results.append([fieldapi_spec.DistanceSolution(distance_mpc=12.0, e_distance_mpc=1.5)])
        return results


def _seed_redshift(storage: postgres.PgStorage, table_name: str, record_id: str, pgc: int, cz: float) -> None:
    layer_seed.register_records(storage, table_name, [record_id])
    layer_seed.register_pgcs(storage, [pgc])
    layer_seed.upsert_pgc(storage, {record_id: pgc})
    layer_seed.save_structured_data(
        storage,
        layer1.RedshiftCatalogObject.layer1_table(),
        ["cz", "e_cz"],
        [record_id],
        [[cz, 15.0]],
        conflict_keys=layer1.RedshiftCatalogObject.layer1_primary_keys(),
    )
    storage.exec(
        "INSERT INTO layer2.objects (pgc, name, ra, dec) VALUES (%s, %s, %s, %s)",
        params=[pgc, f"PGC {pgc}", 171.14, 12.67],
    )
    storage.exec(
        "INSERT INTO layer2.cz (pgc, cz, e_cz) VALUES (%s, %s, %s)",
        params=[pgc, cz, 15.0],
    )


def test_import_distance_saves_direct_and_single_cf4pp_root(
    pg_storage: PostgresTestStorage,
) -> None:
    storage = pg_storage.get_storage()
    layer_seed.create_table(
        storage, "test_distance_import", layer_seed.create_bibliography(storage, "distbib", 2000, ["test"], "test")
    )
    storage.exec(
        """
        INSERT INTO distance.methods (id, indicator, title)
        VALUES ('TRGB', 'standard candle', 'TRGB'), ('CF4++', 'redshift', 'CF4++')
        ON CONFLICT (id) DO NOTHING
        """
    )
    storage.exec(
        """
        INSERT INTO distance.calibrations (id, method_id, scatter)
        VALUES ('trgb-test', 'TRGB', 0.1)
        ON CONFLICT (id) DO NOTHING
        """
    )
    layer_seed.register_records(storage, "test_distance_import", ["d9201"])
    layer_seed.register_pgcs(storage, [9201, 9205])
    layer_seed.upsert_pgc(storage, {"d9201": 9201})
    layer_seed.save_structured_data(
        storage,
        "distance.data",
        ["modulus", "em_modulus", "ep_modulus", "calib_id"],
        ["d9201"],
        [[30.0, 0.2, 0.2, "trgb-test"]],
        conflict_keys=layer1.DistanceCatalogObject.layer1_primary_keys(),
    )
    storage.exec(
        "INSERT INTO layer2.objects (pgc, name, ra, dec) VALUES (%s, %s, %s, %s)",
        params=[9201, "PGC 9201", 171.14, 12.67],
    )
    storage.exec(
        "INSERT INTO layer2.cz (pgc, cz, e_cz) VALUES (%s, %s, %s)",
        params=[9201, 1000.0, 15.0],
    )
    _seed_redshift(storage, "test_distance_import", "z9202", 9202, 1000.0)
    _seed_redshift(storage, "test_distance_import", "z9203", 9203, 9000.0)
    _seed_redshift(storage, "test_distance_import", "z9204", 9204, 30000.0)
    storage.exec(
        "INSERT INTO layer2.distance (pgc, method, d, e_d) VALUES (%s, 'CF4++', 5, 1), (%s, 'TRGB', 4, 0.5)",
        params=[9204, 9205],
    )

    fake = _FakeDistance()
    task = layer2_import_distance.Layer2ImportDistanceTask(structlog.get_logger(), silent=True)
    task.prepare(tasks.Config(storage=pg_storage.config))
    task.fieldapi_client = fake
    try:
        task.run()
    finally:
        task.cleanup()

    rows = storage.query("SELECT pgc, method, d, e_d FROM layer2.distance ORDER BY pgc")
    by_pgc = {int(row["pgc"]): row for row in rows}
    assert set(by_pgc) == {9201, 9202}

    sigma = 0.2
    expected_error = 10.0 * math.sinh((math.log(10.0) / 5.0) * sigma)
    assert str(by_pgc[9201]["method"]) == "TRGB"
    assert float(by_pgc[9201]["d"]) == pytest.approx(10.0)
    assert float(by_pgc[9201]["e_d"]) == pytest.approx(expected_error)
    assert str(by_pgc[9202]["method"]) == "CF4++"
    assert float(by_pgc[9202]["d"]) == pytest.approx(12.0)
    assert float(by_pgc[9202]["e_d"]) == pytest.approx(1.5)
    assert not any(abs(redshift - 30000.0 / 299792.458) < 0.01 for redshift in fake.redshifts)
