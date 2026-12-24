from typing import Any
from uuid import UUID

import pytest
import structlog

from app import tasks
from app.tasks.select_crossmatch.task import SelectCrossmatchTask
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def _run_select_crossmatch(
    pg_storage: PostgresTestStorage,
    monkeypatch: pytest.MonkeyPatch,
    table_name: str,
    *,
    radius_arcsec: float = 30.0,
    use_coordinates: bool = True,
    use_names: bool = False,
    batch_size: int = 10,
) -> list[list[dict[str, object]]]:
    tables: list[list[dict[str, object]]] = []

    def create_table(**kwargs: Any) -> UUID:
        tables.append(kwargs["table"])
        return UUID(int=2)

    monkeypatch.setattr("prefect.artifacts.create_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.update_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.create_table_artifact", create_table)
    task = SelectCrossmatchTask(
        structlog.get_logger(),
        {
            "table_name": table_name,
            "use_coordinates": use_coordinates,
            "use_names": use_names,
            "radius_arcsec": radius_arcsec,
            "batch_size": batch_size,
        },
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()
    return tables


def test_select_crossmatch_writes_candidates(pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch) -> None:
    table_name = "xmatch_v2_write"
    layer_seed.seed_crossmatch_preview_table(pg_storage.storage, table_name)
    tables = _run_select_crossmatch(pg_storage, monkeypatch, table_name, radius_arcsec=30.0)
    stored = pg_storage.storage.query(
        "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST"
    )
    assert tables[-1][0]["count"] + tables[-1][1]["count"] == 2
    assert stored == [
        {"record_id": "far", "pgc": None},
        {"record_id": "near", "pgc": 100},
    ]


def test_select_crossmatch_rerun_replaces_rows(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    table_name = "xmatch_v2_replace"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    _run_select_crossmatch(pg_storage, monkeypatch, table_name, radius_arcsec=30.0)
    first = storage.query("SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST")
    _run_select_crossmatch(
        pg_storage,
        monkeypatch,
        table_name,
        use_coordinates=False,
        use_names=True,
        radius_arcsec=30.0,
    )
    second = storage.query(
        "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST"
    )
    assert first == [
        {"record_id": "far", "pgc": None},
        {"record_id": "near", "pgc": 100},
    ]
    assert second == [
        {"record_id": "far", "pgc": None},
        {"record_id": "near", "pgc": None},
    ]


def test_select_crossmatch_names_channel(pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = pg_storage.storage
    table_name = "xmatch_v2_names"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    storage.exec(
        "INSERT INTO designation.data (record_id, design) VALUES (%s, %s)",
        params=["far", "NGC 1"],
    )
    _run_select_crossmatch(
        pg_storage,
        monkeypatch,
        table_name,
        use_coordinates=False,
        use_names=True,
        radius_arcsec=1.0,
    )
    stored = {
        row["record_id"]: row["pgc"]
        for row in storage.query("SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id")
    }
    assert stored == {"far": 100, "near": None}


def test_select_crossmatch_unions_all_designations_across_batches(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    table_name = "xmatch_v2_multi_names"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    storage.exec(
        "INSERT INTO designation.data (record_id, design) VALUES (%s, %s), (%s, %s), (%s, %s)",
        params=["far", "A_UNMATCHED", "far", "NGC 1", "far", "Z_UNMATCHED"],
    )
    tables = _run_select_crossmatch(
        pg_storage,
        monkeypatch,
        table_name,
        use_coordinates=True,
        use_names=True,
        radius_arcsec=30.0,
        batch_size=1,
    )
    stored = storage.query(
        "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST"
    )
    assert len(tables) == 2
    assert tables[-1] == [
        {"bucket": "with_candidates", "count": 2, "percent": 100.0},
        {"bucket": "without_candidates", "count": 0, "percent": 0.0},
    ]
    assert stored == [
        {"record_id": "far", "pgc": 100},
        {"record_id": "near", "pgc": 100},
    ]
