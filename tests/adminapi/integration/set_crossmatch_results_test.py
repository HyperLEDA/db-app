import pytest
import structlog

from app.adminapi import repository
from app.adminapi.domain.crossmatch import CrossmatchManager
from app.specs import adminapi
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def test_set_crossmatch_results_dual_writes_candidates(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.get_storage()
    table_name = "set_xmatch_dual"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    layer_seed.register_records(storage, table_name, ["hit"])
    CrossmatchManager(repository.Repository(storage, structlog.get_logger())).set_crossmatch_results(
        adminapi.SetCrossmatchResultsRequest(
            statuses=adminapi.StatusesPayload(
                new=adminapi.NewStatusPayload(record_ids=["far"]),
                existing=adminapi.ExistingStatusPayload(record_ids=["near"], pgcs=[100]),
                collided=adminapi.CollidedStatusPayload(record_ids=["hit"], possible_matches=[[200, 201]]),
            )
        )
    )
    crossmatch = {
        row["record_id"]: row
        for row in storage.query(
            "SELECT record_id, triage_status::text AS triage, metadata FROM layer0.crossmatch ORDER BY record_id"
        )
    }
    candidates = storage.query(
        "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST"
    )
    choices = storage.query("SELECT record_id, pgc FROM layer0.crossmatch_choices ORDER BY record_id, pgc NULLS FIRST")
    assert set(crossmatch) == {"far", "near", "hit"}
    assert crossmatch["far"]["metadata"] == {}
    assert crossmatch["near"]["metadata"] == {"candidates": [{"pgc": 100}]}
    assert crossmatch["hit"]["metadata"] == {"candidates": [{"pgc": 200}, {"pgc": 201}]}
    expected_rows = [
        {"record_id": "far", "pgc": None},
        {"record_id": "hit", "pgc": 200},
        {"record_id": "hit", "pgc": 201},
        {"record_id": "near", "pgc": 100},
    ]
    assert candidates == expected_rows
    assert choices == expected_rows
