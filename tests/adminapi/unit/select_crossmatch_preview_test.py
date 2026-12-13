from unittest import mock

import pytest

from app.adminapi.domain.crossmatch import CrossmatchManager
from app.lib.web.errors import NotFoundError, RuleValidationError
from app.specs import adminapi


def _row(
    rid: str,
    ra: float,
    dec: float,
    *,
    pgcs: list[int] | None = None,
    design: str | None = None,
    same_name_pgcs: list[int] | None = None,
) -> dict:
    neighbors = pgcs or []
    return {
        "id": rid,
        "claimed_pgc": None,
        "ra": ra,
        "dec": dec,
        "design": design,
        "cz": None,
        "type_name": None,
        "same_name_pgcs": same_name_pgcs,
        "neighbor_pgcs": neighbors or None,
        "neighbor_ras": [ra] * len(neighbors),
        "neighbor_decs": [dec] * len(neighbors),
        "neighbor_designs": [design] * len(neighbors),
        "neighbor_types": [None] * len(neighbors),
        "neighbor_czs": [None] * len(neighbors),
    }


def test_preview_select_crossmatch_candidate_stats() -> None:
    repo = mock.Mock()
    repo.sample_crossmatch_records.return_value = (["near", "far", "hit"], 8, 8)
    repo.fetch_crossmatch_inputs.return_value = [
        _row("near", 10.0, 20.0, pgcs=[100], design="NGC 1", same_name_pgcs=[100]),
        _row("far", 180.0, 0.0),
        _row("hit", 11.0, 21.0, pgcs=[200, 201]),
    ]
    repo.layer2_pgcs.return_value = set()
    response = CrossmatchManager(repo).preview_v2(
        adminapi.PreviewSelectCrossmatchRequest(table_name="raw", use_coordinates=True, radius_arcsec=30)
    )
    assert (response.total_count, response.eligible_count, response.sample_count) == (8, 8, 3)
    by_count = {stat.candidate_count: stat.percent for stat in response.candidate_count_stats}
    assert by_count == {0: 33.3, 1: 33.3, 2: 33.3}
    by_id = {row.record_id: row for row in response.rows}
    assert [c.pgc for c in by_id["near"].candidates] == [100]
    assert by_id["near"].candidates[0].distance_arcsec is not None
    assert by_id["far"].candidates == []
    assert {c.pgc for c in by_id["hit"].candidates} == {200, 201}
    repo.fetch_crossmatch_inputs.assert_called_once_with(
        "raw", ["near", "far", "hit"], None, 30 / 3600, include_redshift=False, include_nature=False
    )


def test_preview_select_crossmatch_missing_table() -> None:
    repo = mock.Mock()
    repo.sample_crossmatch_records.side_effect = RuntimeError("table 'missing' is not in layer0.tables")
    with pytest.raises(NotFoundError):
        CrossmatchManager(repo).preview_v2(
            adminapi.PreviewSelectCrossmatchRequest(table_name="missing", use_names=True)
        )


def test_preview_select_crossmatch_bad_pgc_column() -> None:
    repo = mock.Mock()
    repo.get_table_metadata.return_value = mock.Mock(columns={"ra": object()})
    with pytest.raises(RuleValidationError):
        CrossmatchManager(repo).preview_v2(
            adminapi.PreviewSelectCrossmatchRequest(table_name="raw", pgc_column="missing_pgc")
        )
