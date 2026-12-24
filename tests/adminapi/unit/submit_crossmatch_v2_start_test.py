from unittest import mock

import pytest

from app.adminapi.domain.crossmatch import CrossmatchManager
from app.lib.web.errors import RuleValidationError
from app.specs import adminapi


def test_start_submit_v2_validates_before_prefect() -> None:
    prefect = mock.Mock()
    tasks_preview = mock.Mock()
    tasks_preview.validate_submit_crossmatch_v2.side_effect = RuleValidationError("unknown rule 'nope'")
    manager = CrossmatchManager(mock.Mock(), prefect, tasks_preview)

    with pytest.raises(RuleValidationError, match="unknown rule"):
        manager.start_submit_v2(
            adminapi.StartSubmitCrossmatchV2Request(
                params={"table_name": "raw", "rules": {"nope": {}}},
            )
        )

    tasks_preview.validate_submit_crossmatch_v2.assert_called_once()
    prefect.create_flow_run.assert_not_called()


def test_start_submit_v2_creates_flow_after_validation() -> None:
    prefect = mock.Mock()
    prefect.create_flow_run.return_value = "flow-run-1"
    tasks_preview = mock.Mock()
    manager = CrossmatchManager(mock.Mock(), prefect, tasks_preview)

    response = manager.start_submit_v2(
        adminapi.StartSubmitCrossmatchV2Request(
            params={"table_name": "raw", "accept_mode": "both", "rules_mode": "and", "rules": {}},
        )
    )

    assert response.task_id == "flow-run-1"
    params = adminapi.SubmitCrossmatchV2Params.model_validate(
        {"table_name": "raw", "accept_mode": "both", "rules_mode": "and", "rules": {}}
    )
    tasks_preview.validate_submit_crossmatch_v2.assert_called_once_with(params)
    prefect.create_flow_run.assert_called_once_with(
        name="Submit crossmatch v2/submit-crossmatch-v2",
        parameters={"params": params.model_dump()},
    )


def test_start_submit_v2_rejects_invalid_params_before_validate() -> None:
    prefect = mock.Mock()
    tasks_preview = mock.Mock()
    manager = CrossmatchManager(mock.Mock(), prefect, tasks_preview)

    with pytest.raises(RuleValidationError):
        manager.start_submit_v2(adminapi.StartSubmitCrossmatchV2Request(params={"batch_size": 10}))

    tasks_preview.validate_submit_crossmatch_v2.assert_not_called()
    prefect.create_flow_run.assert_not_called()
