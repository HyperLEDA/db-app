from typing import Any
from unittest import mock

import pytest
import structlog

from app.catalogs import layer0
from app.lib.storage import postgres
from app.lib.web.errors import NotFoundError, RuleValidationError
from app.specs import adminapi
from app.tasks.structured_upload import StructuredCatalogUploadTask

_PREVIEW_ID = layer0.INTERNAL_ID_COLUMN_NAME


def _preview_table(schema: str, name: str, columns: list[postgres.ColumnInfo]) -> postgres.TableInfo:
    return postgres.TableInfo(schema=schema, name=name, columns={c.name: c for c in columns})


def _preview_col(name: str, data_type: str, unit: str | None = None, not_null: bool = False) -> postgres.ColumnInfo:
    return postgres.ColumnInfo(name=name, data_type=data_type, unit=unit, not_null=not_null)


def _run_preview(
    expressions: dict[str, str],
    rows: list[dict[str, Any]],
    row_filter: str | None = None,
    counts: tuple[int, int] | None = None,
) -> adminapi.PreviewStructuredUploadResponse:
    tables = {
        ("icrs", "data"): _preview_table(
            "icrs",
            "data",
            [
                _preview_col("record_id", "text", not_null=True),
                _preview_col("ra", "double precision", "deg", True),
                _preview_col("dec", "double precision", "deg", True),
            ],
        ),
        ("rawdata", "raw"): _preview_table(
            "rawdata",
            "raw",
            [
                _preview_col(_PREVIEW_ID, "text"),
                _preview_col("ra_h", "double precision", "hourangle"),
                _preview_col("dec_d", "double precision", "deg"),
            ],
        ),
    }
    repo = mock.Mock()
    repo.get_table_metadata.side_effect = lambda schema, table: tables.get(
        (schema, table), _preview_table(schema, table, [])
    )
    repo.sample_rawdata.return_value = rows
    repo.count_rawdata_eligible.return_value = counts or (len(rows), len(rows))
    request = adminapi.PreviewStructuredUploadRequest(
        catalog="icrs", table_name="raw", expressions=expressions, row_filter=row_filter
    )
    return StructuredCatalogUploadTask(structlog.get_logger(), repo=repo).preview(request)


def _preview_row(record_id: str, ra_h: float | None, dec_d: float | None) -> dict[str, Any]:
    return {_PREVIEW_ID: record_id, "ra_h": ra_h, "dec_d": dec_d}


def test_preview_success() -> None:
    response = _run_preview(
        {"ra": 'col("ra_h")', "dec": 'col("dec_d")', "e_ra": ""},
        [_preview_row("r1", 12.0, 30.0), _preview_row("r2", 6.0, -10.0)],
    )

    assert response.errors == []
    assert [r.record_id for r in response.rows] == ["r1", "r2"]
    assert response.rows[0].inputs == {"dec_d": 30.0, "ra_h": 12.0}
    assert response.rows[0].outputs == pytest.approx({"ra": 180.0, "dec": 30.0})
    assert response.rows[1].outputs == pytest.approx({"ra": 90.0, "dec": -10.0})


def test_preview_syntax_error_does_not_affect_other_fields() -> None:
    response = _run_preview({"ra": 'col("ra_h")', "dec": "col("}, [_preview_row("r1", 12.0, 30.0)])

    assert [e.field for e in response.errors] == ["dec"]
    assert response.rows[0].outputs == pytest.approx({"ra": 180.0})


def test_preview_missing_column() -> None:
    response = _run_preview({"ra": 'col("ra_h")', "dec": 'col("nope")'}, [_preview_row("r1", 12.0, 30.0)])

    assert len(response.errors) == 1
    assert response.errors[0].field == "dec"
    assert "nope" in response.errors[0].message
    assert set(response.rows[0].outputs) == {"ra"}


def test_preview_row_failure_locates_record() -> None:
    response = _run_preview(
        {"ra": 'col("ra_h")', "dec": 'col("dec_d") / (col("dec_d") - 20 * deg) * deg'},
        [_preview_row("r1", 12.0, 30.0), _preview_row("r2", 6.0, 20.0), _preview_row("r3", 3.0, 40.0)],
    )

    assert len(response.errors) == 1
    error = response.errors[0]
    assert error.field == "dec"
    assert error.record_id == "r2"
    assert all("dec" not in row.outputs for row in response.rows)
    assert all("ra" in row.outputs for row in response.rows)


def test_preview_skips_rows_with_nulls() -> None:
    response = _run_preview(
        {"ra": 'col("ra_h")', "dec": 'col("dec_d")'},
        [_preview_row("r1", 12.0, 30.0), _preview_row("r2", 6.0, None)],
    )

    assert response.errors == []
    assert response.rows[0].skipped_reason is None
    assert response.rows[1].skipped_reason == "null in dec_d"
    assert response.rows[1].outputs == {}


def test_preview_unknown_catalog_and_field() -> None:
    repo = mock.Mock()
    with pytest.raises(NotFoundError):
        StructuredCatalogUploadTask(structlog.get_logger(), repo=repo).preview(
            adminapi.PreviewStructuredUploadRequest(catalog="nope", table_name="raw", expressions={})
        )
    with pytest.raises(RuleValidationError):
        _run_preview({"bogus": "1"}, [])


def test_preview_row_filter_counts() -> None:
    response = _run_preview(
        {"ra": 'col("ra_h")', "dec": 'col("dec_d")'}, [_preview_row("r1", 1.0, 2.0)], "class = 'STAR'", (1, 4)
    )
    assert (response.eligible_count, response.total_count) == (1, 4)
