from typing import Any
from uuid import UUID, uuid4

import pytest
import structlog

from app import tasks
from app.lib.crossmatch import choices as crossmatch_choices
from app.lib.storage import postgres
from app.tasks.submit_crossmatch_manual.task import SubmitCrossmatchManualTask
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def _pgc(storage: postgres.PgStorage, record_id: str) -> int | None:
    return storage.query_one("SELECT pgc FROM layer0.records WHERE id = %s", params=[record_id])["pgc"]


def test_submit_crossmatch_manual_assigns_resolvable_choices(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    table_name = "submit_manual_task"
    existing_id = str(uuid4())
    new_id = str(uuid4())
    multi_id = str(uuid4())
    submitted_id = str(uuid4())
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    layer_seed.register_records(storage, table_name, [existing_id, new_id, multi_id, submitted_id])
    layer_seed.register_pgcs(storage, [42, 7])
    layer_seed.upsert_pgc(storage, {submitted_id: 7})
    crossmatch_choices.write_choice_rows(
        storage,
        [
            (existing_id, [42]),
            (new_id, []),
            (multi_id, [42, 7]),
            (submitted_id, [42]),
        ],
    )
    tables: list[list[dict[str, object]]] = []

    def create_table(**kwargs: Any) -> UUID:
        tables.append(kwargs["table"])
        return UUID(int=2)

    monkeypatch.setattr("prefect.artifacts.create_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.update_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.create_table_artifact", create_table)
    task = SubmitCrossmatchManualTask(
        structlog.get_logger(),
        {"table_name": table_name, "batch_size": 10},
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
        new_pgc = _pgc(storage, new_id)
        assert new_pgc is not None and new_pgc not in (42, 7)
        assert _pgc(storage, existing_id) == 42
        assert _pgc(storage, multi_id) is None
        assert _pgc(storage, submitted_id) == 7
        assert tables[-1] == [
            {"outcome": "submitted", "count": 2},
            {"outcome": "new", "count": 1},
            {"outcome": "existing", "count": 1},
        ]
    finally:
        task.cleanup()
