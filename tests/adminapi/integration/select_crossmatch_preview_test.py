import pytest
import structlog

from app.adminapi import repository
from app.adminapi.domain.crossmatch import CrossmatchManager
from app.specs import adminapi
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def test_preview_select_crossmatch_does_not_write(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.get_storage()
    table_name = "xmatch_v2_preview"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    response = CrossmatchManager(repository.Repository(storage, structlog.get_logger())).preview_v2(
        adminapi.PreviewSelectCrossmatchRequest(table_name=table_name, use_coordinates=True, radius_arcsec=30)
    )
    by_count = {stat.candidate_count: stat.percent for stat in response.candidate_count_stats}
    assert (response.total_count, response.eligible_count, response.sample_count) == (2, 2, 2)
    assert by_count == {0: 50.0, 1: 50.0}
    by_id = {row.record_id: row for row in response.rows}
    assert [c.pgc for c in by_id["near"].candidates] == [100]
    assert by_id["near"].candidates[0].distance_arcsec is not None
    assert by_id["far"].candidates == []
    assert storage.query("SELECT record_id FROM layer0.crossmatch_candidates") == []
    assert storage.query("SELECT record_id FROM layer0.crossmatch") == []
    modified = storage.query_one(
        "SELECT modification_dt FROM layer0.tables WHERE table_name = %s",
        params=[table_name],
    )
    assert modified["modification_dt"].year == 2000
