from typing import Any

from starlette.requests import Request

PARSED_JSON_STATE_ATTR = "parsed_json"
_original_request_json = Request.json


async def _cached_request_json(request: Request) -> Any:
    if hasattr(request.state, PARSED_JSON_STATE_ATTR):
        return getattr(request.state, PARSED_JSON_STATE_ATTR)
    parsed = await _original_request_json(request)
    setattr(request.state, PARSED_JSON_STATE_ATTR, parsed)
    return parsed


def install_request_json_cache() -> None:
    if Request.json is _cached_request_json:
        return
    Request.json = _cached_request_json
