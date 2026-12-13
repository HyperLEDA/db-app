from unittest import mock

from app.adminapi.domain.crossmatch import CrossmatchManager
from app.specs import adminapi


def test_start_submit_crossmatch_manual() -> None:
    prefect = mock.Mock()
    prefect.create_flow_run.return_value = "run-manual"
    manager = CrossmatchManager(mock.Mock(), prefect)
    assert (
        manager.start_submit_manual(
            adminapi.StartSubmitCrossmatchManualRequest(params={"table_name": "raw", "row_filter": "mag < 15"})
        ).task_id
        == "run-manual"
    )
    prefect.create_flow_run.assert_called_once_with(
        name="Submit crossmatch manual/submit-crossmatch-manual",
        parameters={
            "params": {
                "table_name": "raw",
                "row_filter": "mag < 15",
                "batch_size": 5000,
            }
        },
    )
