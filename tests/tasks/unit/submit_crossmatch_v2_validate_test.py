import pytest
import structlog

from app.lib.web.errors import RuleValidationError
from app.specs import adminapi
from app.tasks.submit_crossmatch_v2.task import SubmitCrossmatchV2Task


def test_validate_params_rejects_unknown_rule() -> None:
    task = SubmitCrossmatchV2Task(structlog.get_logger())
    with pytest.raises(RuleValidationError):
        task.validate_params(
            adminapi.SubmitCrossmatchV2Params.model_validate({"table_name": "raw", "rules": {"nope": {}}})
        )
