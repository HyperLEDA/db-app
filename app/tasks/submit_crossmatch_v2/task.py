from collections.abc import Mapping
from typing import Any

import structlog

from app.lib.web.errors import NotFoundError, RuleValidationError
from app.specs import adminapi as spec
from app.tasks import artifacts, layer2_common, repository
from app.tasks.submit_crossmatch_v2 import engine
from app.tasks.submit_crossmatch_v2 import submit as crossmatch_submit_v2

_PREVIEW_SUBMIT_ROW_LIMIT = 100


class SubmitCrossmatchV2Task(layer2_common.Layer2StorageTask):
    def __init__(
        self,
        logger: structlog.stdlib.BoundLogger,
        params: Mapping[str, Any] | None = None,
        *,
        repo: repository.Repository | None = None,
    ) -> None:
        super().__init__(logger, repo=repo)
        self._params = dict(params or {})

    @classmethod
    def name(cls) -> str:
        return "submit-crossmatch-v2"

    def preview(self, request: spec.PreviewSubmitCrossmatchV2Request) -> spec.PreviewSubmitCrossmatchV2Response:
        try:
            selection = engine.selection_for(request)
        except ValueError as exc:
            raise RuleValidationError(str(exc)) from exc
        try:
            decisions, eligible_percent, total_count = self.repository.preview_submit_crossmatch_v2(
                selection, request.sample_size
            )
        except RuntimeError as exc:
            if "not in layer0.tables" not in str(exc):
                raise
            raise NotFoundError(entity_name="table", entity=request.table_name) from exc
        rows = self.repository.preview_submit_crossmatch_v2_rows(decisions)
        return spec.PreviewSubmitCrossmatchV2Response(
            sample_count=len(decisions),
            total_count=total_count,
            eligible_percent=eligible_percent,
            new_count=sum(row["outcome"] == "new" for row in rows),
            existing_count=sum(row["outcome"] == "existing" for row in rows),
            rows=[spec.PreviewSubmitCrossmatchV2Row.model_validate(row) for row in rows[:_PREVIEW_SUBMIT_ROW_LIMIT]],
        )

    def validate_params(self, params: spec.SubmitCrossmatchV2Params) -> None:
        _ = self
        try:
            crossmatch_submit_v2.selection_from(
                table_name=params.table_name,
                accept_mode=params.accept_mode,
                rules_mode=params.rules_mode,
                rules=params.rules,
                row_filter=params.row_filter,
            )
        except ValueError as exc:
            raise RuleValidationError(str(exc)) from exc

    def run(self) -> None:
        params = spec.SubmitCrossmatchV2Params.model_validate(self._params)
        progress = artifacts.ProgressTracker("submit-crossmatch-v2-progress")

        def on_progress(value: float, description: str) -> None:
            progress.update(value, description)

        def on_summary(rows: list[dict[str, Any]], description: str) -> None:
            artifacts.emit_table("submit-crossmatch-v2-summary", rows, description)

        engine.run(self.repository, params, on_progress, on_summary, self.log)
