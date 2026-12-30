import datetime
import enum
from typing import Annotated, Any, Literal

import pydantic

from app.lib.record_id import RecordId as RecordId
from app.lib.record_id import format_record_id as format_record_id
from app.lib.record_id import parse_record_id as parse_record_id
from app.lib.storage import enums, mapping, postgres, rawdata

DatatypeEnum = enum.StrEnum(
    "DatatypeEnum",
    zip(mapping.type_map.keys(), mapping.type_map.keys(), strict=False),
)


class WriteRequest(pydantic.BaseModel):
    action_description: str = pydantic.Field(
        default="",
        description="Description of the script/run with input parameters (e.g. table name, column name, etc).",
    )


def check_column_name(column_name: str) -> str:
    if rawdata.is_internal_column(column_name):
        raise ValueError(f"Forbidden column name: {column_name}")

    return column_name


class ColumnDescription(pydantic.BaseModel):
    name: Annotated[str, pydantic.AfterValidator(func=check_column_name)]
    data_type: DatatypeEnum
    ucd: str | None = None
    unit: str | None = None
    description: str | None = None


class Bibliography(pydantic.BaseModel):
    title: str
    authors: list[str]
    year: int
    bibcode: str


class GetTableRequest(pydantic.BaseModel):
    table_name: str


class GetTableListRequest(pydantic.BaseModel):
    query: str = ""
    page_size: int = 25
    page: int = 0
    statuses: list[enums.TableStatus] = pydantic.Field(
        default_factory=lambda: [enums.TableStatus.INITIATED],
    )


class CatalogProgress(pydantic.BaseModel):
    structured: int


class ColumnProgress(pydantic.BaseModel):
    non_null_count: int
    min: int | float | str | bool | None = None
    max: int | float | str | bool | None = None


class TableProgress(pydantic.BaseModel):
    total_records: int
    unprocessed: int
    pending_triage: int
    resolved_unsubmitted: int
    submitted: int
    catalogs: dict[str, CatalogProgress]
    columns: dict[str, ColumnProgress] = pydantic.Field(default_factory=dict)


class TableListItem(pydantic.BaseModel):
    name: str
    description: str
    note: str | None = None
    num_entries: int
    num_fields: int
    modification_dt: datetime.datetime
    bibcode: str
    status: enums.TableStatus
    progress: TableProgress


class GetTableListResponse(pydantic.BaseModel):
    tables: list[TableListItem]


class GetTableResponse(pydantic.BaseModel):
    id: int
    description: str
    note: str | None = None
    column_info: list[ColumnDescription]
    meta: dict[str, Any]
    bibliography: Bibliography
    progress: TableProgress


class CreateTableRequest(WriteRequest):
    table_name: str
    columns: list[ColumnDescription] = pydantic.Field(
        description="List of columns in the table",
        examples=[
            [
                ColumnDescription(name="name", data_type=DatatypeEnum["str"], ucd="meta.id"),
                ColumnDescription(name="ra", data_type=DatatypeEnum["float"], unit="hourangle", ucd="pos.eq.ra"),
                ColumnDescription(name="dec", data_type=DatatypeEnum["float"], unit="deg", ucd="pos.eq.dec"),
            ]
        ],
    )
    bibcode: str = pydantic.Field(
        description="ADS bibcode of the article that published the data (or code of the internal communication)",
        examples=["2024PDU....4601628D"],
    )
    datatype: enums.DataType
    description: str = pydantic.Field(description="Human-readable description of the table")
    note: str | None = pydantic.Field(
        default=None,
        description="Longer free-form textual note about the table",
    )


class CreateTableResponse(pydantic.BaseModel):
    id: int


class AddDataRequest(WriteRequest):
    table_name: str
    data: list[dict[str, Any]] = pydantic.Field(
        description="""Actual data to append. 
Keys in this dictionary must be a subset of the columns in the table. If not specified, column will be set to NULL.
NaN and NULL are considered to be the same thing.""",
        examples=[
            [
                {"name": "M 31", "ra": 0.7123, "dec": 41.2690},
                {"name": "M 33", "ra": 1.5641, "dec": 30.6602},
            ]
        ],
    )


class AddDataResponse(pydantic.BaseModel):
    pass


class SaveStructuredDataRequest(WriteRequest):
    catalog: str
    columns: list[str]
    units: dict[str, str] = {}
    ids: list[RecordId]
    data: list[list[Any]]


class SaveStructuredDataResponse(pydantic.BaseModel):
    pass


class StartStructuredUploadRequest(WriteRequest):
    catalog: str
    params: dict[str, Any]


class StartStructuredUploadResponse(pydantic.BaseModel):
    task_id: str


class CrossmatchMatchOptions(pydantic.BaseModel):
    table_name: str = pydantic.Field(min_length=1, description="Layer 0 table name")
    include_redshift: bool = pydantic.Field(default=False, description="Use redshift matching")
    include_nature: bool = pydantic.Field(default=False, description="Use object type matching")
    radius_arcsec: float = pydantic.Field(gt=0, description="Search radius in arcseconds")
    pgc_column: str = pydantic.Field(default="", description="Claimed-PGC column; empty disables matching")
    redshift_tolerance: float = pydantic.Field(
        default=0,
        ge=0,
        description="Redshift tolerance. Used when include_redshift is true.",
    )


class CrossmatchParams(CrossmatchMatchOptions):
    row_filter: str = pydantic.Field(default="", description="SQL boolean on rawdata columns")
    batch_size: int = pydantic.Field(default=1000, ge=1, le=500_000, description="Records read per batch")


class StartCrossmatchRequest(WriteRequest):
    params: dict[str, Any]


class StartCrossmatchResponse(pydantic.BaseModel):
    task_id: str


class PreviewCrossmatchRequest(CrossmatchMatchOptions):
    row_filter: str | None = None
    sample_size: int = pydantic.Field(default=1000, ge=1, le=500_000, description="Records sampled for preview")


class PreviewCrossmatchNeighbor(pydantic.BaseModel):
    pgc: int
    ra: float
    dec: float
    distance_arcsec: float
    design: str | None = None


class PreviewCrossmatchParameters(pydantic.BaseModel):
    coordinates: bool | None = None
    name: bool | None = None
    pgc: bool | None = None
    redshift: bool | None = None
    nature: bool | None = None


class PreviewCrossmatchRow(pydantic.BaseModel):
    record_id: RecordId
    parameters: PreviewCrossmatchParameters
    candidates: list[int]
    designation: str | None = None
    ra: float | None = None
    dec: float | None = None
    neighbors: list[PreviewCrossmatchNeighbor]


class PreviewCrossmatchStat(pydantic.BaseModel):
    status: str
    triage: str
    parameters: PreviewCrossmatchParameters
    count: int
    percent: float
    rows: list[PreviewCrossmatchRow]


class PreviewCrossmatchResponse(pydantic.BaseModel):
    total_count: int
    eligible_count: int
    sample_count: int
    statistics: list[PreviewCrossmatchStat]


class SelectCrossmatchMatchOptions(pydantic.BaseModel):
    table_name: str = pydantic.Field(min_length=1, description="Layer 0 table name")
    use_coordinates: bool = pydantic.Field(default=False, description="Include spatial neighbors")
    use_names: bool = pydantic.Field(default=False, description="Include same-name PGCs")
    radius_arcsec: float = pydantic.Field(
        default=60,
        description="Search radius in arcseconds; must be > 0 when use_coordinates is true",
    )
    pgc_column: str = pydantic.Field(default="", description="Claimed-PGC column; empty disables matching")

    @pydantic.model_validator(mode="after")
    def validate_channels(self) -> SelectCrossmatchMatchOptions:
        if not (self.use_coordinates or self.use_names or self.pgc_column.strip()):
            raise ValueError("at least one of use_coordinates, use_names, or pgc_column is required")
        if self.use_coordinates and not (self.radius_arcsec > 0):
            raise ValueError("radius_arcsec must be greater than 0 when use_coordinates is true")
        return self


class SelectCrossmatchParams(SelectCrossmatchMatchOptions):
    row_filter: str = pydantic.Field(default="", description="SQL boolean on rawdata columns")
    batch_size: int = pydantic.Field(default=1000, ge=1, le=500_000, description="Records read per batch")


class StartSelectCrossmatchRequest(WriteRequest):
    params: dict[str, Any]


class StartSelectCrossmatchResponse(pydantic.BaseModel):
    task_id: str


class PreviewSelectCrossmatchRequest(SelectCrossmatchMatchOptions):
    row_filter: str | None = None
    sample_size: int = pydantic.Field(default=1000, ge=1, le=500_000, description="Records sampled for preview")


class PreviewSelectCrossmatchCandidate(pydantic.BaseModel):
    pgc: int
    ra: float | None = None
    dec: float | None = None
    distance_arcsec: float | None = None
    design: str | None = None


class PreviewSelectCrossmatchRow(pydantic.BaseModel):
    record_id: RecordId
    designation: str | None = None
    ra: float | None = None
    dec: float | None = None
    candidates: list[PreviewSelectCrossmatchCandidate]


class PreviewSelectCrossmatchCandidateCountStat(pydantic.BaseModel):
    candidate_count: int
    percent: float


class PreviewSelectCrossmatchResponse(pydantic.BaseModel):
    total_count: int
    eligible_count: int
    sample_count: int
    candidate_count_stats: list[PreviewSelectCrossmatchCandidateCountStat]
    rows: list[PreviewSelectCrossmatchRow]


SubmitMatchParameter = Literal["coordinates", "name", "pgc", "redshift", "nature"]


class SubmitCrossmatchSelection(pydantic.BaseModel):
    table_name: str = pydantic.Field(min_length=1, description="Layer 0 table name")
    row_filter: str = pydantic.Field(default="", description="SQL boolean on rawdata columns")
    include_new: bool = pydantic.Field(default=True, description="Submit records with no candidate")
    include_existing: bool = pydantic.Field(default=True, description="Submit records with one candidate")
    require_parameters: list[SubmitMatchParameter] = pydantic.Field(
        default_factory=list,
        description="Existing matches must have every listed parameter true. Empty means no extra constraint.",
    )

    @pydantic.model_validator(mode="after")
    def check_outcomes(self) -> SubmitCrossmatchSelection:
        if not self.include_new and not self.include_existing:
            raise ValueError("at least one of include_new or include_existing must be true")
        if not self.include_existing:
            self.require_parameters = []
        else:
            self.require_parameters = list(dict.fromkeys(self.require_parameters))
        return self


class SubmitCrossmatchParams(SubmitCrossmatchSelection):
    batch_size: int = pydantic.Field(default=5000, ge=1, le=10_000, description="Records submitted per batch")


class StartSubmitCrossmatchRequest(WriteRequest):
    params: dict[str, Any]


class StartSubmitCrossmatchResponse(pydantic.BaseModel):
    task_id: str


class PreviewSubmitCrossmatchRequest(SubmitCrossmatchSelection):
    sample_size: int = pydantic.Field(
        default=5000, ge=1, le=10_000, description="Eligible records sampled (usually the batch size)"
    )


class PreviewSubmitCrossmatchRow(pydantic.BaseModel):
    record_id: RecordId
    pgc: int | None = None
    outcome: str
    parameters: PreviewCrossmatchParameters


class PreviewSubmitCrossmatchResponse(pydantic.BaseModel):
    sample_count: int
    new_count: int
    existing_count: int
    eligible_percent: float
    rows: list[PreviewSubmitCrossmatchRow]


SubmitAcceptMode = Literal["no_candidates", "exactly_one", "both"]
SubmitRulesMode = Literal["and", "or"]


class SubmitCrossmatchV2Selection(pydantic.BaseModel):
    table_name: str = pydantic.Field(min_length=1, description="Layer 0 table name")
    row_filter: str = pydantic.Field(default="", description="SQL boolean on rawdata columns")
    accept_mode: SubmitAcceptMode = pydantic.Field(
        default="both",
        description="Accept zero survivors as NEW, exactly one as EXISTING, or both",
    )
    rules_mode: SubmitRulesMode = pydantic.Field(
        default="or",
        description="Combine rule masks with AND or OR; ignored when rules is empty",
    )
    rules: dict[str, dict[str, Any]] = pydantic.Field(
        default_factory=dict,
        description="Named submit rules and their parameters",
    )


class SubmitCrossmatchV2Params(SubmitCrossmatchV2Selection):
    batch_size: int = pydantic.Field(default=5000, ge=1, le=10_000, description="Records submitted per batch")


class StartSubmitCrossmatchV2Request(WriteRequest):
    params: dict[str, Any]


class StartSubmitCrossmatchV2Response(pydantic.BaseModel):
    task_id: str


class PreviewSubmitCrossmatchV2Request(SubmitCrossmatchV2Selection):
    sample_size: int = pydantic.Field(
        default=5000, ge=1, le=10_000, description="Eligible records sampled (usually the batch size)"
    )


class PreviewSubmitCrossmatchV2Candidate(pydantic.BaseModel):
    pgc: int
    ra: float | None = None
    dec: float | None = None
    distance_arcsec: float | None = None
    design: str | None = None


class PreviewSubmitCrossmatchV2Row(pydantic.BaseModel):
    record_id: RecordId
    outcome: str
    pgc: int | None = None
    candidates: list[PreviewSubmitCrossmatchV2Candidate] = pydantic.Field(default_factory=list)
    rules: dict[str, bool] | None = None
    designation: str | None = None
    ra: float | None = None
    dec: float | None = None


class PreviewSubmitCrossmatchV2Response(pydantic.BaseModel):
    sample_count: int
    total_count: int
    eligible_percent: float
    new_count: int
    existing_count: int
    rows: list[PreviewSubmitCrossmatchV2Row]


class SubmitCrossmatchManualSelection(pydantic.BaseModel):
    table_name: str = pydantic.Field(min_length=1, description="Layer 0 table name")
    row_filter: str = pydantic.Field(default="", description="SQL boolean on rawdata columns")


class SubmitCrossmatchManualParams(SubmitCrossmatchManualSelection):
    batch_size: int = pydantic.Field(default=5000, ge=1, le=10_000, description="Records submitted per batch")


class StartSubmitCrossmatchManualRequest(WriteRequest):
    params: dict[str, Any]


class StartSubmitCrossmatchManualResponse(pydantic.BaseModel):
    task_id: str


class PreviewSubmitCrossmatchManualRequest(SubmitCrossmatchManualSelection):
    sample_size: int = pydantic.Field(
        default=5000, ge=1, le=10_000, description="Eligible records sampled (usually the batch size)"
    )


class PreviewSubmitCrossmatchManualRow(pydantic.BaseModel):
    record_id: RecordId
    outcome: str
    pgc: int | None = None
    designation: str | None = None


class PreviewSubmitCrossmatchManualResponse(pydantic.BaseModel):
    sample_count: int
    total_count: int
    new_count: int
    existing_count: int
    rows: list[PreviewSubmitCrossmatchManualRow]


class PreviewStructuredUploadRequest(pydantic.BaseModel):
    catalog: str
    table_name: str
    expressions: dict[str, str]
    row_filter: str | None = None
    limit: int = pydantic.Field(default=20, ge=1, le=200)


class PreviewFieldError(pydantic.BaseModel):
    field: str
    message: str
    record_id: RecordId | None = None


class PreviewRow(pydantic.BaseModel):
    record_id: RecordId
    inputs: dict[str, Any]
    outputs: dict[str, Any]
    skipped_reason: str | None = None


class PreviewStructuredUploadResponse(pydantic.BaseModel):
    rows: list[PreviewRow]
    errors: list[PreviewFieldError]
    eligible_count: int
    total_count: int


class PatchColumnSpec(pydantic.BaseModel):
    ucd: str | None = None
    unit: str | None = None
    description: str | None = None


class PatchTableRequest(WriteRequest):
    table_name: str
    new_table_name: str | None = pydantic.Field(
        default=None,
        description="When set, renames the table.",
    )
    description: str | None = pydantic.Field(
        default=None,
        description="When set, replaces the human-readable description of the table",
    )
    note: str | None = pydantic.Field(
        default=None,
        description="When set, replaces the longer free-form note about the table",
    )
    datatype: enums.DataType | None = pydantic.Field(
        default=None,
        description="When set, replaces the table datatype.",
    )
    status: enums.TableStatus | None = pydantic.Field(
        default=None,
        description="When set, replaces the table status.",
    )
    columns: dict[str, PatchColumnSpec] = {}


class PatchTableResponse(pydantic.BaseModel):
    pass


class CreateSourceRequest(WriteRequest):
    title: str
    authors: list[str] = pydantic.Field(examples=[["Ivanov V.", "Johnson H."]])
    year: int = pydantic.Field(examples=[2006])


class CreateSourceResponse(pydantic.BaseModel):
    code: str


class NewStatusPayload(pydantic.BaseModel):
    record_ids: list[RecordId]
    triage_statuses: list[enums.RecordTriageStatus | None] = []

    @pydantic.model_validator(mode="after")
    def check_triage_length(self) -> NewStatusPayload:
        if self.triage_statuses and len(self.triage_statuses) != len(self.record_ids):
            raise ValueError("triage_statuses must have the same length as record_ids")
        return self


class ExistingStatusPayload(pydantic.BaseModel):
    record_ids: list[RecordId]
    pgcs: list[int]
    triage_statuses: list[enums.RecordTriageStatus | None] = []

    @pydantic.model_validator(mode="after")
    def check_lengths(self) -> ExistingStatusPayload:
        if len(self.pgcs) != len(self.record_ids):
            raise ValueError("pgcs must have the same length as record_ids")
        if self.triage_statuses and len(self.triage_statuses) != len(self.record_ids):
            raise ValueError("triage_statuses must have the same length as record_ids")
        return self


class CollidedStatusPayload(pydantic.BaseModel):
    record_ids: list[RecordId]
    possible_matches: list[list[int]]
    triage_statuses: list[enums.RecordTriageStatus | None] = []

    @pydantic.model_validator(mode="after")
    def check_lengths_and_non_empty(self) -> CollidedStatusPayload:
        if len(self.possible_matches) != len(self.record_ids):
            raise ValueError("possible_matches must have the same length as record_ids")
        for i, pm in enumerate(self.possible_matches):
            if not pm:
                raise ValueError(f"possible_matches[{i}] must be non-empty (status=collided)")
        if self.triage_statuses and len(self.triage_statuses) != len(self.record_ids):
            raise ValueError("triage_statuses must have the same length as record_ids")
        return self


class StatusesPayload(pydantic.BaseModel):
    new: NewStatusPayload | None = None
    existing: ExistingStatusPayload | None = None
    collided: CollidedStatusPayload | None = None

    @pydantic.model_validator(mode="after")
    def check_at_least_one(self) -> StatusesPayload:
        if not any([self.new, self.existing, self.collided]):
            raise ValueError("at least one of new, existing, collided must be present")
        if self.new is not None and not self.new.record_ids:
            raise ValueError("new.record_ids must be non-empty when present")
        if self.existing is not None and not self.existing.record_ids:
            raise ValueError("existing.record_ids must be non-empty when present")
        if self.collided is not None and not self.collided.record_ids:
            raise ValueError("collided.record_ids must be non-empty when present")
        return self


class SetCrossmatchResultsRequest(WriteRequest):
    statuses: StatusesPayload


class SetCrossmatchResultsResponse(pydantic.BaseModel):
    pass


MAX_ASSIGN_RECORD_PGC_IDS = 200_000


class RecordPgcAssignment(pydantic.BaseModel):
    record_id: RecordId
    pgc: int | None = None


class AssignRecordPgcsRequest(WriteRequest):
    record_ids: list[RecordId] | None = None
    assignments: list[RecordPgcAssignment] | None = None

    @pydantic.model_validator(mode="after")
    def check_modes(self) -> AssignRecordPgcsRequest:
        has_record_ids = bool(self.record_ids)
        has_assignments = bool(self.assignments)
        if has_record_ids == has_assignments:
            raise ValueError("exactly one of record_ids or assignments must be provided")
        if self.record_ids is not None:
            if len(self.record_ids) > MAX_ASSIGN_RECORD_PGC_IDS:
                raise ValueError(f"record_ids must not exceed {MAX_ASSIGN_RECORD_PGC_IDS}")
        if self.assignments is not None:
            if len(self.assignments) > MAX_ASSIGN_RECORD_PGC_IDS:
                raise ValueError(f"assignments must not exceed {MAX_ASSIGN_RECORD_PGC_IDS}")
            record_ids = [item.record_id for item in self.assignments]
            if len(record_ids) != len(set(record_ids)):
                raise ValueError("assignments must not contain duplicate record_ids")
        return self


class AssignRecordPgcsResponse(pydantic.BaseModel):
    pass


class MergePgcsMerge(pydantic.BaseModel):
    target_pgc: int
    source_pgcs: list[int] = pydantic.Field(min_length=1)

    @pydantic.model_validator(mode="after")
    def check_sources(self) -> MergePgcsMerge:
        if self.target_pgc in self.source_pgcs:
            raise ValueError("target_pgc must not appear in source_pgcs")
        if len(self.source_pgcs) != len(set(self.source_pgcs)):
            raise ValueError("source_pgcs must not contain duplicates")
        return self


class MergePgcsRequest(WriteRequest):
    merges: list[MergePgcsMerge] = pydantic.Field(min_length=1)

    @pydantic.model_validator(mode="after")
    def check_batch(self) -> MergePgcsRequest:
        targets = [merge.target_pgc for merge in self.merges]
        if len(targets) != len(set(targets)):
            raise ValueError("duplicate target_pgc in merges")

        target_set = set(targets)
        seen_sources: set[int] = set()
        for merge in self.merges:
            for source_pgc in merge.source_pgcs:
                if source_pgc in target_set:
                    raise ValueError(f"source_pgc {source_pgc} is also a target_pgc in the same request")
                if source_pgc in seen_sources:
                    raise ValueError(f"source_pgc {source_pgc} appears in multiple merges")
                seen_sources.add(source_pgc)
        return self


class MergePgcsResponse(pydantic.BaseModel):
    reassigned_records: int
    merges: int


class CatalogField(pydantic.BaseModel):
    name: str
    data_type: DatatypeEnum
    unit: str | None = None
    required: bool = True
    ucd: str | None = None
    description: str = ""


def field_from_column(col: postgres.ColumnInfo) -> CatalogField:
    return CatalogField(
        name=col.name,
        data_type=postgres_type_to_datatype(col.data_type),
        unit=col.unit,
        required=col.not_null,
        ucd=col.ucd,
        description=str(col.description) if col.description else "",
    )


class CatalogSchema(pydantic.BaseModel):
    catalog: str
    title: str
    description: str
    fields: list[CatalogField]


class GetCatalogsResponse(pydantic.BaseModel):
    catalogs: list[CatalogSchema]


def postgres_type_to_datatype(pg_type: str) -> DatatypeEnum:
    normalized = pg_type.lower().strip()
    if normalized == "array":
        return DatatypeEnum["array"]
    if normalized in {"boolean", "bool"}:
        return DatatypeEnum["boolean"]
    if normalized in {"json", "jsonb"}:
        return DatatypeEnum["json"]
    if normalized in {"text", "character varying", "character", "char", "user-defined", "name", "uuid"}:
        return DatatypeEnum["str"]
    if normalized in {"double precision", "real", "numeric", "float4", "float8"}:
        return DatatypeEnum["float"]
    if normalized in {"integer", "smallint", "serial", "int2", "int4"}:
        return DatatypeEnum["int"]
    if normalized in {"bigint", "int8"}:
        return DatatypeEnum["long"]
    if normalized in {
        "timestamp without time zone",
        "timestamp with time zone",
        "date",
        "time without time zone",
    }:
        return DatatypeEnum["timestamp without time zone"]
    if normalized in DatatypeEnum.__members__:
        return DatatypeEnum[normalized]
    raise ValueError(f"unsupported postgres type: {pg_type}")
