import dataclasses
import uuid
from contextlib import contextmanager
from unittest import mock

import pydantic
import pytest
from astropy import units

from app.adminapi import clients, domain, model, repository
from app.adminapi.domain.table_upload import domain_descriptions_to_data, ensure_source_id
from app.lib import astronomy
from app.lib.crossmatch.matching import angular_distance_deg
from app.lib.storage import enums, mapping, postgres
from app.lib.web import errors
from app.specs import adminapi
from tests import lib

_INTERNAL_ID_COLUMN = postgres.ColumnInfo(
    name=repository.INTERNAL_ID_COLUMN_NAME,
    data_type=mapping.TYPE_BIGINT,
    not_null=True,
)

_ROW_HASH_COLUMN = postgres.ColumnInfo(
    name=repository.ROW_HASH_COLUMN_NAME,
    data_type=mapping.TYPE_UUID,
    not_null=True,
)

_CREATE_TABLE_COLUMNS = [
    adminapi.ColumnDescription(name="objname", data_type=adminapi.DatatypeEnum["str"], ucd="meta.id"),
    adminapi.ColumnDescription(name="ra", data_type=adminapi.DatatypeEnum["float"], ucd="pos.eq.ra", unit="h"),
    adminapi.ColumnDescription(name="dec", data_type=adminapi.DatatypeEnum["float"], ucd="pos.eq.dec", unit="h"),
]


@contextmanager
def _null_context():
    yield


@pytest.fixture
def upload_manager() -> tuple[mock.MagicMock, domain.TableUploadManager]:
    repo = mock.MagicMock()
    repo.with_tx = mock.MagicMock(return_value=_null_context())
    manager = domain.TableUploadManager(
        repo,
        clients=clients.get_mock_clients(),
    )
    return repo, manager


@pytest.fixture
def get_records_manager() -> tuple[mock.MagicMock, domain.TableUploadManager]:
    repo = mock.MagicMock()
    repo.get_table_metadata.return_value = postgres.TableInfo(
        schema="",
        name="",
        description=None,
        columns={},
        primary_keys=set(),
    )
    repo.get_designation_records.side_effect = lambda record_ids: [None] * len(record_ids)
    repo.get_icrs_records.side_effect = lambda record_ids: [None] * len(record_ids)
    repo.get_redshift_records.side_effect = lambda record_ids: [None] * len(record_ids)
    repo.get_nature_records.side_effect = lambda record_ids: [None] * len(record_ids)
    repo.get_layer2_objects.return_value = {}
    repo.with_tx = mock.MagicMock(return_value=_null_context())
    repo.get_nature_object_types.return_value = []
    manager = domain.TableUploadManager(
        repo,
        clients=clients.get_mock_clients(),
    )
    return repo, manager


def test_add_data(upload_manager: tuple[mock.MagicMock, domain.TableUploadManager]) -> None:
    repo, manager = upload_manager
    request = adminapi.AddDataRequest(
        table_name="test_table",
        data=[
            {
                "test": "row",
                "number": 41,
            },
            {
                "test": "row2",
                "number": 43,
            },
        ],
    )

    _ = manager.add_data(request)

    call_args = repo.insert_raw_data.call_args

    assert list(call_args.args[0].data["test"]) == ["row", "row2"]
    assert list(call_args.args[0].data["number"]) == [41, 43]
    assert list(call_args.args[0].data[repository.ROW_HASH_COLUMN_NAME]) == [
        uuid.UUID("6381dbe5-1a87-9eef-9861-909641189bc4"),
        uuid.UUID("cc78cdbd-573d-cc4e-2c25-c34934616290"),
    ]
    repo.register_records.assert_not_called()


def test_add_data_identical_rows(upload_manager: tuple[mock.MagicMock, domain.TableUploadManager]) -> None:
    repo, manager = upload_manager
    request = adminapi.AddDataRequest(
        table_name="test_table",
        data=[
            {
                "test": "row",
                "number": 41,
            },
            {
                "test": "row",
                "number": 41,
            },
        ],
    )

    _ = manager.add_data(request)

    call_args = repo.insert_raw_data.call_args

    assert list(call_args.args[0].data["test"]) == ["row"]
    assert list(call_args.args[0].data["number"]) == [41]


@pytest.mark.parametrize("bad_col", ["__record_id", "__row_hash", "__custom_internal"])
def test_internal_dunder_columns_forbidden(
    upload_manager: tuple[mock.MagicMock, domain.TableUploadManager],
    bad_col: str,
) -> None:
    repo, manager = upload_manager
    lib.returns(repo.create_bibliography, 41)
    lib.returns(repo.get_source_entry, mock.MagicMock(id=42))

    with pytest.raises(pydantic.ValidationError, match="Forbidden column name"):
        adminapi.ColumnDescription(name=bad_col, data_type=adminapi.DatatypeEnum["str"])

    bypassed_col = adminapi.ColumnDescription.model_construct(name=bad_col, data_type=adminapi.DatatypeEnum["str"])
    bypassed_req = adminapi.CreateTableRequest.model_construct(
        table_name="test",
        columns=[bypassed_col],
        bibcode="some_custom_code",
        datatype=enums.DataType.REGULAR,
        description="",
    )
    with pytest.raises(errors.RuleValidationError, match="reserved"):
        manager.create_table(bypassed_req)

    with pytest.raises(errors.RuleValidationError, match="reserved"):
        manager.add_data(adminapi.AddDataRequest(table_name="test_table", data=[{bad_col: "x", "ok": 1}]))

    with pytest.raises(errors.NotFoundError, match="column"):
        manager.patch_table(
            adminapi.PatchTableRequest(
                table_name="test_table",
                columns={bad_col: adminapi.PatchColumnSpec(description="nope")},
            )
        )


@pytest.mark.parametrize(
    "table_already_existed,expected_created,err_substr",
    [
        (False, True, None),
        (True, False, None),
    ],
    ids=["create new table", "create already existing table"],
)
def test_create_table(
    upload_manager: tuple[mock.MagicMock, domain.TableUploadManager],
    table_already_existed: bool,
    expected_created: bool,
    err_substr: str | None,
) -> None:
    repo, manager = upload_manager
    request = adminapi.CreateTableRequest(
        table_name="test",
        columns=_CREATE_TABLE_COLUMNS,
        bibcode="totally real bibcode",
        datatype=enums.DataType.REGULAR,
        description="",
    )
    lib.returns(repo.create_bibliography, 41)
    lib.returns(repo.create_table, model.Layer0CreationResponse(51, not table_already_existed))

    if err_substr is not None:
        with pytest.raises(errors.RuleValidationError) as err:
            manager.create_table(request)

        assert err_substr in err.value.message()
    else:
        resp, created = manager.create_table(request)
        assert resp.id == 51
        assert created == expected_created


@pytest.mark.parametrize(
    "code,ads_query_needed",
    [
        ("1982euse.book.....L", True),
        ("1975ApJS...45..113M", True),
        ("2011A&A...534A..31G", True),
        ("2026RAA....26i5018N", True),
        ("2004PhRvL..93o0801M", True),
        ("2011A&A.....31G", False),
        ("some_custom_code", False),
    ],
)
def test_ensure_source_id(
    upload_manager: tuple[mock.MagicMock, domain.TableUploadManager],
    code: str,
    ads_query_needed: bool,
) -> None:
    repo, manager = upload_manager
    lib.returns(repo.create_bibliography, 41)
    lib.returns(repo.get_source_entry, mock.MagicMock(id=42))
    lib.returns(
        manager.clients.ads.query_simple,
        [
            {
                "title": ["Some Title"],
                "author": ["Author1", "Author2"],
                "pubdate": "2011-01-00",
            }
        ],
    )

    result = ensure_source_id(repo, manager.clients.ads, code)
    if ads_query_needed:
        assert result == 41
    else:
        assert result == 42


def test_ads_not_found(upload_manager: tuple[mock.MagicMock, domain.TableUploadManager]) -> None:
    repo, manager = upload_manager
    lib.raises(manager.clients.ads.query_simple, RuntimeError("Not found"))

    with pytest.raises(errors.RuleValidationError):
        _ = ensure_source_id(repo, manager.clients.ads, "2000A&A...534A..31G")


def test_internal_comms_not_found(upload_manager: tuple[mock.MagicMock, domain.TableUploadManager]) -> None:
    repo, _manager = upload_manager
    lib.raises(repo.get_source_entry, RuntimeError("Not found"))
    ads_client = mock.MagicMock()

    with pytest.raises(errors.RuleValidationError):
        _ = ensure_source_id(repo, ads_client, "some_internal_code")


@pytest.mark.parametrize(
    "input_columns,expected,err_substr",
    [
        (
            [
                adminapi.ColumnDescription(
                    name="name",
                    data_type=adminapi.DatatypeEnum["str"],
                    ucd="phys.veloc.orbital",
                    unit="m / s",
                    description="description",
                )
            ],
            postgres.TableInfo(
                schema=repository.RAWDATA_SCHEMA,
                name="test",
                columns={
                    repository.INTERNAL_ID_COLUMN_NAME: _INTERNAL_ID_COLUMN,
                    repository.ROW_HASH_COLUMN_NAME: _ROW_HASH_COLUMN,
                    "name": postgres.ColumnInfo(
                        "name",
                        "text",
                        ucd="phys.veloc.orbital",
                        unit=units.Unit("m / s").to_string(),
                        description="description",
                    ),
                },
                primary_keys={repository.INTERNAL_ID_COLUMN_NAME},
            ),
            None,
        ),
        (
            [adminapi.ColumnDescription(name="name", data_type=adminapi.DatatypeEnum["str"])],
            postgres.TableInfo(
                schema=repository.RAWDATA_SCHEMA,
                name="test",
                columns={
                    repository.INTERNAL_ID_COLUMN_NAME: _INTERNAL_ID_COLUMN,
                    repository.ROW_HASH_COLUMN_NAME: _ROW_HASH_COLUMN,
                    "name": postgres.ColumnInfo("name", "text"),
                },
                primary_keys={repository.INTERNAL_ID_COLUMN_NAME},
            ),
            None,
        ),
        (
            [adminapi.ColumnDescription(name="name", data_type=adminapi.DatatypeEnum["str"], unit="m     /       s")],
            postgres.TableInfo(
                schema=repository.RAWDATA_SCHEMA,
                name="test",
                columns={
                    repository.INTERNAL_ID_COLUMN_NAME: _INTERNAL_ID_COLUMN,
                    repository.ROW_HASH_COLUMN_NAME: _ROW_HASH_COLUMN,
                    "name": postgres.ColumnInfo("name", "text", unit=units.Unit("m / s").to_string()),
                },
                primary_keys={repository.INTERNAL_ID_COLUMN_NAME},
            ),
            None,
        ),
        (
            [
                adminapi.ColumnDescription(
                    name="name",
                    data_type=adminapi.DatatypeEnum["str"],
                    unit="not_a_unit",
                    description="some description",
                )
            ],
            postgres.TableInfo(
                schema=repository.RAWDATA_SCHEMA,
                name="test",
                columns={
                    repository.INTERNAL_ID_COLUMN_NAME: _INTERNAL_ID_COLUMN,
                    repository.ROW_HASH_COLUMN_NAME: _ROW_HASH_COLUMN,
                    "name": postgres.ColumnInfo("name", "text", description="some description (unit not_a_unit)"),
                },
                primary_keys={repository.INTERNAL_ID_COLUMN_NAME},
            ),
            None,
        ),
        (
            [
                adminapi.ColumnDescription(
                    name="name",
                    data_type=adminapi.DatatypeEnum["str"],
                    unit="not_a_unit",
                )
            ],
            postgres.TableInfo(
                schema=repository.RAWDATA_SCHEMA,
                name="test",
                columns={
                    repository.INTERNAL_ID_COLUMN_NAME: _INTERNAL_ID_COLUMN,
                    repository.ROW_HASH_COLUMN_NAME: _ROW_HASH_COLUMN,
                    "name": postgres.ColumnInfo("name", "text", description="(unit not_a_unit)"),
                },
                primary_keys={repository.INTERNAL_ID_COLUMN_NAME},
            ),
            None,
        ),
    ],
    ids=[
        "simple column",
        "unit is None",
        "unit has extra spaces",
        "invalid unit is ignored and appended to description",
        "invalid unit with no description",
    ],
)
def test_mapping(
    input_columns: list[adminapi.ColumnDescription],
    expected: postgres.TableInfo | None,
    err_substr: str | None,
) -> None:
    if err_substr:
        with pytest.raises(errors.RuleValidationError) as err:
            domain_descriptions_to_data("test", input_columns)

        assert err_substr in err.value.message()
    else:
        assert domain_descriptions_to_data("test", input_columns) == expected


def test_get_records_returns_records_with_pgc(
    get_records_manager: tuple[mock.MagicMock, domain.TableUploadManager],
) -> None:
    repo, manager = get_records_manager
    repo.fetch_records.return_value = [
        model.TableRecord(
            id=1,
            original_data={"name": "A"},
            pgc=1001,
            triage_status="resolved",
            crossmatch_candidates=[1001, 1002, 1003, 1004, 1005, 1006],
            table_name="t",
        ),
        model.TableRecord(
            id=2,
            original_data={"name": "B"},
            pgc=1002,
            triage_status="pending",
            crossmatch_candidates=[],
            table_name="t",
        ),
    ]
    repo.get_icrs_records.side_effect = lambda record_ids: [
        model.ICRSRecord(ra=359.999, e_ra=0.001, dec=60.0, e_dec=0.001) if record_id == 1 else None
        for record_id in record_ids
    ]
    repo.get_redshift_records.side_effect = lambda record_ids: [
        model.RedshiftRecord(cz=3020.0, e_cz=10.0) if record_id == 1 else None for record_id in record_ids
    ]
    repo.get_nature_records.side_effect = lambda record_ids: [
        model.NatureRecord(type_name="G") if record_id == 1 else None for record_id in record_ids
    ]
    candidate = model.Layer2Object(
        pgc=1001,
        name="NGC 1",
        type_name="G",
        ra=0.001,
        e_ra=0.001,
        dec=60.0,
        e_dec=0.0002,
        cz=3000.0,
        e_cz=10.0,
    )
    repo.get_layer2_objects.return_value = {
        1001: candidate,
        1002: dataclasses.replace(candidate, pgc=1002, e_cz=0.0),
        1003: dataclasses.replace(candidate, pgc=1003, e_ra=0.0),
        1005: dataclasses.replace(candidate, pgc=1005, type_name="ClG", e_ra=0.0, e_cz=0.0),
        1006: dataclasses.replace(candidate, pgc=1006, type_name="*"),
    }

    request = adminapi.GetRecordsRequest(table_name="t", page=0, page_size=25)
    response = manager.get_records(request)

    assert len(response.records) == 2
    assert response.records[0].id == 1
    assert response.model_dump(mode="json")["records"][0]["id"] == "rec_1"
    assert response.records[0].table_name == "t"
    assert response.records[0].original_data == {"name": "A"}
    assert response.records[0].pgc == 1001
    assert response.records[0].crossmatch.triage_status == adminapi.CrossmatchTriageStatus.RESOLVED
    assert repo.get_layer2_objects.call_args.args[0] == [1001, 1002, 1003, 1004, 1005, 1006]
    comparison = response.records[0].crossmatch.candidates[0].comparison
    assert response.records[0].crossmatch.candidates[0].pgc == 1001
    assert comparison.designation == adminapi.RecordDesignationCatalog(name="NGC 1")
    assert comparison.icrs == adminapi.RecordICRSCatalog(ra=0.001, ra_error=0.001, dec=60.0, dec_error=0.0002)
    assert comparison.nature == adminapi.RecordNatureCatalog(type_name="G")
    assert comparison.redshift == adminapi.RecordRedshiftCatalog(
        z=astronomy.heliocentric_cz_to_z(3000.0 * units.Unit("km/s")),
        z_error=astronomy.heliocentric_cz_to_z(10.0 * units.Unit("km/s")),
    )
    assert comparison.separation == pytest.approx(angular_distance_deg(359.999, 60.0, 0.001, 60.0) * 3600.0)

    candidates = response.model_dump(mode="json")["records"][0]["crossmatch"]["candidates"]
    assert candidates[0]["statistics"] == {
        "p": pytest.approx(0.4752910833),
        "chi_squared_total": pytest.approx(2.5),
        "chi_squared": pytest.approx({"coordinates": 0.5, "redshift": 2.0}),
    }
    assert candidates[1]["statistics"] == {
        "p": pytest.approx(0.7788007831),
        "chi_squared_total": pytest.approx(0.5),
        "chi_squared": pytest.approx({"coordinates": 0.5}),
    }
    assert candidates[2]["statistics"] == {
        "p": pytest.approx(0.1572992071),
        "chi_squared_total": pytest.approx(2.0),
        "chi_squared": pytest.approx({"redshift": 2.0}),
    }
    assert candidates[3]["statistics"] == {"p": None, "chi_squared_total": None, "chi_squared": {}}
    assert candidates[4]["statistics"] == {"p": None, "chi_squared_total": 25.0, "chi_squared": {"nature": 25.0}}
    assert candidates[5]["statistics"] == {
        "p": pytest.approx(0.0896625040),
        "chi_squared_total": pytest.approx(6.5),
        "chi_squared": pytest.approx({"coordinates": 0.5, "redshift": 2.0, "nature": 4.0}),
    }
    assert response.records[1].id == 2
    assert response.records[1].original_data == {"name": "B"}
    assert response.records[1].pgc == 1002
    assert response.records[1].crossmatch.triage_status == adminapi.CrossmatchTriageStatus.PENDING
    assert response.records[1].crossmatch.candidates == []


def test_get_records_passes_filters_and_schema_fallbacks(
    get_records_manager: tuple[mock.MagicMock, domain.TableUploadManager],
) -> None:
    repo, manager = get_records_manager
    repo.fetch_records.return_value = []

    response = manager.get_records(adminapi.GetRecordsRequest(page=0, page_size=25))
    assert repo.fetch_records.call_args[1]["table_name"] is None
    assert response.schema_.original_data.description == {}
    assert response.schema_.original_data.ucd == response.schema_.original_data.unit == {}
    assert not any(
        call.args and call.args[0] == repository.RAWDATA_SCHEMA for call in repo.get_table_metadata.call_args_list
    )

    manager.get_records(adminapi.GetRecordsRequest(table_name="t", upload_status=adminapi.UploadStatus.UPLOADED))
    assert repo.fetch_records.call_args[1]["has_pgc"] is True
    assert repo.fetch_records.call_args[1]["pgc_value"] is None

    manager.get_records(adminapi.GetRecordsRequest(table_name="t", upload_status=adminapi.UploadStatus.PENDING))
    assert repo.fetch_records.call_args[1]["has_pgc"] is False

    manager.get_records(adminapi.GetRecordsRequest(table_name="t", pgc=42))
    assert repo.fetch_records.call_args[1]["has_pgc"] is None
    assert repo.fetch_records.call_args[1]["pgc_value"] == 42

    manager.get_records(
        adminapi.GetRecordsRequest(table_name="t", triage_status=adminapi.CrossmatchTriageStatus.PENDING)
    )
    assert repo.fetch_records.call_args[1]["triage_status"] == "pending"

    manager.get_records(adminapi.GetRecordsRequest(table_name="t", record_id="rec_1"))
    assert repo.fetch_records.call_args[1]["record_id"] == 1

    manager.get_records(adminapi.GetRecordsRequest(pgc=42, after_id="rec_1", page=0, page_size=1))
    assert repo.fetch_records.call_args[1]["pgc_value"] == 42
    assert repo.fetch_records.call_args[1]["after_id"] == 1
    assert repo.fetch_records.call_args[1]["before_id"] is None
    assert repo.fetch_records.call_args[1]["order_direction"] == "asc"

    manager.get_records(adminapi.GetRecordsRequest(table_name="t", before_id="rec_2", page=0, page_size=1))
    assert repo.fetch_records.call_args[1]["before_id"] == 2
    assert repo.fetch_records.call_args[1]["after_id"] is None
    assert repo.fetch_records.call_args[1]["order_direction"] == "desc"

    with pytest.raises(ValueError, match="after_id and before_id"):
        adminapi.GetRecordsRequest(after_id="rec_1", before_id="rec_2")

    repo.fetch_records.return_value = [
        model.TableRecord(
            id=1,
            original_data={"name": "A"},
            pgc=None,
            triage_status="unprocessed",
            crossmatch_candidates=[],
            table_name="t",
        )
    ]
    empty = postgres.TableInfo(schema="", name="")

    def metadata(schema: str, table: str) -> postgres.TableInfo:
        if schema == repository.RAWDATA_SCHEMA:
            raise RuntimeError(table)
        return empty

    repo.get_table_metadata.side_effect = metadata
    failed = manager.get_records(adminapi.GetRecordsRequest(table_name="t"))
    assert [record.id for record in failed.records] == [1]
    assert failed.records[0].original_data == {"name": "A"}
    assert failed.schema_.original_data.description == {}


def test_get_records_pagination(
    get_records_manager: tuple[mock.MagicMock, domain.TableUploadManager],
) -> None:
    repo, manager = get_records_manager
    repo.fetch_records.return_value = []

    manager.get_records(adminapi.GetRecordsRequest(table_name="t", page=2, page_size=10))
    call_kw = repo.fetch_records.call_args[1]
    assert call_kw["row_offset"] == 20
    assert call_kw["limit"] == 10


def test_get_records_pgc_none_when_missing(
    get_records_manager: tuple[mock.MagicMock, domain.TableUploadManager],
) -> None:
    repo, manager = get_records_manager
    repo.fetch_records.return_value = [
        model.TableRecord(
            id=1,
            original_data={"name": "A"},
            pgc=1001,
            triage_status="resolved",
            crossmatch_candidates=[],
            table_name="t",
        ),
        model.TableRecord(
            id=2,
            original_data={"name": "B"},
            pgc=None,
            triage_status="unprocessed",
            crossmatch_candidates=[],
            table_name="t",
        ),
    ]

    response = manager.get_records(adminapi.GetRecordsRequest(table_name="t", page=0, page_size=25))

    assert response.records[0].pgc == 1001
    assert response.records[1].pgc is None
