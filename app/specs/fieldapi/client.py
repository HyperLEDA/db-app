import abc

import requests

from app.lib.web import errors
from app.specs.fieldapi import interface as fieldapi_spec


class FieldAPIClient(abc.ABC):
    @abc.abstractmethod
    def sample_sfd_ebv(self, coordinates: list[fieldapi_spec.SkyCoordinate]) -> list[float]:
        pass

    @abc.abstractmethod
    def calculate_cf4pp_distance(
        self, targets: list[fieldapi_spec.DistanceTarget]
    ) -> list[list[fieldapi_spec.DistanceSolution]]:
        pass


class RequestsFieldAPIClient(FieldAPIClient):
    def __init__(self, base_url: str | None, timeout_seconds: float = 10.0) -> None:
        self._base_url = base_url.rstrip("/") if base_url else None
        self._timeout_seconds = timeout_seconds

    def sample_sfd_ebv(self, coordinates: list[fieldapi_spec.SkyCoordinate]) -> list[float]:
        payload = self._post(
            "/api/v1/sample",
            fieldapi_spec.SampleRequest(dataset="sfd", coordinates=coordinates).model_dump(),
        )
        return fieldapi_spec.SampleResponse.model_validate(payload).values

    def calculate_cf4pp_distance(
        self, targets: list[fieldapi_spec.DistanceTarget]
    ) -> list[list[fieldapi_spec.DistanceSolution]]:
        payload = self._post(
            "/api/v1/distance",
            fieldapi_spec.DistanceRequest(dataset="cf4pp", targets=targets).model_dump(),
        )
        return fieldapi_spec.DistanceResponse.model_validate(payload).solutions

    def _post(self, path: str, body: object) -> object:
        if self._base_url is None:
            raise errors.InternalError("field API base URL is not configured")
        try:
            response = requests.post(
                f"{self._base_url}{path}",
                json=body,
                timeout=self._timeout_seconds,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise errors.InternalError(exc) from exc
        return response.json()["data"]
