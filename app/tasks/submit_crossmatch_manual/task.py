from collections.abc import Mapping
from typing import Any

import structlog

from app.lib.web.errors import NotFoundError, RuleValidationError
from app.specs import adminapi as spec
from app.tasks import artifacts, layer2_common, repository
from app.tasks.submit_crossmatch_manual import engine

_PREVIEW_SUBMIT_ROW_LIMIT = 100


class SubmitCrossmatchManualTask(layer2_common.Layer2StorageTask):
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
        return "submit-crossmatch-manual"

    def preview(self, request: spec.PreviewSubmitCrossmatchManualRequest) -> spec.PreviewSubmitCrossmatchManualResponse:
        try:
            selection = engine.selection_for(request)
        except ValueError as exc:
            raise RuleValidationError(str(exc)) from exc
        try:
            decisions, total_count = self.repository.preview_submit_crossmatch_manual(selection, request.sample_size)
        except RuntimeError as exc:
            if "not in layer0.tables" not in str(exc):
                raise
            raise NotFoundError(entity_name="table", entity=request.table_name) from exc
        rows = self.repository.preview_submit_crossmatch_manual_rows(decisions)
        return spec.PreviewSubmitCrossmatchManualResponse(
            sample_count=len(decisions),
            total_count=total_count,
            new_count=sum(row["outcome"] == "new" for row in rows),
            existing_count=sum(row["outcome"] == "existing" for row in rows),
            rows=[
                spec.PreviewSubmitCrossmatchManualRow.model_validate(row) for row in rows[:_PREVIEW_SUBMIT_ROW_LIMIT]
            ],
        )

    def run(self) -> None:
        params = spec.SubmitCrossmatchManualParams.model_validate(self._params)
        progress = artifacts.ProgressTracker("submit-crossmatch-manual-progress")

        def on_progress(value: float, description: str) -> None:
            progress.update(value, description)

        def on_summary(rows: list[dict[str, Any]], description: str) -> None:
            artifacts.emit_table("submit-crossmatch-manual-summary", rows, description)

        engine.run(self.repository, params, on_progress, on_summary, self.log)
