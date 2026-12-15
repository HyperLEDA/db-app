from unittest import mock

import pytest
from fastapi import testclient

from app.lib.web import server
from app.lib.web.server import config as server_config
from app.specs import adminapi
from app.tasks.preview_api.api import TasksPreviewAPI
from app.tasks.preview_api.server import Server

_PREVIEW_CALLS: list[object] = []
_VALIDATE_CALLS: list[object] = []


def _preview_crossmatch(
    request: adminapi.PreviewCrossmatchRequest,
) -> server.APIOkResponse[adminapi.PreviewCrossmatchResponse]:
    _PREVIEW_CALLS.append(request)
    return server.APIOkResponse(
        data=adminapi.PreviewCrossmatchResponse(total_count=0, eligible_count=0, sample_count=0, statistics=[])
    )


def _validate_submit_crossmatch_v2(request: adminapi.SubmitCrossmatchV2Params) -> None:
    _VALIDATE_CALLS.append(request)


@pytest.fixture
def api() -> TasksPreviewAPI:
    _PREVIEW_CALLS.clear()
    _VALIDATE_CALLS.clear()
    instance = TasksPreviewAPI(mock.Mock(), mock.Mock())
    instance.preview_crossmatch = _preview_crossmatch
    instance.validate_submit_crossmatch_v2 = _validate_submit_crossmatch_v2
    return instance


@pytest.fixture
def client(api: TasksPreviewAPI) -> testclient.TestClient:
    server_obj = Server(
        api,
        server_config.ServerConfig(path_prefix="/tasks/api", port=8083),
        mock.Mock(),
        auth_enabled=True,
        internal_token="secret-token",
    )
    return testclient.TestClient(server_obj.app)


def test_browser_preview_requires_auth(client: testclient.TestClient) -> None:
    response = client.post("/tasks/api/v1/previews/crossmatch", json={"table_name": "raw", "radius_arcsec": 30})
    assert response.status_code == 401


def test_browser_preview_with_remote_user(client: testclient.TestClient) -> None:
    response = client.post(
        "/tasks/api/v1/previews/crossmatch",
        json={"table_name": "raw", "radius_arcsec": 30},
        headers={"Remote-User": "admin"},
    )
    assert response.status_code == 200
    assert response.json()["data"]["sample_count"] == 0
    assert len(_PREVIEW_CALLS) == 1


def test_internal_preview_rejects_missing_token(client: testclient.TestClient) -> None:
    response = client.post("/internal/v1/previews/crossmatch", json={"table_name": "raw", "radius_arcsec": 30})
    assert response.status_code == 401


def test_internal_preview_rejects_bad_token(client: testclient.TestClient) -> None:
    response = client.post(
        "/internal/v1/previews/crossmatch",
        json={"table_name": "raw", "radius_arcsec": 30},
        headers={"Authorization": "Bearer wrong"},
    )
    assert response.status_code == 401


def test_internal_preview_accepts_token(client: testclient.TestClient) -> None:
    response = client.post(
        "/internal/v1/previews/crossmatch",
        json={"table_name": "raw", "radius_arcsec": 30},
        headers={"Authorization": "Bearer secret-token"},
    )
    assert response.status_code == 200
    assert len(_PREVIEW_CALLS) == 1


def test_internal_validate_submit_v2(client: testclient.TestClient) -> None:
    response = client.post(
        "/internal/v1/validate/submit-crossmatch-v2",
        json={"table_name": "raw", "accept_mode": "both", "rules_mode": "and", "rules": {}},
        headers={"Authorization": "Bearer secret-token"},
    )
    assert response.status_code == 204
    assert len(_VALIDATE_CALLS) == 1


def test_internal_routes_excluded_from_openapi(client: testclient.TestClient) -> None:
    schema = client.get("/tasks/api/openapi.json").json()
    paths = schema["paths"]
    assert "/tasks/api/v1/previews/crossmatch" in paths
    assert "/internal/v1/previews/crossmatch" not in paths
    assert "/internal/v1/validate/submit-crossmatch-v2" not in paths
