import datetime
from collections.abc import Generator
from unittest import mock

import numpy as np
import pytest
import structlog
from astropy import units as u

from app import tasks
from app.catalogs import layer1, layer2
from app.lib.physics import photometry as phys
from app.lib.storage import postgres
from app.tasks import (
    layer2_common,
    layer2_import,
    layer2_import_corrected_photometry,
    layer2_import_photometry,
    repository,
)
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


@pytest.fixture(scope="module")
def storage(pg_storage: PostgresTestStorage) -> postgres.PgStorage:
    return pg_storage.get_storage()


@pytest.fixture(scope="module")
def repo(storage: postgres.PgStorage) -> repository.Repository:
    return repository.Repository(storage, structlog.get_logger())


@pytest.fixture(scope="module")
def layer2_import_task(pg_storage: PostgresTestStorage) -> Generator[layer2_import.Layer2ImportTask]:
    task = layer2_import.Layer2ImportTask(structlog.get_logger())
    task.prepare(tasks.Config(storage=pg_storage.config))
    task.fieldapi_client = _ConstantEbv()
    yield task
    task.cleanup()


class _ConstantEbv:
    def sample_sfd_ebv(self, coordinates: list[object]) -> list[float]:
        return [0.01 for _ in coordinates]

    def calculate_cf4pp_distance(self, targets: list[object]) -> list[list[float]]:
        return [[] for _ in targets]


def _get_table(storage: postgres.PgStorage, table_name: str) -> int:
    bib_id = layer_seed.create_bibliography(storage, "123456", 2000, ["test"], "test")
    return layer_seed.create_table(storage, table_name, bib_id)


def _object_row(storage: postgres.PgStorage, pgc: int) -> dict | None:
    rows = storage.query(
        "SELECT name, objtype, ra, e_ra, dec, e_dec FROM layer2.objects WHERE pgc = %s",
        params=[pgc],
    )
    if not rows:
        return None
    return rows[0]


def _import_two_catalogs(
    storage: postgres.PgStorage,
    layer2_import_task: layer2_import.Layer2ImportTask,
) -> None:
    _ = _get_table(storage, "test_import_two_catalogs")
    layer_seed.register_records(
        storage,
        "test_import_two_catalogs",
        ["123", "124"],
    )
    layer_seed.register_pgcs(storage, [1234, 1245])
    layer_seed.upsert_pgc(storage, {"123": 1234, "124": 1245})
    layer_seed.save_structured_data(
        storage,
        "icrs.data",
        ["ra", "e_ra", "dec", "e_dec"],
        ["123", "124"],
        [[12, 0.2, 13, 0.2], [14, 0.2, 15, 0.2]],
    )
    layer_seed.save_structured_data(
        storage,
        "designation.data",
        ["design"],
        ["123", "124"],
        [["test1"], ["test2"]],
        conflict_keys=layer1.DesignationCatalogObject.layer1_primary_keys(),
    )

    layer2_import_task.run()


def test_import_two_catalogs(
    storage: postgres.PgStorage,
    layer2_import_task: layer2_import.Layer2ImportTask,
) -> None:
    _import_two_catalogs(storage, layer2_import_task)

    obj = _object_row(storage, 1234)
    assert obj is not None
    assert obj["name"] == "test1"
    assert float(obj["ra"]) == pytest.approx(12)
    assert float(obj["e_ra"]) == pytest.approx(0.2)
    assert float(obj["dec"]) == pytest.approx(13)
    assert float(obj["e_dec"]) == pytest.approx(0.2)


def test_updated_objects(
    storage: postgres.PgStorage,
    repo: repository.Repository,
    layer2_import_task: layer2_import.Layer2ImportTask,
) -> None:
    _import_two_catalogs(storage, layer2_import_task)
    _ = _get_table(storage, "test_updated_objects")
    layer_seed.register_records(
        storage,
        "test_updated_objects",
        ["125", "126"],
    )
    layer_seed.upsert_pgc(storage, {"125": 1234, "126": 1234})

    last_update_dt = repo.get_last_update_time(layer2.Catalog.OBJECTS)

    layer_seed.save_structured_data(
        storage,
        "designation.data",
        ["design"],
        ["125", "126"],
        [["test3"], ["test3"]],
        conflict_keys=layer1.DesignationCatalogObject.layer1_primary_keys(),
    )

    layer2_import_task.run()

    new_last_update_dt = repo.get_last_update_time(layer2.Catalog.OBJECTS)
    assert new_last_update_dt > last_update_dt

    obj = _object_row(storage, 1234)
    assert obj is not None
    assert obj["name"] == "test3"


def test_layer1_only_update_recalculates_layer2(
    storage: postgres.PgStorage,
    repo: repository.Repository,
    layer2_import_task: layer2_import.Layer2ImportTask,
) -> None:
    _import_two_catalogs(storage, layer2_import_task)

    last_update_dt = repo.get_last_update_time(layer2.Catalog.OBJECTS)

    layer_seed.save_structured_data(
        storage,
        "icrs.data",
        ["ra", "e_ra", "dec", "e_dec"],
        ["123"],
        [[22.0, 0.2, 23.0, 0.2]],
    )

    layer2_import_task.run()

    new_last_update_dt = repo.get_last_update_time(layer2.Catalog.OBJECTS)
    assert new_last_update_dt > last_update_dt

    obj = _object_row(storage, 1234)
    assert obj is not None
    assert obj["name"] == "test1"
    assert float(obj["ra"]) == pytest.approx(22.0)
    assert float(obj["e_ra"]) == pytest.approx(0.2)
    assert float(obj["dec"]) == pytest.approx(23.0)
    assert float(obj["e_dec"]) == pytest.approx(0.2)


def test_watermark_dry_run_and_late_change_log(
    storage: postgres.PgStorage,
    repo: repository.Repository,
    layer2_import_task: layer2_import.Layer2ImportTask,
) -> None:
    dry = layer2_import.Layer2ImportTask(structlog.get_logger(), dry_run=True, silent=True)
    dry.pg_storage = storage
    dry.repository = repo
    dry.fieldapi_client = _ConstantEbv()
    before = repo.get_last_update_time(layer2.Catalog.OBJECTS)
    storage.exec("INSERT INTO common.pgc_changes (pgc, changed_at) VALUES (1, TIMESTAMP '1971-01-01')")
    dry.run()
    assert repo.get_last_update_time(layer2.Catalog.OBJECTS) == before
    assert storage.query_one("SELECT count(*) AS n FROM common.pgc_changes WHERE pgc = 1")["n"] == 1

    run_start = datetime.datetime(2030, 5, 1, 12, 0, 0, tzinfo=datetime.UTC)
    with mock.patch.object(layer2_import_task.repository, "get_database_time", return_value=run_start):
        layer2_import_task.run()
    expected = (run_start - layer2_common.WATERMARK_SAFETY_MARGIN).replace(tzinfo=None)
    for catalog in layer2_import.CATALOG_TASKS:
        layer2_catalog = layer2.Catalog(catalog)
        assert repo.get_last_update_time(layer2_catalog) == expected

    watermark = repo.get_last_update_time(layer2.Catalog.OBJECTS)
    _ = _get_table(storage, "test_race")
    layer_seed.register_records(storage, "test_race", ["race1"])
    layer_seed.register_pgcs(storage, [7777])
    layer_seed.upsert_pgc(storage, {"race1": 7777})
    layer_seed.save_structured_data(
        storage,
        "designation.data",
        ["design"],
        ["race1"],
        [["race"]],
        conflict_keys=layer1.DesignationCatalogObject.layer1_primary_keys(),
    )
    storage.exec(
        "UPDATE common.pgc_changes SET changed_at = %s WHERE pgc = 7777",
        params=[watermark + datetime.timedelta(minutes=1)],
    )
    layer2_import_task.run()
    obj = _object_row(storage, 7777)
    assert obj is not None
    assert obj["name"] == "race"


def test_import_photometry_saves_averaged_bands(
    storage: postgres.PgStorage,
    pg_storage: PostgresTestStorage,
) -> None:
    _ = _get_table(storage, "test_import_photometry")
    layer_seed.register_records(storage, "test_import_photometry", ["phot1"])
    layer_seed.register_pgcs(storage, [8801])
    layer_seed.upsert_pgc(storage, {"phot1": 8801})
    storage.exec(
        "INSERT INTO layer2.photometry (pgc, band, mag, e_mag) VALUES (%s, %s, %s, %s)",
        params=[8801, "R", 9.0, 0.1],
    )
    layer_seed.save_structured_data(
        storage,
        layer1.PhotometryTotalCatalogObject.layer1_table(),
        ["band", "mag", "e_mag", "method"],
        ["phot1", "phot1", "phot1"],
        [["V", 12.0, 0.1, "psf"], ["V", 14.0, 0.1, "model"], ["B", 15.0, None, "psf"]],
        conflict_keys=layer1.PhotometryTotalCatalogObject.layer1_primary_keys(),
    )

    task = layer2_import_photometry.Layer2ImportPhotometryTask(structlog.get_logger(), silent=True)
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()

    rows = storage.query(
        "SELECT band, mag, e_mag FROM layer2.photometry WHERE pgc = %s",
        params=[8801],
    )
    by_band = {str(row["band"]): row for row in rows}
    assert set(by_band) == {"B", "V"}
    assert float(by_band["V"]["mag"]) == pytest.approx(13.0)
    assert float(by_band["B"]["mag"]) == pytest.approx(15.0)
    assert float(by_band["B"]["e_mag"]) == pytest.approx(layer2_import_photometry.DEFAULT_E_MAG)


def test_import_corrected_photometry_applies_galactic_and_internal(
    storage: postgres.PgStorage,
    pg_storage: PostgresTestStorage,
) -> None:
    _ = _get_table(storage, "test_corrected_photometry")
    layer_seed.register_records(storage, "test_corrected_photometry", ["c8810", "c8811"])
    layer_seed.register_pgcs(storage, [8810, 8811, 8812])
    layer_seed.upsert_pgc(storage, {"c8810": 8810, "c8811": 8811})
    layer_seed.save_structured_data(
        storage,
        layer1.PhotometryTotalCatalogObject.layer1_table(),
        ["band", "mag", "e_mag", "method"],
        ["c8810", "c8811"],
        [["g", 15.0, 0.05, "psf"], ["g", 12.0, 0.2, "psf"]],
        conflict_keys=layer1.PhotometryTotalCatalogObject.layer1_primary_keys(),
    )
    storage.exec(
        "INSERT INTO layer2.objects (pgc, name, ebv) VALUES (%s, %s, %s), (%s, %s, %s)",
        params=[8810, "full", 0.1, 8811, "galactic", 0.2],
    )
    storage.exec("INSERT INTO layer2.morphology (pgc, t) VALUES (%s, %s)", params=[8810, 5.0])
    storage.exec(
        "INSERT INTO layer2.geometry (pgc, a25, b25, pa25) VALUES (%s, %s, %s, %s)",
        params=[8810, 20.0, 10.0, 0.0],
    )
    storage.exec(
        "INSERT INTO layer2.photometry (pgc, band, mag, e_mag) VALUES "
        "(%s, %s, %s, %s), (%s, %s, %s, %s), (%s, %s, %s, %s)",
        params=[8810, "g", 15.0, 0.05, 8810, "B", 16.0, 0.05, 8811, "g", 12.0, 0.2],
    )
    storage.exec(
        "INSERT INTO layer2.corrected_photometry (pgc, band, mag, e_mag) VALUES (%s, %s, %s, %s)",
        params=[8812, "g", 10.0, 0.1],
    )
    storage.exec("INSERT INTO common.pgc_changes (pgc) VALUES (%s), (%s)", params=[8810, 8811])

    task = layer2_import_corrected_photometry.Layer2ImportCorrectedPhotometryTask(structlog.get_logger(), silent=True)
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()

    rows = storage.query(
        "SELECT pgc, band, mag, e_mag FROM layer2.corrected_photometry "
        "WHERE pgc IN (8810, 8811, 8812) ORDER BY pgc, band"
    )
    by_key = {(int(row["pgc"]), str(row["band"])): row for row in rows}
    assert set(by_key) == {(8810, "g")}
    a_ebv = next(
        values[phys.DEFAULT_R_V]
        for photsys, filt, _lambda_eff, values in phys.F99_REDDENING_COEFFICIENTS
        if photsys == "SDSS" and filt == "g"
    )
    expected = float(
        np.asarray(
            phys.correct_photometry(
                u.Quantity([15.0], u.Unit("mag")),
                u.Quantity([0.1], u.Unit("mag")),
                u.Quantity([a_ebv], u.dimensionless_unscaled),
                u.Quantity([5.0], u.dimensionless_unscaled),
                u.Quantity([20.0], u.Unit("arcsec")),
                u.Quantity([10.0], u.Unit("arcsec")),
            ).to_value(u.Unit("mag")),
            dtype=float,
        )[0]
    )
    assert float(by_key[8810, "g"]["mag"]) == pytest.approx(expected)
    assert float(by_key[8810, "g"]["e_mag"]) == pytest.approx(0.05)


def test_import_all_catalogs_streams_records(
    storage: postgres.PgStorage,
    layer2_import_task: layer2_import.Layer2ImportTask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.tasks.repository.repository.BULK_NEW_RECORDS_PGC_THRESHOLD", 0)
    _ = _get_table(storage, "test_import_all_stream")
    layer_seed.register_records(storage, "test_import_all_stream", ["s1", "s2"])
    layer_seed.register_pgcs(storage, [9101, 9102])
    layer_seed.upsert_pgc(storage, {"s1": 9101, "s2": 9102})
    layer_seed.save_structured_data(
        storage,
        "designation.data",
        ["design"],
        ["s1", "s2"],
        [["NGC 9101"], ["NGC 9102"]],
        conflict_keys=layer1.DesignationCatalogObject.layer1_primary_keys(),
    )
    layer_seed.save_structured_data(
        storage,
        "icrs.data",
        ["ra", "e_ra", "dec", "e_dec"],
        ["s1", "s2"],
        [[10.0, 0.1, 20.0, 0.1], [30.0, 0.1, 40.0, 0.1]],
    )
    layer_seed.save_structured_data(
        storage,
        layer1.RedshiftCatalogObject.layer1_table(),
        ["cz", "e_cz"],
        ["s1", "s2"],
        [[1500.0, 15.0], [2500.0, None]],
        conflict_keys=layer1.RedshiftCatalogObject.layer1_primary_keys(),
    )
    layer_seed.save_structured_data(
        storage,
        layer1.MorphologyTCatalogObject.layer1_table(),
        ["value", "em_value", "ep_value", "method"],
        ["s1", "s2"],
        [[3.0, 0.5, 0.5, "expert"], [5.0, None, None, "expert"]],
        conflict_keys=layer1.MorphologyTCatalogObject.layer1_primary_keys(),
    )
    layer_seed.save_structured_data(
        storage,
        layer1.GeometryCatalogObject.layer1_table(),
        ["band", "method", "level", "isophote", "a", "b", "pa"],
        ["s1", "s2"],
        [["B", "isophotal", None, 25.0, 30.0, 15.0, 45.0], ["V", "petrosian", 50.0, None, 12.0, 8.0, 90.0]],
        conflict_keys=layer1.GeometryCatalogObject.layer1_primary_keys(),
    )
    layer_seed.save_structured_data(
        storage,
        layer1.PhotometryTotalCatalogObject.layer1_table(),
        ["band", "mag", "e_mag", "method"],
        ["s1", "s2"],
        [["V", 11.5, 0.05, "psf"], ["B", 13.5, None, "psf"]],
        conflict_keys=layer1.PhotometryTotalCatalogObject.layer1_primary_keys(),
    )

    layer2_import_task.run()

    cz_rows = storage.query("SELECT pgc, cz FROM layer2.cz WHERE pgc IN (9101, 9102) ORDER BY pgc")
    assert [int(r["pgc"]) for r in cz_rows] == [9101, 9102]
    morph_rows = storage.query("SELECT pgc, t, em FROM layer2.morphology WHERE pgc IN (9101, 9102) ORDER BY pgc")
    assert [int(r["pgc"]) for r in morph_rows] == [9101, 9102]
    assert morph_rows[1]["em"] is None
    geom_rows = storage.query("SELECT pgc, a25, a_re FROM layer2.geometry WHERE pgc IN (9101, 9102) ORDER BY pgc")
    assert [int(r["pgc"]) for r in geom_rows] == [9101, 9102]
    assert float(geom_rows[0]["a25"]) == pytest.approx(30.0)
    assert float(geom_rows[1]["a_re"]) == pytest.approx(12.0)
    phot_rows = storage.query("SELECT pgc, band, mag FROM layer2.photometry WHERE pgc IN (9101, 9102) ORDER BY pgc")
    assert [(int(r["pgc"]), str(r["band"])) for r in phot_rows] == [(9101, "V"), (9102, "B")]
