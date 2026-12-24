from typing import Any
from uuid import UUID

import pytest
import structlog

from app import tasks
from app.tasks.crossmatch.task import CrossmatchTask
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def _run_crossmatch(
    pg_storage: PostgresTestStorage,
    monkeypatch: pytest.MonkeyPatch,
    table_name: str,
    *,
    radius_arcsec: float,
    batch_size: int = 10,
) -> list[list[dict[str, object]]]:
    tables: list[list[dict[str, object]]] = []

    def create_table(**kwargs: Any) -> UUID:
        tables.append(kwargs["table"])
        return UUID(int=2)

    monkeypatch.setattr("prefect.artifacts.create_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.update_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.create_table_artifact", create_table)
    task = CrossmatchTask(
        structlog.get_logger(),
        {"table_name": table_name, "radius_arcsec": radius_arcsec, "batch_size": batch_size},
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()
    return tables


def test_crossmatch_writes_results(pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch) -> None:
    table_name = "xmatch_write"
    layer_seed.seed_crossmatch_preview_table(pg_storage.storage, table_name)
    tables = _run_crossmatch(pg_storage, monkeypatch, table_name, radius_arcsec=30.0)
    stored = pg_storage.storage.query(
        "SELECT record_id, triage_status::text AS triage, metadata FROM layer0.crossmatch ORDER BY record_id"
    )
    modified = pg_storage.storage.query_one(
        "SELECT modification_dt FROM layer0.tables WHERE table_name = %s",
        params=[table_name],
    )
    assert tables[-1][0]["count"] + tables[-1][1]["count"] == 2
    assert stored == [
        {"record_id": "far", "triage": "resolved", "metadata": {}},
        {
            "record_id": "near",
            "triage": "pending",
            "metadata": {
                "candidates": [
                    {
                        "pgc": 100,
                        "parameters": {
                            "coordinates": True,
                            "name": False,
                            "pgc": None,
                            "redshift": None,
                            "nature": None,
                        },
                    }
                ],
            },
        },
    ]
    assert modified["modification_dt"].year != 2000


def test_crossmatch_unions_all_designations(pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = pg_storage.storage
    table_name = "xmatch_multi_design"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    storage.exec(
        "INSERT INTO designation.data (record_id, design) VALUES (%s, %s), (%s, %s), (%s, %s)",
        params=["far", "A_UNMATCHED", "far", "NGC 1", "far", "Z_UNMATCHED"],
    )
    tables = _run_crossmatch(pg_storage, monkeypatch, table_name, radius_arcsec=15.0, batch_size=1)
    stored = {
        row["record_id"]: row
        for row in storage.query(
            "SELECT record_id, triage_status::text AS triage, metadata FROM layer0.crossmatch ORDER BY record_id"
        )
    }
    assert sum(row["count"] for row in tables[-1] if isinstance(row["count"], int)) == 2
    assert stored["far"]["triage"] == "pending"
    assert stored["far"]["metadata"] == {
        "candidates": [
            {
                "pgc": 100,
                "parameters": {
                    "coordinates": False,
                    "name": True,
                    "pgc": None,
                    "redshift": None,
                    "nature": None,
                },
            }
        ],
    }
    assert stored["near"]["triage"] == "pending"
    assert stored["near"]["metadata"]["candidates"][0]["pgc"] == 100
    assert stored["near"]["metadata"]["candidates"][0]["parameters"]["coordinates"] is True
