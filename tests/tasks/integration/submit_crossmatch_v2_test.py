from typing import Any
from uuid import UUID

import pytest
import structlog

from app import tasks
from app.lib.crossmatch import choices as crossmatch_choices
from app.lib.crossmatch import selection as crossmatch_selection
from app.lib.storage import postgres
from app.tasks.submit_crossmatch_v2.task import SubmitCrossmatchV2Task
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def _pgc(storage: postgres.PgStorage, record_id: int) -> int | None:
    return storage.query_one("SELECT pgc FROM layer0.records WHERE id = %s", params=[record_id])["pgc"]


def test_submit_crossmatch_v2_assigns_and_keeps_history(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    table_name = "submit_v2_task"
    new_id = 1
    existing_id = 2
    multi_id = 3
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    layer_seed.register_records(storage, table_name, [new_id, existing_id, multi_id])
    layer_seed.register_pgcs(storage, [42, 8, 9])
    crossmatch_selection.write_candidate_rows(
        storage,
        [
            (new_id, []),
            (existing_id, [42]),
            (multi_id, [8, 9]),
        ],
    )
    tables: list[list[dict[str, object]]] = []

    def create_table(**kwargs: Any) -> UUID:
        tables.append(kwargs["table"])
        return UUID(int=2)

    monkeypatch.setattr("prefect.artifacts.create_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.update_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.create_table_artifact", create_table)
    task = SubmitCrossmatchV2Task(
        structlog.get_logger(),
        {
            "table_name": table_name,
            "batch_size": 10,
            "accept_mode": "both",
            "rules": {},
        },
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
        new_pgc = _pgc(storage, new_id)
        assert new_pgc is not None and new_pgc != 42
        assert _pgc(storage, existing_id) == 42
        assert _pgc(storage, multi_id) is None
        assert tables[-1] == [
            {"outcome": "submitted", "count": 2},
            {"outcome": "new", "count": 1},
            {"outcome": "existing", "count": 1},
        ]
        candidates = {
            (row["record_id"], row["pgc"])
            for row in storage.query("SELECT record_id, pgc FROM layer0.crossmatch_candidates")
        }
        assert candidates == {
            (new_id, None),
            (existing_id, 42),
            (multi_id, 8),
            (multi_id, 9),
        }
        pgc_count = storage.query_one("SELECT COUNT(*)::int AS cnt FROM common.pgc")["cnt"]
        task.run()
    finally:
        task.cleanup()
    assert _pgc(storage, new_id) == new_pgc
    assert storage.query_one("SELECT COUNT(*)::int AS cnt FROM common.pgc")["cnt"] == pgc_count
    assert tables[-1][0]["count"] == 0


def test_submit_crossmatch_v2_skips_manual_choices(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    table_name = "submit_v2_skip_manual"
    record_id = 1
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    layer_seed.register_records(storage, table_name, [record_id])
    layer_seed.register_pgcs(storage, [42, 99])
    crossmatch_selection.write_candidate_rows(storage, [(record_id, [42])])
    crossmatch_choices.write_choice_rows(storage, [(record_id, [99])])
    monkeypatch.setattr("prefect.artifacts.create_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.update_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.create_table_artifact", lambda **_: UUID(int=2))
    task = SubmitCrossmatchV2Task(
        structlog.get_logger(),
        {
            "table_name": table_name,
            "batch_size": 10,
            "accept_mode": "both",
            "rules": {},
        },
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()
    assert _pgc(storage, record_id) is None


@pytest.mark.parametrize(
    "rules",
    [
        {"within_radius": {"radius_arcsec": 60}},
        {
            "custom": {
                "expression": """
                    and_(
                        separation(record("ra"), record("dec"), candidate("ra"), candidate("dec")) <= 60 * arcsec,
                        record("name") == candidate("name")
                    )
                """
            }
        },
    ],
)
def test_submit_crossmatch_v2_within_radius(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch, rules: dict[str, dict[str, object]]
) -> None:
    storage = pg_storage.storage
    table_name = "submit_v2_radius"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    storage.exec("INSERT INTO designation.data (record_id, design) VALUES (1, 'OTHER 1'), (1, 'NGC 1')")
    crossmatch_selection.write_candidate_rows(storage, [(1, [100]), (2, [100])])
    monkeypatch.setattr("prefect.artifacts.create_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.update_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.create_table_artifact", lambda **_: UUID(int=2))
    task = SubmitCrossmatchV2Task(
        structlog.get_logger(),
        {
            "table_name": table_name,
            "batch_size": 10,
            "accept_mode": "exactly_one",
            "rules_mode": "and",
            "rules": rules,
        },
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()
    assert _pgc(storage, 1) == 100
    assert _pgc(storage, 2) is None


def test_submit_crossmatch_v2_pvalue_rule(pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = pg_storage.storage
    table_name = "submit_v2_pvalue"
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    layer_seed.register_records(storage, table_name, [1, 2])
    layer_seed.register_pgcs(storage, [100])
    layer_seed.save_structured_data(
        storage,
        "icrs.data",
        ["ra", "e_ra", "dec", "e_dec"],
        [1, 2],
        [
            [10.0, 0.001, 20.0, 0.001],
            [180.0, 0.001, 0.0, 0.001],
        ],
    )
    storage.exec(
        "INSERT INTO layer2.objects (pgc, name, objtype, ra, e_ra, dec, e_dec) "
        "VALUES (100, 'NGC 1', 'G', 10.0, 0.001, 20.0, 0.001)"
    )
    crossmatch_selection.write_candidate_rows(storage, [(1, [100]), (2, [100])])
    monkeypatch.setattr("prefect.artifacts.create_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.update_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.create_table_artifact", lambda **_: UUID(int=2))
    task = SubmitCrossmatchV2Task(
        structlog.get_logger(),
        {
            "table_name": table_name,
            "batch_size": 10,
            "accept_mode": "exactly_one",
            "rules": {"pvalue": {"min_p": 0.05}},
        },
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()
    assert _pgc(storage, 1) == 100
    assert _pgc(storage, 2) is None


def test_submit_crossmatch_v2_all_rules_multibatch_and_row_filter(
    pg_storage: PostgresTestStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = pg_storage.storage
    monkeypatch.setattr("prefect.artifacts.create_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.update_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.create_table_artifact", lambda **_: UUID(int=2))

    ref_table = "submit_v2_ref"
    ref_bib = layer_seed.create_bibliography(storage, ref_table, 1999, ["ref"], "ref")
    layer_seed.create_table(storage, ref_table, ref_bib)
    layer_seed.register_records(storage, ref_table, [900])
    layer_seed.register_pgcs(storage, [100, 200])
    layer_seed.upsert_pgc(storage, {900: 200})
    storage.exec("INSERT INTO designation.data (record_id, design) VALUES (900, 'ALT 200')")
    storage.exec(
        "INSERT INTO layer2.objects (pgc, name, objtype, ra, dec) VALUES "
        "(100, 'NGC 100', 'G', 10.0, 20.0), "
        "(200, 'NGC 200', 'G', 50.0, 60.0)"
    )
    storage.exec("INSERT INTO layer2.cz (pgc, cz, e_cz) VALUES (100, 3000.0, 10.0), (200, 6000.0, 10.0)")

    table_name = "submit_v2_all"
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    storage.exec(f'ALTER TABLE rawdata."{table_name}" ADD COLUMN __record_id bigint')
    storage.exec(f'ALTER TABLE rawdata."{table_name}" ADD COLUMN src_pgc integer')
    storage.exec(f'ALTER TABLE rawdata."{table_name}" ADD COLUMN survey text')

    records = [1, 2, 3, 4]
    layer_seed.register_records(storage, table_name, records)
    storage.exec(
        f'INSERT INTO rawdata."{table_name}" (__record_id, src_pgc, survey) VALUES '
        "(1, 100, 'SDSS_1'), "
        "(2, 200, 'SDSS_2'), "
        "(3, NULL, 'SDSS_3'), "
        "(4, 100, 'OTHER')"
    )
    layer_seed.save_structured_data(
        storage,
        "icrs.data",
        ["ra", "e_ra", "dec", "e_dec"],
        [1, 2, 4],
        [
            [10.0, 0.1, 20.0, 0.1],
            [50.0, 0.1, 60.0, 0.1],
            [10.0, 0.1, 20.0, 0.1],
        ],
    )
    storage.exec(
        "INSERT INTO designation.data (record_id, design) VALUES "
        "(1, 'NGC 100'), "
        "(2, 'UNMATCHED'), "
        "(2, 'ALT 200'), "
        "(4, 'NGC 100')"
    )
    storage.exec(
        "INSERT INTO cz.data (record_id, cz, e_cz, method) VALUES "
        "(1, 3010.0, 10.0, 'emission'), "
        "(2, 5990.0, 10.0, 'emission'), "
        "(4, 3000.0, 10.0, 'emission')"
    )
    layer_seed.save_structured_data(
        storage,
        "nature.data",
        ["type_name"],
        [1, 2, 4],
        [["ext"], ["G"], ["G"]],
    )
    crossmatch_selection.write_candidate_rows(
        storage,
        [
            (1, [100, 200]),
            (2, [100, 200]),
            (3, []),
            (4, [100]),
        ],
    )
    storage.exec("DELETE FROM common.pgc_changes")

    task = SubmitCrossmatchV2Task(
        structlog.get_logger(),
        {
            "table_name": table_name,
            "batch_size": 2,
            "row_filter": "survey LIKE 'SDSS%'",
            "accept_mode": "both",
            "rules_mode": "and",
            "rules": {
                "within_radius": {"radius_arcsec": 60},
                "matching_name": {},
                "claimed_pgc": {"column": "src_pgc"},
                "redshift": {"tolerance": 0.01},
                "nature": {},
            },
        },
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()

    assert _pgc(storage, 1) == 100
    assert _pgc(storage, 2) == 200
    minted_pgc = _pgc(storage, 3)
    assert minted_pgc is not None and minted_pgc not in (100, 200)
    assert _pgc(storage, 4) is None

    logged_pgcs = {int(row["pgc"]) for row in storage.query("SELECT pgc FROM common.pgc_changes")}
    assert logged_pgcs == {100, 200, minted_pgc}
