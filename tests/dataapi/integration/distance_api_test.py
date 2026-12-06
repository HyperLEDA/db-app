from unittest import mock

import structlog
from starlette import testclient

from app.dataapi import domain
from app.dataapi.presentation.server import Server
from app.lib.web import server as web_server
from app.specs import fieldapi as fieldapi_spec


class _MockFieldAPIClient(fieldapi_spec.FieldAPIClient):
    def sample_sfd_ebv(self, coordinates: list[fieldapi_spec.SkyCoordinate]) -> list[float]:
        return [0.0 for _ in coordinates]

    def calculate_cf4pp_distance(
        self, targets: list[fieldapi_spec.DistanceTarget]
    ) -> list[list[fieldapi_spec.DistanceSolution]]:
        return [
            [fieldapi_spec.DistanceSolution(distance_mpc=15.84, e_distance_mpc=1.1)] if target.z < 0.05 else []
            for target in targets
        ]


def _client() -> testclient.TestClient:
    actions = domain.Actions(repo=mock.Mock(), fieldapi_client=_MockFieldAPIClient())
    return testclient.TestClient(
        Server(actions, web_server.ServerConfig(host="127.0.0.1", port=8081), structlog.get_logger()).app
    )


def test_calculate_distance() -> None:
    response = _client().post(
        "/api/v1/calculator/distance",
        json={
            "targets": [
                {"coordinate": {"ra": 171.14496, "dec": 12.67395}, "z": 0.00382},
                {"coordinate": {"ra": 169.4271, "dec": 39.5785}, "z": 0.06225},
            ]
        },
    )
    assert response.status_code == 200
    assert response.json()["data"]["results"] == [
        {"solutions": [{"distance_mpc": 15.84, "e_distance_mpc": 1.1}]},
        {"solutions": []},
    ]


def test_calculate_distance_validation_error() -> None:
    response = _client().post("/api/v1/calculator/distance", json={"targets": []})
    assert response.status_code == 400
