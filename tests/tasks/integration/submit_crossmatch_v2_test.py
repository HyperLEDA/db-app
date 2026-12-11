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
            {"outcome": "manual", "count": 0},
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


def test_submit_crossmatch_v2_manual_wins(pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = pg_storage.storage
    table_name = "submit_v2_manual"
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
            "include_manual": True,
            "accept_mode": "both",
            "rules": {},
        },
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()
    assert _pgc(storage, record_id) == 99
    assert storage.query("SELECT record_id, pgc FROM layer0.crossmatch_choices ORDER BY record_id") == [
        {"record_id": record_id, "pgc": 99}
    ]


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
