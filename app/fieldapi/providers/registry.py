import pathlib
from collections.abc import Callable

from app.fieldapi import config as fieldapi_config
from app.fieldapi.providers import cf4pp as cf4pp_provider
from app.fieldapi.providers import interface as provider_interface
from app.fieldapi.providers import sfd as sfd_provider
from app.lib.web import errors
from app.specs import fieldapi as spec

ProviderFactory = Callable[[fieldapi_config.DatasetConfig], provider_interface.DatasetProvider]

PROVIDER_FACTORIES: dict[str, ProviderFactory] = {
    "sfd": sfd_provider.SFDProvider,
    "cf4pp": cf4pp_provider.CF4PPProvider,
}


class DatasetRegistry:
    def __init__(
        self,
        providers: dict[str, provider_interface.DatasetProvider],
        metadata: dict[str, spec.DatasetInfo],
    ) -> None:
        self._providers = providers
        self._metadata = metadata

    @classmethod
    def from_config(
        cls,
        data_dir: pathlib.Path,
        datasets: list[fieldapi_config.DatasetConfig],
    ) -> "DatasetRegistry":
        providers: dict[str, provider_interface.DatasetProvider] = {}
        metadata: dict[str, spec.DatasetInfo] = {}

        for dataset in datasets:
            factory = PROVIDER_FACTORIES.get(dataset.provider)
            if factory is None:
                raise ValueError(f"Unknown provider: {dataset.provider}")

            provider = factory(dataset)
            provider.prepare(data_dir)
            providers[dataset.id] = provider
            metadata[dataset.id] = dataset.to_dataset_info()

        return cls(providers=providers, metadata=metadata)

    def list_datasets(self) -> list[spec.DatasetInfo]:
        return [self._metadata[dataset_id] for dataset_id in sorted(self._metadata)]

    def sample(self, dataset_id: str, coordinates: list[spec.SkyCoordinate]) -> list[float]:
        provider = self._provider(dataset_id)
        if not isinstance(provider, provider_interface.SampleProvider):
            raise errors.NotFoundError("dataset", dataset_id)
        return provider.sample(coordinates)

    def calculate_distance(
        self, dataset_id: str, targets: list[spec.DistanceTarget]
    ) -> list[list[spec.DistanceSolution]]:
        provider = self._provider(dataset_id)
        if not isinstance(provider, provider_interface.DistanceProvider):
            raise errors.NotFoundError("dataset", dataset_id)
        return provider.calculate_distance(targets)

    def _provider(self, dataset_id: str) -> provider_interface.DatasetProvider:
        provider = self._providers.get(dataset_id)
        if provider is None:
            raise errors.NotFoundError("dataset", dataset_id)
        return provider
