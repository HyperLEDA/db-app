from typing import Any
from uuid import UUID, uuid4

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


def _pgc(storage: postgres.PgStorage, record_id: str) -> int | None:
    return storage.query_one("SELECT pgc FROM layer0.records WHERE id = %s", params=[record_id])["pgc"]


def test_submit_crossmatch_v2_assigns_and_keeps_history(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    table_name = "submit_v2_task"
    new_id = str(uuid4())
    existing_id = str(uuid4())
    multi_id = str(uuid4())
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
    record_id = str(uuid4())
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


def test_submit_crossmatch_v2_within_radius_rule(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    table_name = "submit_v2_radius"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    crossmatch_selection.write_candidate_rows(storage, [("near", [100]), ("far", [100])])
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
            "rules": {"within_radius": {"radius_arcsec": 60}},
        },
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()
    assert _pgc(storage, "near") == 100
    assert _pgc(storage, "far") is None


@pytest.mark.parametrize("bulk_threshold", [20_000, 0])
def test_submit_crossmatch_v2_all_rules_multibatch_and_row_filter(
    pg_storage: PostgresTestStorage,
    monkeypatch: pytest.MonkeyPatch,
    bulk_threshold: int,
) -> None:
    storage = pg_storage.storage
    monkeypatch.setattr("app.lib.crossmatch.query.BULK_THRESHOLD", bulk_threshold)
    monkeypatch.setattr("prefect.artifacts.create_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.update_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.create_table_artifact", lambda **_: UUID(int=2))

    ref_table = "submit_v2_ref"
    ref_bib = layer_seed.create_bibliography(storage, ref_table, 1999, ["ref"], "ref")
    layer_seed.create_table(storage, ref_table, ref_bib)
    layer_seed.register_records(storage, ref_table, ["ref_rec"])
    layer_seed.register_pgcs(storage, [100, 200])
    layer_seed.upsert_pgc(storage, {"ref_rec": 200})
    storage.exec("INSERT INTO designation.data (record_id, design) VALUES ('ref_rec', 'ALT 200')")
    storage.exec(
        "INSERT INTO layer2.objects (pgc, name, objtype, ra, dec) VALUES "
        "(100, 'NGC 100', 'G', 10.0, 20.0), "
        "(200, 'NGC 200', 'G', 50.0, 60.0)"
    )
    storage.exec("INSERT INTO layer2.cz (pgc, cz, e_cz) VALUES (100, 3000.0, 10.0), (200, 6000.0, 10.0)")

    table_name = f"submit_v2_all_{bulk_threshold}"
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    storage.exec(f'ALTER TABLE rawdata."{table_name}" ADD COLUMN hyperleda_internal_id text')
    storage.exec(f'ALTER TABLE rawdata."{table_name}" ADD COLUMN src_pgc integer')
    storage.exec(f'ALTER TABLE rawdata."{table_name}" ADD COLUMN survey text')

    records = ["rec_1", "rec_2", "rec_zero", "rec_filtered"]
    layer_seed.register_records(storage, table_name, records)
    storage.exec(
        f'INSERT INTO rawdata."{table_name}" (hyperleda_internal_id, src_pgc, survey) VALUES '
        "('rec_1', 100, 'SDSS_1'), "
        "('rec_2', 200, 'SDSS_2'), "
        "('rec_zero', NULL, 'SDSS_3'), "
        "('rec_filtered', 100, 'OTHER')"
    )
    layer_seed.save_structured_data(
        storage,
        "icrs.data",
        ["ra", "e_ra", "dec", "e_dec"],
        ["rec_1", "rec_2", "rec_filtered"],
        [
            [10.0, 0.1, 20.0, 0.1],
            [50.0, 0.1, 60.0, 0.1],
            [10.0, 0.1, 20.0, 0.1],
        ],
    )
    # rec_2 carries two designations; only the second matches PGC 200 via designation.data on ref_rec.
    storage.exec(
        "INSERT INTO designation.data (record_id, design) VALUES "
        "('rec_1', 'NGC 100'), "
        "('rec_2', 'UNMATCHED'), "
        "('rec_2', 'ALT 200'), "
        "('rec_filtered', 'NGC 100')"
    )
    storage.exec(
        "INSERT INTO cz.data (record_id, cz, e_cz, method) VALUES "
        "('rec_1', 3010.0, 10.0, 'emission'), "
        "('rec_2', 5990.0, 10.0, 'emission'), "
        "('rec_filtered', 3000.0, 10.0, 'emission')"
    )
    layer_seed.save_structured_data(
        storage,
        "nature.data",
        ["type_name"],
        ["rec_1", "rec_2", "rec_filtered"],
        [["ext"], ["G"], ["G"]],
    )
    crossmatch_selection.write_candidate_rows(
        storage,
        [
            ("rec_1", [100, 200]),
            ("rec_2", [100, 200]),
            ("rec_zero", []),
            ("rec_filtered", [100]),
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

    assert _pgc(storage, "rec_1") == 100
    assert _pgc(storage, "rec_2") == 200
    minted_pgc = _pgc(storage, "rec_zero")
    assert minted_pgc is not None and minted_pgc not in (100, 200)
    assert _pgc(storage, "rec_filtered") is None

    logged_pgcs = {int(row["pgc"]) for row in storage.query("SELECT pgc FROM common.pgc_changes")}
    assert logged_pgcs == {100, 200, minted_pgc}
