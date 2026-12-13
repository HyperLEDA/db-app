from unittest import mock

import pytest

from app.adminapi.domain.crossmatch import CrossmatchManager
from app.lib.web.errors import RuleValidationError
from app.specs import adminapi


def test_start_select_crossmatch() -> None:
    prefect = mock.Mock()
    prefect.create_flow_run.return_value = "run-v2"
    manager = CrossmatchManager(mock.Mock(), prefect)
    assert (
        manager.start_v2(
            adminapi.StartSelectCrossmatchRequest(
                params={"table_name": "raw", "use_coordinates": True, "radius_arcsec": 5.0}
            )
        ).task_id
        == "run-v2"
    )
    prefect.create_flow_run.assert_called_once_with(
        name="Select crossmatch/select-crossmatch",
        parameters={
            "params": {
                "table_name": "raw",
                "use_coordinates": True,
                "use_names": False,
                "radius_arcsec": 5.0,
                "pgc_column": "",
                "row_filter": "",
                "batch_size": 1000,
            }
        },
    )
    with pytest.raises(RuleValidationError):
        manager.start_v2(adminapi.StartSelectCrossmatchRequest(params={"table_name": "raw"}))
