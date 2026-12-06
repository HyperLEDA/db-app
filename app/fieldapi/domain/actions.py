from typing import final

from app.fieldapi import presentation
from app.fieldapi.providers import registry
from app.specs import fieldapi as spec


@final
class Actions(presentation.Actions):
    def __init__(self, dataset_registry: registry.DatasetRegistry) -> None:
        self.dataset_registry = dataset_registry

    def list_datasets(self) -> spec.ListDatasetsResponse:
        return spec.ListDatasetsResponse(datasets=self.dataset_registry.list_datasets())

    def sample(self, request: spec.SampleRequest) -> spec.SampleResponse:
        values = self.dataset_registry.sample(request.dataset, request.coordinates)
        return spec.SampleResponse(values=values)

    def calculate_distance(self, request: spec.DistanceRequest) -> spec.DistanceResponse:
        distances = self.dataset_registry.calculate_distance(request.dataset, request.targets)
        return spec.DistanceResponse(distances_mpc=distances)
