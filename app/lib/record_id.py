from typing import Annotated

import pydantic

RECORD_ID_PREFIX = "rec_"


def format_record_id(record_id: int) -> str:
    return f"{RECORD_ID_PREFIX}{record_id}"


def parse_record_id(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("Invalid record_id")
    if isinstance(value, int):
        if value <= 0:
            raise ValueError("record_id must be positive")
        return value
    if isinstance(value, str):
        stripped = value.strip()
        digits = stripped.removeprefix(RECORD_ID_PREFIX)
        if not digits.isdigit() or digits.startswith("0"):
            raise ValueError(f"Invalid record_id: {value!r}")
        return int(digits)
    raise ValueError(f"Invalid record_id: {value!r}")


RecordId = Annotated[
    int,
    pydantic.BeforeValidator(parse_record_id),
    pydantic.PlainSerializer(format_record_id, return_type=str, when_used="json"),
    pydantic.WithJsonSchema({"type": "string", "examples": ["rec_1"]}),
]
