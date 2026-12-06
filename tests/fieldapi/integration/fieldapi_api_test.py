import pathlib

import pytest
import structlog
from starlette import testclient

from app.fieldapi import domain
from app.fieldapi.presentation import server
from app.fieldapi.providers import interface, registry
from app.lib.web import server as web_server
from app.specs import fieldapi


class _MockProvider(interface.SampleProvider):
    def prepare(self, data_dir: pathlib.Path) -> None:
        _ = data_dir

    def sample(self, coordinates: list[fieldapi.SkyCoordinate]) -> list[float]:
        _ = coordinates
        return [0.03, 0.12]


class _MockDistanceProvider(interface.DistanceProvider):
    def prepare(self, data_dir: pathlib.Path) -> None:
        _ = data_dir

    def calculate_distance(self, targets: list[fieldapi.DistanceTarget]) -> list[list[fieldapi.DistanceSolution]]:
        return [
            [fieldapi.DistanceSolution(distance_mpc=12.5, e_distance_mpc=1.2)] if target.z < 0.05 else []
            for target in targets
        ]


@pytest.fixture
def client() -> testclient.TestClient:
    log = structlog.get_logger()
    dataset_registry = registry.DatasetRegistry(
        providers={"sfd": _MockProvider(), "cf4pp": _MockDistanceProvider()},
        metadata={
            "sfd": fieldapi.DatasetInfo(
                id="sfd",
                name="SFD",
                version="1998",
                dimensions=2,
                quantity="ebv",
                unit="mag",
                description="Galactic dust reddening map",
                bibcode="1998ApJ...500..525S",
            ),
            "cf4pp": fieldapi.DatasetInfo(
                id="cf4pp",
                name="CF4++",
                version="2026",
                dimensions=3,
                quantity="peculiar_velocity",
                unit="km/s",
                description="CF4++ peculiar velocity field",
                bibcode="2025A&A...701A.187C",
            ),
        },
    )
    actions = domain.Actions(dataset_registry)
    server_config = web_server.ServerConfig(host="127.0.0.1", port=8082)
    return testclient.TestClient(server.Server(actions, server_config, log, auth_enabled=False).app)


def test_list_datasets(client: testclient.TestClient) -> None:
    response = client.get("/api/v1/datasets")
    assert response.status_code == 200
    datasets = response.json()["data"]["datasets"]
    assert [dataset["id"] for dataset in datasets] == ["cf4pp", "sfd"]
    assert datasets[0]["dimensions"] == 3
    assert datasets[1]["quantity"] == "ebv"


def test_sample_returns_values_in_order(client: testclient.TestClient) -> None:
    response = client.post(
        "/api/v1/sample",
        json={
            "dataset": "sfd",
            "coordinates": [
                {"ra_deg": 187.6, "dec_deg": 15.26},
                {"ra_deg": 210.25, "dec_deg": -3.10},
            ],
        },
    )
    assert response.status_code == 200
    assert response.json()["data"]["values"] == [0.03, 0.12]


def test_sample_unknown_dataset(client: testclient.TestClient) -> None:
    response = client.post(
        "/api/v1/sample",
        json={
            "dataset": "missing",
            "coordinates": [{"ra_deg": 187.6, "dec_deg": 15.26}],
        },
    )
    assert response.status_code == 404


def test_distance_returns_solutions_in_order(client: testclient.TestClient) -> None:
    response = client.post(
        "/api/v1/distance",
        json={
            "dataset": "cf4pp",
            "targets": [
                {"ra_deg": 171.14496, "dec_deg": 12.67395, "z": 0.00382},
                {"ra_deg": 169.4271, "dec_deg": 39.5785, "z": 0.06225},
            ],
        },
    )
    assert response.status_code == 200
    assert response.json()["data"]["solutions"] == [
        [{"distance_mpc": 12.5, "e_distance_mpc": 1.2}],
        [],
    ]


def test_distance_on_sample_dataset(client: testclient.TestClient) -> None:
    response = client.post(
        "/api/v1/distance",
        json={"dataset": "sfd", "targets": [{"ra_deg": 171.14496, "dec_deg": 12.67395, "z": 0.00382}]},
    )
    assert response.status_code == 404


def test_sample_validation_error(client: testclient.TestClient) -> None:
    response = client.post(
        "/api/v1/sample",
        json={"dataset": "sfd", "coordinates": []},
    )
    assert response.status_code == 400
