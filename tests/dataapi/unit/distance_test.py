from unittest import mock

import pytest

from app.dataapi import domain
from app.dataapi.domain import distance
from app.specs import dataapi as spec
from app.specs import fieldapi as fieldapi_spec


class _FakeFieldAPIClient(fieldapi_spec.FieldAPIClient):
    def __init__(self) -> None:
        self.targets: list[fieldapi_spec.DistanceTarget] = []

    def sample_sfd_ebv(self, coordinates: list[fieldapi_spec.SkyCoordinate]) -> list[float]:
        return [0.0 for _ in coordinates]

    def calculate_cf4pp_distance(self, targets: list[fieldapi_spec.DistanceTarget]) -> list[list[float]]:
        self.targets = targets
        return [[10.0 + index] for index in range(len(targets))]


def test_calculate_reuses_duplicate_targets() -> None:
    client = _FakeFieldAPIClient()
    service = distance.Distance(client)
    first = spec.DistanceQueryTarget(coordinate=spec.J2000Coordinate(ra=171.14, dec=12.67), z=0.003)
    second = spec.DistanceQueryTarget(coordinate=spec.J2000Coordinate(ra=10.0, dec=-20.0), z=0.01)

    results = service.calculate([first, second, first])

    assert len(client.targets) == 2
    assert results[0].distances_mpc == [10.0]
    assert results[1].distances_mpc == [11.0]
    assert results[2].distances_mpc == [10.0]


def test_calculate_distance_returns_results_in_input_order() -> None:
    actions = domain.Actions(repo=mock.Mock(), fieldapi_client=_FakeFieldAPIClient())
    response = actions.calculate_distance(
        spec.CalculateDistanceRequest(
            targets=[
                spec.DistanceQueryTarget(coordinate=spec.J2000Coordinate(ra=171.14, dec=12.67), z=0.003),
                spec.DistanceQueryTarget(coordinate=spec.J2000Coordinate(ra=10.0, dec=-20.0), z=0.01),
            ]
        )
    )
    assert response.results[0].distances_mpc == [10.0]
    assert response.results[1].distances_mpc == [11.0]


def test_calculate_distance_rejects_empty_targets() -> None:
    with pytest.raises(ValueError):
        spec.CalculateDistanceRequest(targets=[])
