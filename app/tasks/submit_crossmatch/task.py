from collections.abc import Mapping
from typing import Any

import structlog

from app.lib.web.errors import NotFoundError
from app.specs import adminapi as spec
from app.tasks import artifacts, layer2_common, repository
from app.tasks.submit_crossmatch import engine

_PREVIEW_SUBMIT_ROW_LIMIT = 100


class SubmitCrossmatchTask(layer2_common.Layer2StorageTask):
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
        return "submit-crossmatch"

    def preview(self, request: spec.PreviewSubmitCrossmatchRequest) -> spec.PreviewSubmitCrossmatchResponse:
        selection = engine.selection_for(request)
        try:
            eligible_percent = self.repository.estimate_submit_eligible_percent(selection)
            rows = self.repository.preview_submit_crossmatch(selection, request.sample_size)
        except RuntimeError as exc:
            if "not in layer0.tables" not in str(exc):
                raise
            raise NotFoundError(entity_name="table", entity=request.table_name) from exc
        return spec.PreviewSubmitCrossmatchResponse(
            sample_count=len(rows),
            new_count=sum(row["outcome"] == "new" for row in rows),
            existing_count=sum(row["outcome"] == "existing" for row in rows),
            eligible_percent=eligible_percent,
            rows=[spec.PreviewSubmitCrossmatchRow.model_validate(row) for row in rows[:_PREVIEW_SUBMIT_ROW_LIMIT]],
        )

    def run(self) -> None:
        params = spec.SubmitCrossmatchParams.model_validate(self._params)
        progress = artifacts.ProgressTracker("submit-crossmatch-progress")

        def on_progress(value: float, description: str) -> None:
            progress.update(value, description)

        def on_summary(rows: list[dict[str, Any]], description: str) -> None:
            artifacts.emit_table("submit-crossmatch-summary", rows, description)

        engine.run(self.repository, params, on_progress, on_summary, self.log)
