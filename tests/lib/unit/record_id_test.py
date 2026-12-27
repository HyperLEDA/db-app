from typing import Any

import pydantic
import pytest

from app.lib import record_id


class _Model(pydantic.BaseModel):
    id: record_id.RecordId


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (1, 1),
        (9876543210, 9876543210),
        ("rec_1", 1),
        ("rec_42", 42),
        ("42", 42),
    ],
)
def test_record_id_parses_and_serializes(raw: Any, expected: int) -> None:
    parsed = _Model(id=raw)
    assert parsed.id == expected
    assert isinstance(parsed.id, int)
    assert parsed.model_dump() == {"id": expected}
    assert parsed.model_dump(mode="json") == {"id": f"rec_{expected}"}


@pytest.mark.parametrize(
    "bad",
    [
        0,
        -1,
        True,
        False,
        "",
        "0",
        "rec_",
        "rec_0",
        "rec_-5",
        "rec_abc",
        "rec_01",
        "01",
        "r1",
        "6381dbe5-1a87-9eef-9861-909641189bc4",
        1.5,
        None,
    ],
)
def test_record_id_rejects_invalid_values(bad: Any) -> None:
    with pytest.raises(pydantic.ValidationError):
        _Model(id=bad)
