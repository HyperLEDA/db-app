from uuid import uuid4

import pytest
import structlog

from app.adminapi import repository
from app.adminapi.domain.crossmatch import CrossmatchManager
from app.lib.crossmatch import choices as crossmatch_choices
from app.specs import adminapi
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def test_preview_submit_crossmatch_manual_does_not_write(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.get_storage()
    repo = repository.Repository(storage, structlog.get_logger())
    table_name = "submit_manual_preview"
    existing_id = str(uuid4())
    new_id = str(uuid4())
    multi_id = str(uuid4())
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    layer_seed.register_records(storage, table_name, [existing_id, new_id, multi_id])
    layer_seed.register_pgcs(storage, [7, 8])
    storage.exec(
        "INSERT INTO designation.data (record_id, design) VALUES (%s, %s)",
        params=[existing_id, "OBJ-MANUAL"],
    )
    crossmatch_choices.write_choice_rows(
        storage,
        [
            (existing_id, [7]),
            (new_id, []),
            (multi_id, [7, 8]),
        ],
    )

    response = CrossmatchManager(repo).preview_submit_manual(
        adminapi.PreviewSubmitCrossmatchManualRequest(table_name=table_name, sample_size=20)
    )

    assert response.sample_count == 2
    assert response.total_count == 2
    assert response.new_count == 1
    assert response.existing_count == 1
    by_id = {row.record_id: row for row in response.rows}
    assert by_id[new_id].outcome == "new"
    assert by_id[new_id].pgc is None
    assert by_id[existing_id].outcome == "existing"
    assert by_id[existing_id].pgc == 7
    assert by_id[existing_id].designation == "OBJ-MANUAL"
    assert multi_id not in by_id
    assert storage.query_one("SELECT pgc FROM layer0.records WHERE id = %s", params=[new_id])["pgc"] is None


def test_preview_submit_crossmatch_manual_missing_table(pg_storage: PostgresTestStorage) -> None:
    repo = repository.Repository(pg_storage.get_storage(), structlog.get_logger())
    with pytest.raises(Exception):
        CrossmatchManager(repo).preview_submit_manual(
            adminapi.PreviewSubmitCrossmatchManualRequest(table_name="missing")
        )
