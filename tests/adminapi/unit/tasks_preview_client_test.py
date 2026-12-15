import io
import json
import urllib.error
from unittest import mock

import pytest

from app.adminapi.clients.tasks_preview import TasksPreviewClient
from app.lib.web import errors
from app.specs import adminapi


def _http_response(body: bytes, status: int = 200) -> mock.MagicMock:
    response = mock.MagicMock()
    response.read.return_value = body
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    response.status = status
    return response


def test_preview_crossmatch_returns_typed_response() -> None:
    payload = {
        "data": {
            "total_count": 10,
            "eligible_count": 4,
            "sample_count": 4,
            "statistics": [],
        }
    }
    client = TasksPreviewClient("http://tasks-worker:8083", "secret", timeout_seconds=12)
    with mock.patch("urllib.request.urlopen", return_value=_http_response(json.dumps(payload).encode())) as urlopen:
        result = client.preview_crossmatch(
            adminapi.PreviewCrossmatchRequest(table_name="raw", radius_arcsec=30, sample_size=100)
        )

    assert result.total_count == 10
    assert result.eligible_count == 4
    assert result.sample_count == 4
    request = urlopen.call_args.args[0]
    assert request.full_url == "http://tasks-worker:8083/internal/v1/previews/crossmatch"
    assert request.get_header("Authorization") == "Bearer secret"
    assert urlopen.call_args.kwargs["timeout"] == 12


def test_preview_preserves_upstream_application_error() -> None:
    payload = {"code": "validation_error", "status": 400, "message": "bad radius"}
    http_error = urllib.error.HTTPError(
        url="http://tasks-worker:8083/internal/v1/previews/crossmatch",
        code=400,
        msg="Bad Request",
        hdrs=None,
        fp=io.BytesIO(json.dumps(payload).encode()),
    )
    client = TasksPreviewClient("http://tasks-worker:8083", "secret")
    with mock.patch("urllib.request.urlopen", side_effect=http_error):
        with pytest.raises(errors.APIError) as exc_info:
            client.preview_crossmatch(
                adminapi.PreviewCrossmatchRequest(table_name="raw", radius_arcsec=30, sample_size=100)
            )

    assert exc_info.value.dict() == payload
    assert exc_info.value.status() == 400


def test_preview_preserves_not_found_error() -> None:
    payload = {"code": "not_found", "status": 404, "message": "table 'raw' was not found"}
    http_error = urllib.error.HTTPError(
        url="http://tasks-worker:8083/internal/v1/previews/crossmatch",
        code=404,
        msg="Not Found",
        hdrs=None,
        fp=io.BytesIO(json.dumps(payload).encode()),
    )
    client = TasksPreviewClient("http://tasks-worker:8083", "secret")
    with mock.patch("urllib.request.urlopen", side_effect=http_error):
        with pytest.raises(errors.APIError) as exc_info:
            client.preview_crossmatch(
                adminapi.PreviewCrossmatchRequest(table_name="raw", radius_arcsec=30, sample_size=100)
            )

    assert exc_info.value.dict() == payload


def test_connection_failure_becomes_internal_error() -> None:
    client = TasksPreviewClient("http://tasks-worker:8083", "secret")
    with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
        with pytest.raises(errors.InternalError, match="unreachable"):
            client.preview_crossmatch(
                adminapi.PreviewCrossmatchRequest(table_name="raw", radius_arcsec=30, sample_size=100)
            )


def test_timeout_becomes_internal_error() -> None:
    client = TasksPreviewClient("http://tasks-worker:8083", "secret")
    with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()):
        with pytest.raises(errors.InternalError, match="timed out"):
            client.preview_crossmatch(
                adminapi.PreviewCrossmatchRequest(table_name="raw", radius_arcsec=30, sample_size=100)
            )


def test_invalid_success_payload_becomes_internal_error() -> None:
    client = TasksPreviewClient("http://tasks-worker:8083", "secret")
    with mock.patch("urllib.request.urlopen", return_value=_http_response(b'{"oops": true}')):
        with pytest.raises(errors.InternalError, match="invalid response"):
            client.preview_crossmatch(
                adminapi.PreviewCrossmatchRequest(table_name="raw", radius_arcsec=30, sample_size=100)
            )


def test_validate_submit_crossmatch_v2_accepts_204() -> None:
    client = TasksPreviewClient("http://tasks-worker:8083", "secret")
    with mock.patch("urllib.request.urlopen", return_value=_http_response(b"", status=204)) as urlopen:
        client.validate_submit_crossmatch_v2(
            adminapi.SubmitCrossmatchV2Params.model_validate({"table_name": "raw", "rules": {}})
        )

    request = urlopen.call_args.args[0]
    assert request.full_url == "http://tasks-worker:8083/internal/v1/validate/submit-crossmatch-v2"
