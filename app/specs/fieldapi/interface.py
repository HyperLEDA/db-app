from typing import Literal

import pydantic


class SkyCoordinate(pydantic.BaseModel):
    ra_deg: float = pydantic.Field(ge=0, lt=360)
    dec_deg: float = pydantic.Field(ge=-90, le=90)


class DatasetInfo(pydantic.BaseModel):
    id: str
    name: str
    version: str
    dimensions: Literal[2, 3]
    quantity: str
    unit: str
    description: str
    bibcode: str


class ListDatasetsResponse(pydantic.BaseModel):
    datasets: list[DatasetInfo]


class SampleRequest(pydantic.BaseModel):
    dataset: str
    coordinates: list[SkyCoordinate] = pydantic.Field(min_length=1, max_length=10_000)


class SampleResponse(pydantic.BaseModel):
    values: list[float]


class DistanceTarget(pydantic.BaseModel):
    ra_deg: float = pydantic.Field(ge=0, lt=360)
    dec_deg: float = pydantic.Field(ge=-90, le=90)
    z: float = pydantic.Field(gt=-0.1, lt=10.0)
    e_z: float = pydantic.Field(default=0.0, ge=0.0, lt=10.0)


class DistanceRequest(pydantic.BaseModel):
    dataset: str
    targets: list[DistanceTarget] = pydantic.Field(min_length=1, max_length=10_000)


class DistanceSolution(pydantic.BaseModel):
    distance_mpc: float
    e_distance_mpc: float


class DistanceResponse(pydantic.BaseModel):
    solutions: list[list[DistanceSolution]]
