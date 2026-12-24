from typing import Any

import orjson
from starlette.requests import Request

PARSED_JSON_STATE_ATTR = "parsed_json"


async def _cached_request_json(request: Request) -> Any:
    if hasattr(request.state, PARSED_JSON_STATE_ATTR):
        return getattr(request.state, PARSED_JSON_STATE_ATTR)
    parsed = orjson.loads(await request.body())
    setattr(request.state, PARSED_JSON_STATE_ATTR, parsed)
    return parsed


def install_request_json_cache() -> None:
    if Request.json is _cached_request_json:
        return
    Request.json = _cached_request_json
