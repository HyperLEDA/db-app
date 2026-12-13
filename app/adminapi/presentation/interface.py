import abc

from app.specs import adminapi as spec


class Actions(abc.ABC):
    @abc.abstractmethod
    def add_data(self, r: spec.AddDataRequest) -> spec.AddDataResponse:
        pass

    @abc.abstractmethod
    def create_table(self, r: spec.CreateTableRequest) -> tuple[spec.CreateTableResponse, bool]:
        pass

    @abc.abstractmethod
    def get_table(self, r: spec.GetTableRequest) -> spec.GetTableResponse:
        pass

    @abc.abstractmethod
    def get_table_list(self, r: spec.GetTableListRequest) -> spec.GetTableListResponse:
        pass

    @abc.abstractmethod
    def get_catalogs(self) -> spec.GetCatalogsResponse:
        pass

    @abc.abstractmethod
    def patch_table(self, r: spec.PatchTableRequest) -> spec.PatchTableResponse:
        pass

    @abc.abstractmethod
    def create_source(self, r: spec.CreateSourceRequest) -> spec.CreateSourceResponse:
        pass

    @abc.abstractmethod
    def get_records(self, r: spec.GetRecordsRequest) -> spec.GetRecordsResponse:
        pass

    @abc.abstractmethod
    def save_structured_data(self, r: spec.SaveStructuredDataRequest) -> spec.SaveStructuredDataResponse:
        pass

    @abc.abstractmethod
    def start_structured_upload(self, r: spec.StartStructuredUploadRequest) -> spec.StartStructuredUploadResponse:
        pass

    @abc.abstractmethod
    def preview_structured_upload(self, r: spec.PreviewStructuredUploadRequest) -> spec.PreviewStructuredUploadResponse:
        pass

    @abc.abstractmethod
    def start_crossmatch(self, r: spec.StartCrossmatchRequest) -> spec.StartCrossmatchResponse:
        pass

    @abc.abstractmethod
    def preview_crossmatch(self, r: spec.PreviewCrossmatchRequest) -> spec.PreviewCrossmatchResponse:
        pass

    @abc.abstractmethod
    def start_select_crossmatch(self, r: spec.StartSelectCrossmatchRequest) -> spec.StartSelectCrossmatchResponse:
        pass

    @abc.abstractmethod
    def preview_select_crossmatch(self, r: spec.PreviewSelectCrossmatchRequest) -> spec.PreviewSelectCrossmatchResponse:
        pass

    @abc.abstractmethod
    def start_submit_crossmatch(self, r: spec.StartSubmitCrossmatchRequest) -> spec.StartSubmitCrossmatchResponse:
        pass

    @abc.abstractmethod
    def preview_submit_crossmatch(self, r: spec.PreviewSubmitCrossmatchRequest) -> spec.PreviewSubmitCrossmatchResponse:
        pass

    @abc.abstractmethod
    def start_submit_crossmatch_v2(
        self, r: spec.StartSubmitCrossmatchV2Request
    ) -> spec.StartSubmitCrossmatchV2Response:
        pass

    @abc.abstractmethod
    def preview_submit_crossmatch_v2(
        self, r: spec.PreviewSubmitCrossmatchV2Request
    ) -> spec.PreviewSubmitCrossmatchV2Response:
        pass

    @abc.abstractmethod
    def start_submit_crossmatch_manual(
        self, r: spec.StartSubmitCrossmatchManualRequest
    ) -> spec.StartSubmitCrossmatchManualResponse:
        pass

    @abc.abstractmethod
    def preview_submit_crossmatch_manual(
        self, r: spec.PreviewSubmitCrossmatchManualRequest
    ) -> spec.PreviewSubmitCrossmatchManualResponse:
        pass

    @abc.abstractmethod
    def set_crossmatch_results(self, r: spec.SetCrossmatchResultsRequest) -> spec.SetCrossmatchResultsResponse:
        pass

    @abc.abstractmethod
    def assign_record_pgcs(self, r: spec.AssignRecordPgcsRequest) -> spec.AssignRecordPgcsResponse:
        pass

    @abc.abstractmethod
    def merge_pgcs(self, r: spec.MergePgcsRequest) -> spec.MergePgcsResponse:
        pass

    @abc.abstractmethod
    def tap_sync(self, request: spec.TAPSyncRequest) -> spec.TAPSyncResponse:
        pass

    @abc.abstractmethod
    def list_references(self) -> spec.ListReferencesResponse:
        pass

    @abc.abstractmethod
    def list_reference_rows(
        self,
        schema: str,
        table: str,
        request: spec.ListReferenceRowsRequest,
    ) -> spec.ListReferenceRowsResponse:
        pass

    @abc.abstractmethod
    def list_reference_field_options(
        self,
        schema: str,
        table: str,
        field: str,
        request: spec.ListReferenceFieldOptionsRequest,
    ) -> spec.ListReferenceFieldOptionsResponse:
        pass

    @abc.abstractmethod
    def create_reference_row(
        self,
        schema: str,
        table: str,
        request: spec.CreateReferenceRowRequest,
    ) -> spec.CreateReferenceRowResponse:
        pass

    @abc.abstractmethod
    def patch_reference_row(
        self,
        schema: str,
        table: str,
        request: spec.PatchReferenceRowRequest,
    ) -> spec.PatchReferenceRowResponse:
        pass
