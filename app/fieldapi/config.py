import pathlib
from typing import Literal

import pydantic
import pydantic_settings as settings

from app.lib import config
from app.specs import fieldapi as spec


class DatasetStorageConfig(pydantic.BaseModel):
    dir: str
    files: list[str] = pydantic.Field(min_length=1)
    base_url: str | None = None


class DistanceSolverConfig(pydantic.BaseModel):
    box_mph: float = 959.0
    d_max_mph: float = 160.0
    h: float = 0.75
    n_steps: int = pydantic.Field(default=800, ge=2)


class DatasetConfig(pydantic.BaseModel):
    id: str
    provider: str
    name: str
    version: str
    dimensions: Literal[2, 3] = 2
    quantity: str
    unit: str
    description: str
    bibcode: str
    storage: DatasetStorageConfig
    solver: DistanceSolverConfig | None = None

    def to_dataset_info(self) -> spec.DatasetInfo:
        return spec.DatasetInfo(
            id=self.id,
            name=self.name,
            version=self.version,
            dimensions=self.dimensions,
            quantity=self.quantity,
            unit=self.unit,
            description=self.description,
            bibcode=self.bibcode,
        )


DEFAULT_DATASETS: list[DatasetConfig] = [
    DatasetConfig(
        id="sfd",
        provider="sfd",
        name="SFD",
        version="1998",
        dimensions=2,
        quantity="ebv",
        unit="mag",
        description="Galactic dust reddening map",
        bibcode="1998ApJ...500..525S",
        storage=DatasetStorageConfig(
            dir="sfd",
            files=[
                "SFD_dust_4096_ngp.fits",
                "SFD_dust_4096_sgp.fits",
            ],
        ),
    ),
    DatasetConfig(
        id="cf4pp",
        provider="cf4pp",
        name="CF4++",
        version="2026",
        dimensions=3,
        quantity="peculiar_velocity",
        unit="km/s",
        description="CF4++ HMC peculiar velocity field reconstruction (r < 160 Mpc/h)",
        bibcode="2025A&A...701A.187C",
        storage=DatasetStorageConfig(
            dir="cf4pp",
            base_url="https://projets.ip2i.in2p3.fr/cosmicflows",
            files=["new_CF4pp_mean_std_grids.npz"],
        ),
        solver=DistanceSolverConfig(),
    ),
]


class DatasetsConfig(config.ConfigSettings):
    model_config = settings.SettingsConfigDict(env_prefix="FIELDAPI_")

    data_dir: pathlib.Path = pathlib.Path("downloads/fieldapi")
    enabled: list[DatasetConfig] = pydantic.Field(default_factory=lambda: list(DEFAULT_DATASETS))

    @pydantic.model_validator(mode="after")
    def validate_unique_dataset_ids(self) -> DatasetsConfig:
        ids = [dataset.id for dataset in self.enabled]
        duplicates = {dataset_id for dataset_id in ids if ids.count(dataset_id) > 1}
        if duplicates:
            raise ValueError(f"Duplicate dataset ids: {', '.join(sorted(duplicates))}")
        return self
