from unittest import mock

import pytest

from app.adminapi.domain.crossmatch import CrossmatchManager
from app.lib.web.errors import RuleValidationError
from app.specs import adminapi


def test_start_select_crossmatch_requires_channel() -> None:
    manager = CrossmatchManager(mock.Mock(), mock.Mock())
    with pytest.raises(RuleValidationError):
        manager.start_v2(adminapi.StartSelectCrossmatchRequest(params={"table_name": "raw"}))
