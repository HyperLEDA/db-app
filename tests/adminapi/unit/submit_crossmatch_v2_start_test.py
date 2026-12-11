from unittest import mock

import pytest

from app.adminapi.domain.crossmatch import CrossmatchManager
from app.lib.web.errors import RuleValidationError
from app.specs import adminapi


def test_start_submit_crossmatch_v2() -> None:
    prefect = mock.Mock()
    prefect.create_flow_run.return_value = "run-v2"
    manager = CrossmatchManager(mock.Mock(), prefect)
    assert (
        manager.start_submit_v2(
            adminapi.StartSubmitCrossmatchV2Request(
                params={
                    "table_name": "raw",
                    "accept_mode": "both",
                    "rules_mode": "or",
                    "rules": {"within_radius": {"radius_arcsec": 60}},
                }
            )
        ).task_id
        == "run-v2"
    )
    prefect.create_flow_run.assert_called_once_with(
        name="Submit crossmatch v2/submit-crossmatch-v2",
        parameters={
            "params": {
                "table_name": "raw",
                "row_filter": "",
                "include_manual": False,
                "accept_mode": "both",
                "rules_mode": "or",
                "rules": {"within_radius": {"radius_arcsec": 60}},
                "batch_size": 5000,
            }
        },
    )
    with pytest.raises(RuleValidationError):
        manager.start_submit_v2(
            adminapi.StartSubmitCrossmatchV2Request(params={"table_name": "raw", "rules": {"nope": {}}})
        )


def test_submit_crossmatch_v2_params_defaults() -> None:
    params = adminapi.SubmitCrossmatchV2Params.model_validate({"table_name": "raw"})
    assert params.accept_mode == "both"
    assert params.rules_mode == "or"
    assert params.rules == {}
    assert params.include_manual is False
    assert params.batch_size == 5000
