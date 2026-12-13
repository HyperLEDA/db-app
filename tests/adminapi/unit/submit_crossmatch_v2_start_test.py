from unittest import mock

import pytest

from app.adminapi.domain.crossmatch import CrossmatchManager
from app.lib.web.errors import RuleValidationError
from app.specs import adminapi


def test_start_submit_crossmatch_v2_rejects_unknown_rule() -> None:
    manager = CrossmatchManager(mock.Mock(), mock.Mock())
    with pytest.raises(RuleValidationError):
        manager.start_submit_v2(
            adminapi.StartSubmitCrossmatchV2Request(params={"table_name": "raw", "rules": {"nope": {}}})
        )
