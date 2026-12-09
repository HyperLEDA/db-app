from unittest import mock

import pytest

from app.dataapi import domain, model
from app.dataapi.domain import distance
from app.dataapi.responders.structured_responder import StructuredResponder
from app.specs import dataapi as spec
from app.specs import fieldapi as fieldapi_spec


class _FakeFieldAPIClient(fieldapi_spec.FieldAPIClient):
    def __init__(self) -> None:
        self.targets: list[fieldapi_spec.DistanceTarget] = []

    def sample_sfd_ebv(self, coordinates: list[fieldapi_spec.SkyCoordinate]) -> list[float]:
        return [0.0 for _ in coordinates]

    def calculate_cf4pp_distance(
        self, targets: list[fieldapi_spec.DistanceTarget]
    ) -> list[list[fieldapi_spec.DistanceSolution]]:
        self.targets = targets
        return [
            [fieldapi_spec.DistanceSolution(distance_mpc=10.0 + index, e_distance_mpc=1.0)]
            for index in range(len(targets))
        ]


def test_calculate_reuses_duplicate_targets() -> None:
    client = _FakeFieldAPIClient()
    service = distance.Distance(client)
    first = spec.DistanceQueryTarget(coordinate=spec.J2000Coordinate(ra=171.14, dec=12.67), z=0.003)
    second = spec.DistanceQueryTarget(coordinate=spec.J2000Coordinate(ra=10.0, dec=-20.0), z=0.01)

    results = service.calculate([first, second, first])

    assert len(client.targets) == 2
    assert results[0].solutions[0].distance_mpc == 10.0
    assert results[0].solutions[0].e_distance_mpc == 1.0
    assert results[1].solutions[0].distance_mpc == 11.0
    assert results[2].solutions[0].distance_mpc == 10.0
    assert client.targets[0].e_z == 0.0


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
    assert response.results[0].solutions[0].distance_mpc == 10.0
    assert response.results[1].solutions[0].distance_mpc == 11.0


def test_calculate_distance_rejects_empty_targets() -> None:
    with pytest.raises(ValueError):
        spec.CalculateDistanceRequest(targets=[])


def test_query_response_includes_distance_measurements() -> None:
    response = StructuredResponder.build_response(
        [
            model.Layer2Object(
                pgc=1,
                catalogs=model.Catalogs(
                    distance=model.DistanceCatalog(
                        measurements=[
                            model.DistanceMeasurement(method="TRGB", indicator="standard candle", d=10.0, e_d=0.4),
                            model.DistanceMeasurement(method="CF4++", indicator="redshift", d=12.0, e_d=1.5),
                        ]
                    )
                ),
            )
        ]
    )
    measurements = response.objects[0].catalogs.distance
    assert measurements is not None
    assert [(item.method, item.indicator) for item in measurements] == [
        ("TRGB", "standard candle"),
        ("CF4++", "redshift"),
    ]
    assert response.schema_.units.distance.e_d == "Mpc"
