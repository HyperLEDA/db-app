from typing import final

import structlog

from app.lib.web import server
from app.specs import adminapi as spec
from app.tasks import repository
from app.tasks.crossmatch.task import CrossmatchTask
from app.tasks.select_crossmatch.task import SelectCrossmatchTask
from app.tasks.structured_upload import StructuredCatalogUploadTask
from app.tasks.submit_crossmatch.task import SubmitCrossmatchTask
from app.tasks.submit_crossmatch_manual.task import SubmitCrossmatchManualTask
from app.tasks.submit_crossmatch_v2.task import SubmitCrossmatchV2Task


@final
class TasksPreviewAPI:
    def __init__(
        self,
        repo: repository.Repository,
        logger: structlog.stdlib.BoundLogger,
    ) -> None:
        self._structured_upload = StructuredCatalogUploadTask(logger, repo=repo)
        self._crossmatch = CrossmatchTask(logger, repo=repo)
        self._select_crossmatch = SelectCrossmatchTask(logger, repo=repo)
        self._submit_crossmatch = SubmitCrossmatchTask(logger, repo=repo)
        self._submit_crossmatch_v2 = SubmitCrossmatchV2Task(logger, repo=repo)
        self._submit_crossmatch_manual = SubmitCrossmatchManualTask(logger, repo=repo)

    def preview_structured_upload(
        self, request: spec.PreviewStructuredUploadRequest
    ) -> server.APIOkResponse[spec.PreviewStructuredUploadResponse]:
        return server.APIOkResponse(data=self._structured_upload.preview(request))

    def preview_crossmatch(
        self, request: spec.PreviewCrossmatchRequest
    ) -> server.APIOkResponse[spec.PreviewCrossmatchResponse]:
        return server.APIOkResponse(data=self._crossmatch.preview(request))

    def preview_select_crossmatch(
        self, request: spec.PreviewSelectCrossmatchRequest
    ) -> server.APIOkResponse[spec.PreviewSelectCrossmatchResponse]:
        return server.APIOkResponse(data=self._select_crossmatch.preview(request))

    def preview_submit_crossmatch(
        self, request: spec.PreviewSubmitCrossmatchRequest
    ) -> server.APIOkResponse[spec.PreviewSubmitCrossmatchResponse]:
        return server.APIOkResponse(data=self._submit_crossmatch.preview(request))

    def preview_submit_crossmatch_v2(
        self, request: spec.PreviewSubmitCrossmatchV2Request
    ) -> server.APIOkResponse[spec.PreviewSubmitCrossmatchV2Response]:
        return server.APIOkResponse(data=self._submit_crossmatch_v2.preview(request))

    def preview_submit_crossmatch_manual(
        self, request: spec.PreviewSubmitCrossmatchManualRequest
    ) -> server.APIOkResponse[spec.PreviewSubmitCrossmatchManualResponse]:
        return server.APIOkResponse(data=self._submit_crossmatch_manual.preview(request))

    def validate_submit_crossmatch_v2(self, request: spec.SubmitCrossmatchV2Params) -> None:
        self._submit_crossmatch_v2.validate_params(request)
