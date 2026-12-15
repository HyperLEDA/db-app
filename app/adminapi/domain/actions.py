from typing import final

import psycopg

from app.adminapi import clients, repository
from app.adminapi.domain import (
    catalogs,
    crossmatch,
    layer1_write,
    pgc,
    references,
    sources,
    table_upload,
)
from app.adminapi.presentation import interface
from app.lib.tap import types as tap_types
from app.lib.web import errors
from app.specs import adminapi as spec

_ADMIN_TAP_SYNC_QUERY_TIMEOUT_SECONDS = 120


def _json_cell(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


@final
class Actions(interface.Actions):
    def __init__(
        self,
        repo: repository.Repository,
        clients: clients.Clients,
    ):
        self._repo = repo
        self.source_manager = sources.SourceManager(repo)
        self.table_upload_manager = table_upload.TableUploadManager(
            repo,
            clients,
        )
        self._tasks_preview = clients.tasks_preview
        self.crossmatch_manager = crossmatch.CrossmatchManager(repo, clients.prefect, clients.tasks_preview)
        self.pgc_manager = pgc.PgcManager(repo)
        self.layer1_writer = layer1_write.Layer1Writer(repo, clients.prefect)
        self.catalog_manager = catalogs.CatalogManager(repo)
        self.references_manager = references.ReferencesManager(repo)

    def create_source(self, r: spec.CreateSourceRequest) -> spec.CreateSourceResponse:
        return self.source_manager.create_source(r)

    def add_data(self, r: spec.AddDataRequest) -> spec.AddDataResponse:
        return self.table_upload_manager.add_data(r)

    def create_table(self, r: spec.CreateTableRequest) -> tuple[spec.CreateTableResponse, bool]:
        return self.table_upload_manager.create_table(r)

    def patch_table(self, r: spec.PatchTableRequest) -> spec.PatchTableResponse:
        return self.table_upload_manager.patch_table(r)

    def get_table(self, r: spec.GetTableRequest) -> spec.GetTableResponse:
        return self.table_upload_manager.get_table(r)

    def get_table_list(self, r: spec.GetTableListRequest) -> spec.GetTableListResponse:
        return self.table_upload_manager.get_table_list(r)

    def get_catalogs(self) -> spec.GetCatalogsResponse:
        return self.catalog_manager.get_catalogs()

    def get_records(self, r: spec.GetRecordsRequest) -> spec.GetRecordsResponse:
        return self.table_upload_manager.get_records(r)

    def save_structured_data(self, r: spec.SaveStructuredDataRequest) -> spec.SaveStructuredDataResponse:
        return self.layer1_writer.save_data(r)

    def start_structured_upload(self, r: spec.StartStructuredUploadRequest) -> spec.StartStructuredUploadResponse:
        return self.layer1_writer.start_upload(r)

    def preview_structured_upload(self, r: spec.PreviewStructuredUploadRequest) -> spec.PreviewStructuredUploadResponse:
        return self._tasks_preview.preview_structured_upload(r)

    def start_crossmatch(self, r: spec.StartCrossmatchRequest) -> spec.StartCrossmatchResponse:
        return self.crossmatch_manager.start(r)

    def preview_crossmatch(self, r: spec.PreviewCrossmatchRequest) -> spec.PreviewCrossmatchResponse:
        return self._tasks_preview.preview_crossmatch(r)

    def start_select_crossmatch(self, r: spec.StartSelectCrossmatchRequest) -> spec.StartSelectCrossmatchResponse:
        return self.crossmatch_manager.start_v2(r)

    def preview_select_crossmatch(self, r: spec.PreviewSelectCrossmatchRequest) -> spec.PreviewSelectCrossmatchResponse:
        return self._tasks_preview.preview_select_crossmatch(r)

    def start_submit_crossmatch(self, r: spec.StartSubmitCrossmatchRequest) -> spec.StartSubmitCrossmatchResponse:
        return self.crossmatch_manager.start_submit(r)

    def preview_submit_crossmatch(self, r: spec.PreviewSubmitCrossmatchRequest) -> spec.PreviewSubmitCrossmatchResponse:
        return self._tasks_preview.preview_submit_crossmatch(r)

    def start_submit_crossmatch_v2(
        self, r: spec.StartSubmitCrossmatchV2Request
    ) -> spec.StartSubmitCrossmatchV2Response:
        return self.crossmatch_manager.start_submit_v2(r)

    def preview_submit_crossmatch_v2(
        self, r: spec.PreviewSubmitCrossmatchV2Request
    ) -> spec.PreviewSubmitCrossmatchV2Response:
        return self._tasks_preview.preview_submit_crossmatch_v2(r)

    def start_submit_crossmatch_manual(
        self, r: spec.StartSubmitCrossmatchManualRequest
    ) -> spec.StartSubmitCrossmatchManualResponse:
        return self.crossmatch_manager.start_submit_manual(r)

    def preview_submit_crossmatch_manual(
        self, r: spec.PreviewSubmitCrossmatchManualRequest
    ) -> spec.PreviewSubmitCrossmatchManualResponse:
        return self._tasks_preview.preview_submit_crossmatch_manual(r)

    def set_crossmatch_results(self, r: spec.SetCrossmatchResultsRequest) -> spec.SetCrossmatchResultsResponse:
        return self.crossmatch_manager.set_crossmatch_results(r)

    def assign_record_pgcs(self, r: spec.AssignRecordPgcsRequest) -> spec.AssignRecordPgcsResponse:
        return self.crossmatch_manager.assign_record_pgcs(r)

    def merge_pgcs(self, r: spec.MergePgcsRequest) -> spec.MergePgcsResponse:
        return self.pgc_manager.merge_pgcs(r)

    def tap_sync(self, request: spec.TAPSyncRequest) -> spec.TAPSyncResponse:
        try:
            result = self._repo.query_with_metadata(
                request.query,
                request.maxrec,
                timeout_seconds=_ADMIN_TAP_SYNC_QUERY_TIMEOUT_SECONDS,
            )
        except psycopg.Error as e:
            raise errors.RuleValidationError(str(e)) from e
        columns: list[spec.TAPVOTableColumn] = []
        for col in result.columns:
            datatype = tap_types.python_to_tap_datatype(col.sample_value)
            columns.append(
                spec.TAPVOTableColumn(
                    name=col.column_name,
                    datatype=datatype,
                    arraysize="*" if datatype == "char" else None,
                )
            )
        data = [[_json_cell(cell) for cell in row] for row in result.rows]
        return spec.TAPSyncResponse(
            resource=spec.TAPVOTableResource(
                table=spec.TAPVOTableTable(columns=columns, data=data),
            )
        )

    def list_references(self) -> spec.ListReferencesResponse:
        return self.references_manager.list_references()

    def list_reference_rows(
        self,
        schema: str,
        table: str,
        request: spec.ListReferenceRowsRequest,
    ) -> spec.ListReferenceRowsResponse:
        return self.references_manager.list_rows(schema, table, request)

    def list_reference_field_options(
        self,
        schema: str,
        table: str,
        field: str,
        request: spec.ListReferenceFieldOptionsRequest,
    ) -> spec.ListReferenceFieldOptionsResponse:
        return self.references_manager.list_field_options(schema, table, field, request)

    def create_reference_row(
        self,
        schema: str,
        table: str,
        request: spec.CreateReferenceRowRequest,
    ) -> spec.CreateReferenceRowResponse:
        return self.references_manager.create_row(schema, table, request)

    def patch_reference_row(
        self,
        schema: str,
        table: str,
        request: spec.PatchReferenceRowRequest,
    ) -> spec.PatchReferenceRowResponse:
        return self.references_manager.patch_row(schema, table, request)
