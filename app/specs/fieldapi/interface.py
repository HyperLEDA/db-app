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


class DistanceRequest(pydantic.BaseModel):
    dataset: str
    targets: list[DistanceTarget] = pydantic.Field(min_length=1, max_length=10_000)


class DistanceResponse(pydantic.BaseModel):
    distances_mpc: list[list[float]]
