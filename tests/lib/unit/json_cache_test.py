import gzip
import http
import json
from unittest import mock

import pydantic
import pytest
import structlog
from fastapi import testclient
from starlette import requests as starlette_requests

from app.lib.audit.interface import ActionRecorder
from app.lib.web.server.config import ServerConfig
from app.lib.web.server.server import APIOkResponse, Route, WebServer


class EchoRequest(pydantic.BaseModel):
    action_description: str = ""
    value: str


class EchoResponse(pydantic.BaseModel):
    echo: str


class RecordingActionRecorder(ActionRecorder):
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str | None, dict[str, object] | None]] = []

    def record_action(
        self,
        username: str,
        method: str,
        action_description: str | None,
        request: dict[str, object] | None,
    ) -> None:
        self.calls.append((username, method, action_description, request))


@pytest.fixture
def recorder() -> RecordingActionRecorder:
    return RecordingActionRecorder()


@pytest.fixture
def client(recorder: RecordingActionRecorder) -> testclient.TestClient:
    def handler(r: EchoRequest) -> APIOkResponse[EchoResponse]:
        return APIOkResponse(data=EchoResponse(echo=r.value))

    routes = [
        Route(
            path="/echo",
            method=http.HTTPMethod.POST,
            handler=handler,
            summary="echo",
            requires_auth=True,
            audit_action=True,
            log_request_body=False,
        ),
    ]
    srv = WebServer(
        routes,
        ServerConfig(port=8000, host="127.0.0.1"),
        structlog.get_logger(),
        auth_enabled=True,
        action_recorder=recorder,
    )
    return testclient.TestClient(srv.app)


def _count_json_loads() -> mock.Mock:
    return mock.Mock(side_effect=starlette_requests.json.loads)


def test_audited_request_parses_json_once(client: testclient.TestClient, recorder: RecordingActionRecorder) -> None:
    counter = _count_json_loads()
    payload = {"action_description": "echo once", "value": "hello"}

    with mock.patch.object(starlette_requests.json, "loads", counter):
        response = client.post("/api/echo", json=payload, headers={"Remote-User": "alice"})
        parse_count = counter.call_count

    assert response.status_code == 200
    assert response.json()["data"]["echo"] == "hello"
    assert parse_count == 1
    assert recorder.calls == [
        ("alice", "handler", "echo once", {"action_description": "echo once", "value": "hello"}),
    ]


def test_gzip_audited_request_parses_json_once(client: testclient.TestClient) -> None:
    counter = _count_json_loads()
    payload = {"action_description": "gzip echo", "value": "hello"}

    with mock.patch.object(starlette_requests.json, "loads", counter):
        response = client.post(
            "/api/echo",
            content=gzip.compress(json.dumps(payload).encode()),
            headers={
                "Remote-User": "alice",
                "Content-Encoding": "gzip",
                "Content-Type": "application/json",
            },
        )
        parse_count = counter.call_count

    assert response.status_code == 200
    assert response.json()["data"]["echo"] == "hello"
    assert parse_count == 1


def test_invalid_json_still_fails_validation(client: testclient.TestClient, recorder: RecordingActionRecorder) -> None:
    response = client.post(
        "/api/echo",
        content=b"{not json",
        headers={"Remote-User": "alice", "Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert recorder.calls == [("alice", "handler", None, None)]
