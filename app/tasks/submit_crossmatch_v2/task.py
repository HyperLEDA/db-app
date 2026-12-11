from collections.abc import Mapping
from typing import Any

import structlog

from app.specs import adminapi as spec
from app.tasks import artifacts, layer2_common
from app.tasks.submit_crossmatch_v2 import engine


class SubmitCrossmatchV2Task(layer2_common.Layer2StorageTask):
    def __init__(self, logger: structlog.stdlib.BoundLogger, params: Mapping[str, Any]) -> None:
        super().__init__(logger)
        self._params = dict(params)

    @classmethod
    def name(cls) -> str:
        return "submit-crossmatch-v2"

    def run(self) -> None:
        params = spec.SubmitCrossmatchV2Params.model_validate(self._params)
        progress = artifacts.ProgressTracker("submit-crossmatch-v2-progress")

        def on_progress(value: float, description: str) -> None:
            progress.update(value, description)

        def on_summary(rows: list[dict[str, Any]], description: str) -> None:
            artifacts.emit_table("submit-crossmatch-v2-summary", rows, description)

        engine.run(self.repository, params, on_progress, on_summary, self.log)
