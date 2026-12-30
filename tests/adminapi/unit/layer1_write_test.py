from typing import Any
from unittest import mock

import pytest

from app.adminapi.domain.layer1_write import Layer1Writer
from app.catalogs import layer0
from app.catalogs.layer1 import DesignationCatalogObject, ICRSCatalogObject
from app.lib.storage import postgres
from app.lib.web.errors import NotFoundError, RuleValidationError
from app.specs import adminapi


def test_designation_save_passes_design_through() -> None:
    repo = mock.Mock()
    repo.get_column_units.return_value = {}
    writer = Layer1Writer(repo, mock.Mock())

    request = adminapi.SaveStructuredDataRequest(
        catalog="designation",
        columns=["design"],
        ids=["rec_1"],
        data=[["ngc905"]],
    )
    writer.save_data(request)

    repo.save_structured_data.assert_called_once_with(
        DesignationCatalogObject.layer1_table(),
        ["design"],
        [1],
        [["ngc905"]],
        conflict_keys=DesignationCatalogObject.layer1_primary_keys(),
    )


def test_non_designation_save_is_unaffected() -> None:
    repo = mock.Mock()
    repo.get_column_units.return_value = {"ra": "deg", "dec": "deg"}
    writer = Layer1Writer(repo, mock.Mock())

    request = adminapi.SaveStructuredDataRequest(
        catalog="icrs",
        columns=["ra", "dec"],
        units={"ra": "deg", "dec": "deg"},
        ids=["rec_1"],
        data=[[12.1, 0.1]],
    )
    writer.save_data(request)

    repo.save_structured_data.assert_called_once_with(
        ICRSCatalogObject.layer1_table(),
        ["ra", "dec"],
        [1],
        [[12.1, 0.1]],
        conflict_keys=ICRSCatalogObject.layer1_primary_keys(),
    )


def test_start_upload_unknown_catalog() -> None:
    writer = Layer1Writer(mock.Mock(), mock.Mock())
    with pytest.raises(NotFoundError):
        writer.start_upload(
            adminapi.StartStructuredUploadRequest(catalog="missing", params={"table_name": "raw", "ra": 'col("ra")'})
        )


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
                _preview_col("record_id", "bigint", not_null=True),
                _preview_col("ra", "double precision", "deg", True),
                _preview_col("dec", "double precision", "deg", True),
            ],
        ),
        ("rawdata", "raw"): _preview_table(
            "rawdata",
            "raw",
            [
                _preview_col(_PREVIEW_ID, "bigint"),
                _preview_col(layer0.ROW_HASH_COLUMN_NAME, "uuid"),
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
    repo.count_rawdata.return_value = counts or (len(rows), len(rows))
    request = adminapi.PreviewStructuredUploadRequest(
        catalog="icrs", table_name="raw", expressions=expressions, row_filter=row_filter
    )
    return Layer1Writer(repo, mock.Mock()).preview_upload(request)


def _preview_row(record_id: int, ra_h: float | None, dec_d: float | None) -> dict[str, Any]:
    return {_PREVIEW_ID: record_id, "ra_h": ra_h, "dec_d": dec_d}


def test_preview_success() -> None:
    response = _run_preview(
        {"ra": 'col("ra_h")', "dec": 'col("dec_d")', "e_ra": ""},
        [_preview_row(1, 12.0, 30.0), _preview_row(2, 6.0, -10.0)],
    )

    assert response.errors == []
    assert [r.record_id for r in response.rows] == [1, 2]
    assert response.model_dump(mode="json")["rows"][0]["record_id"] == "rec_1"
    assert response.rows[0].inputs == {"dec_d": 30.0, "ra_h": 12.0}
    assert response.rows[0].outputs == pytest.approx({"ra": 180.0, "dec": 30.0})
    assert response.rows[1].outputs == pytest.approx({"ra": 90.0, "dec": -10.0})


def test_preview_syntax_error_does_not_affect_other_fields() -> None:
    response = _run_preview({"ra": 'col("ra_h")', "dec": "col("}, [_preview_row(1, 12.0, 30.0)])

    assert [e.field for e in response.errors] == ["dec"]
    assert response.rows[0].outputs == pytest.approx({"ra": 180.0})


def test_preview_missing_column() -> None:
    response = _run_preview({"ra": 'col("ra_h")', "dec": 'col("nope")'}, [_preview_row(1, 12.0, 30.0)])

    assert len(response.errors) == 1
    assert response.errors[0].field == "dec"
    assert "nope" in response.errors[0].message
    assert set(response.rows[0].outputs) == {"ra"}


def test_preview_forbids_internal_dunder_column() -> None:
    response = _run_preview({"ra": 'col("ra_h")', "dec": 'col("__row_hash")'}, [_preview_row(1, 12.0, 30.0)])

    assert len(response.errors) == 1
    assert response.errors[0].field == "dec"
    assert "__row_hash" in response.errors[0].message


def test_preview_row_failure_locates_record() -> None:
    response = _run_preview(
        {"ra": 'col("ra_h")', "dec": 'col("dec_d") / (col("dec_d") - 20 * deg) * deg'},
        [_preview_row(1, 12.0, 30.0), _preview_row(2, 6.0, 20.0), _preview_row(3, 3.0, 40.0)],
    )

    assert len(response.errors) == 1
    error = response.errors[0]
    assert error.field == "dec"
    assert error.record_id == 2
    assert error.model_dump(mode="json")["record_id"] == "rec_2"
    assert all("dec" not in row.outputs for row in response.rows)
    assert all("ra" in row.outputs for row in response.rows)


def test_preview_skips_rows_with_nulls() -> None:
    response = _run_preview(
        {"ra": 'col("ra_h")', "dec": 'col("dec_d")'},
        [_preview_row(1, 12.0, 30.0), _preview_row(2, 6.0, None)],
    )

    assert response.errors == []
    assert response.rows[0].skipped_reason is None
    assert response.rows[1].skipped_reason == "null in dec_d"
    assert response.rows[1].outputs == {}


def test_preview_unknown_catalog_and_field() -> None:
    repo = mock.Mock()
    with pytest.raises(NotFoundError):
        Layer1Writer(repo, mock.Mock()).preview_upload(
            adminapi.PreviewStructuredUploadRequest(catalog="nope", table_name="raw", expressions={})
        )
    with pytest.raises(RuleValidationError):
        _run_preview({"bogus": "1"}, [])


def test_preview_row_filter_counts() -> None:
    response = _run_preview(
        {"ra": 'col("ra_h")', "dec": 'col("dec_d")'}, [_preview_row(1, 1.0, 2.0)], "class = 'STAR'", (1, 4)
    )
    assert (response.eligible_count, response.total_count) == (1, 4)
