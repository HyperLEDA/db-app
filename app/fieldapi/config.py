import pathlib
from typing import Literal

import pydantic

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
    sigma_v_nl_kms: float = pydantic.Field(default=190.0, ge=0.0)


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


class DatasetsConfig(pydantic.BaseModel):
    data_dir: pathlib.Path
    enabled: list[DatasetConfig]

    @pydantic.model_validator(mode="after")
    def validate_unique_dataset_ids(self) -> "DatasetsConfig":
        ids = [dataset.id for dataset in self.enabled]
        duplicates = {dataset_id for dataset_id in ids if ids.count(dataset_id) > 1}
        if duplicates:
            raise ValueError(f"Duplicate dataset ids: {', '.join(sorted(duplicates))}")
        return self
