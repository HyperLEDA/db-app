from unittest import mock

import pytest

from app.adminapi.domain.crossmatch import CrossmatchManager
from app.lib.crossmatch import selection as crossmatch_selection
from app.lib.web.errors import NotFoundError, RuleValidationError
from app.specs import adminapi


def test_preview_select_crossmatch_candidate_stats() -> None:
    repo = mock.Mock()
    repo.sample_crossmatch_records.return_value = ([1, 2, 3], 8, 8)
    repo.preview_select_crossmatch.return_value = crossmatch_selection.PreviewSelectionResult(
        sample_count=3,
        candidate_counts={0: 1, 1: 1, 2: 1},
        rows=[
            crossmatch_selection.PreviewSelectedRow(
                record_id=1,
                designation="NGC 1",
                ra=10.0,
                dec=20.0,
                candidates=[
                    crossmatch_selection.PreviewCandidateDetail(
                        pgc=100,
                        ra=10.0,
                        dec=20.0,
                        distance_deg=0.0,
                        design="NGC 1",
                    )
                ],
            ),
            crossmatch_selection.PreviewSelectedRow(
                record_id=2,
                designation=None,
                ra=180.0,
                dec=0.0,
                candidates=[],
            ),
            crossmatch_selection.PreviewSelectedRow(
                record_id=3,
                designation=None,
                ra=11.0,
                dec=21.0,
                candidates=[
                    crossmatch_selection.PreviewCandidateDetail(pgc=200, ra=11.0, dec=21.0, distance_deg=0.001),
                    crossmatch_selection.PreviewCandidateDetail(pgc=201, ra=11.0, dec=21.0, distance_deg=0.002),
                ],
            ),
        ],
    )
    response = CrossmatchManager(repo).preview_v2(
        adminapi.PreviewSelectCrossmatchRequest(table_name="raw", use_coordinates=True, radius_arcsec=30)
    )
    assert (response.total_count, response.eligible_count, response.sample_count) == (8, 8, 3)
    by_count = {stat.candidate_count: stat.percent for stat in response.candidate_count_stats}
    assert by_count == {0: 33.3, 1: 33.3, 2: 33.3}
    by_id = {row.record_id: row for row in response.rows}
    assert [c.pgc for c in by_id[1].candidates] == [100]
    assert by_id[1].candidates[0].distance_arcsec == 0.0
    assert by_id[2].candidates == []
    assert {c.pgc for c in by_id[3].candidates} == {200, 201}

    repo.preview_select_crossmatch.assert_called_once()
    call_args, call_kwargs = repo.preview_select_crossmatch.call_args
    assert call_args[0] == "raw"
    assert call_args[1] == [1, 2, 3]
    assert [ch.name for ch in call_args[2]] == ["coordinates"]
    assert call_kwargs == {"row_limit": 20}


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
