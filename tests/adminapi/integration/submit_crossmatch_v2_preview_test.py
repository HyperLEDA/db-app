from uuid import uuid4

import pytest
import structlog

from app.adminapi import repository
from app.adminapi.domain.crossmatch import CrossmatchManager
from app.lib.crossmatch import selection as crossmatch_selection
from app.specs import adminapi
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def test_preview_submit_crossmatch_v2_does_not_write(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.get_storage()
    repo = repository.Repository(storage, structlog.get_logger())
    table_name = "submit_v2_preview"
    new_id = str(uuid4())
    existing_id = str(uuid4())
    multi_id = str(uuid4())
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    layer_seed.register_records(storage, table_name, [new_id, existing_id, multi_id])
    layer_seed.register_pgcs(storage, [7, 8, 9])
    layer_seed.save_structured_data(
        storage,
        "icrs.data",
        ["ra", "e_ra", "dec", "e_dec"],
        [new_id, existing_id],
        [
            [10.0, 0.1, 20.0, 0.1],
            [10.0, 0.1, 20.0, 0.1],
        ],
    )
    storage.exec(
        "INSERT INTO designation.data (record_id, design) VALUES (%s, %s)",
        params=[existing_id, "OBJ-EXISTING"],
    )
    storage.exec(
        "INSERT INTO layer2.objects (pgc, name, ra, dec) VALUES (%s, %s, %s, %s)",
        params=[7, "NGC 7", 10.001, 20.0],
    )
    crossmatch_selection.write_candidate_rows(
        storage,
        [
            (new_id, []),
            (existing_id, [7]),
            (multi_id, [8, 9]),
        ],
    )

    response = CrossmatchManager(repo).preview_submit_v2(
        adminapi.PreviewSubmitCrossmatchV2Request(table_name=table_name, sample_size=20, accept_mode="both")
    )

    assert response.sample_count == 2
    assert response.total_count == 3
    assert response.new_count == 1
    assert response.existing_count == 1
    assert response.manual_count == 0
    by_id = {row.record_id: row for row in response.rows}
    assert by_id[new_id].outcome == "new"
    assert by_id[new_id].candidates == []
    assert by_id[new_id].surviving_pgcs == []
    assert by_id[new_id].ra == 10.0
    assert by_id[new_id].dec == 20.0
    assert by_id[new_id].neighbors == []
    assert by_id[existing_id].outcome == "existing"
    assert by_id[existing_id].pgc == 7
    assert by_id[existing_id].candidates == [7]
    assert by_id[existing_id].surviving_pgcs == [7]
    assert by_id[existing_id].designation == "OBJ-EXISTING"
    assert by_id[existing_id].ra == 10.0
    assert by_id[existing_id].dec == 20.0
    assert len(by_id[existing_id].neighbors) == 1
    neighbor = by_id[existing_id].neighbors[0]
    assert neighbor.pgc == 7
    assert neighbor.design == "NGC 7"
    assert neighbor.ra == 10.001
    assert neighbor.dec == 20.0
    assert neighbor.distance_arcsec is not None
    assert neighbor.distance_arcsec > 0
    assert by_id[new_id].neighbors == []
    assert multi_id not in by_id
    assert storage.query_one("SELECT pgc FROM layer0.records WHERE id = %s", params=[new_id])["pgc"] is None
    assert storage.query_one("SELECT COUNT(*)::int AS cnt FROM layer0.crossmatch_candidates")["cnt"] == 4


def test_preview_submit_crossmatch_v2_missing_table(pg_storage: PostgresTestStorage) -> None:
    repo = repository.Repository(pg_storage.get_storage(), structlog.get_logger())
    with pytest.raises(Exception):
        CrossmatchManager(repo).preview_submit_v2(adminapi.PreviewSubmitCrossmatchV2Request(table_name="missing"))
