from collections.abc import Callable
from typing import Annotated, Any

import pydantic
from astropy import units as u
from pydantic import AfterValidator, BeforeValidator, WithJsonSchema

from app.lib import astronomy

__all__ = [
    "AbsoluteVelocity",
    "AbsoluteVelocityUnits",
    "AdditionalDesignation",
    "CalculateDistanceRequest",
    "CalculateDistanceResponse",
    "CalculatedDistanceSolution",
    "CalculateReddeningRequest",
    "CalculateReddeningResponse",
    "Catalogs",
    "CoordinateUnits",
    "Coordinates",
    "Designation",
    "DistanceAtTarget",
    "DistanceMeasurement",
    "DistanceQueryTarget",
    "DistanceUnits",
    "EquatorialCoordinates",
    "EquatorialCoordinatesUnits",
    "GalacticCoordinates",
    "GalacticCoordinatesUnits",
    "Geometry",
    "J2000Coordinate",
    "ListReddeningReferencesResponse",
    "Morphology",
    "Nature",
    "NoteEntry",
    "PGCObject",
    "PhotometryTotalMeasurement",
    "QuerySimpleRequest",
    "QuerySimpleResponse",
    "ReddeningAtPosition",
    "ReddeningFilterValue",
    "ReddeningPhotometricSystem",
    "Redshift",
    "Schema",
    "Source",
    "SupergalacticCoordinates",
    "SupergalacticCoordinatesUnits",
    "Units",
]


def _degree_to_float(value: u.Quantity) -> float:
    return float(value.to_value(u.Unit("deg")))


def _as_deg(value: Any) -> u.Quantity:
    if isinstance(value, u.Quantity):
        return value.to(u.Unit("deg"))
    return float(value) * u.Unit("deg")


def _in_range(low: float, high: float | None = None) -> Callable[[u.Quantity], u.Quantity]:
    def validate(value: u.Quantity) -> u.Quantity:
        degrees = _degree_to_float(value)
        if high is None:
            if degrees <= low:
                raise ValueError(f"Input should be greater than {low}")
        elif not low <= degrees <= high:
            raise ValueError(f"Input should be in [{low}, {high}]")
        return value

    return validate


class EquatorialCoordinates(pydantic.BaseModel):
    ra: float
    dec: float
    e_ra: float
    e_dec: float


class GalacticCoordinates(pydantic.BaseModel):
    lon: float
    lat: float
    e_lon: float
    e_lat: float


class SupergalacticCoordinates(pydantic.BaseModel):
    lon: float
    lat: float
    e_lon: float
    e_lat: float


class Coordinates(pydantic.BaseModel):
    equatorial: EquatorialCoordinates
    galactic: GalacticCoordinates
    supergalactic: SupergalacticCoordinates


class AbsoluteVelocity(pydantic.BaseModel):
    v: float
    e_v: float


class Redshift(pydantic.BaseModel):
    z: float
    e_z: float


class Designation(pydantic.BaseModel):
    name: str


class Source(pydantic.BaseModel):
    bibcode: str
    title: str
    authors: list[str]
    year: int


class AdditionalDesignation(pydantic.BaseModel):
    name: str
    source: Source


class NoteEntry(pydantic.BaseModel):
    note: str
    source: Source


class PhotometryTotalMeasurement(pydantic.BaseModel):
    band: str
    magsys: str | None
    wavelength: float
    mag: float
    e_mag: float | None


class Nature(pydantic.BaseModel):
    type_name: str


class Morphology(pydantic.BaseModel):
    t: float
    em: float | None = None
    ep: float | None = None


class Geometry(pydantic.BaseModel):
    a25: float | None = None
    b25: float | None = None
    pa25: float | None = None
    a_re: float | None = None
    b_re: float | None = None
    pa_re: float | None = None


class DistanceMeasurement(pydantic.BaseModel):
    method: str
    indicator: str
    d: float
    e_d: float


class Catalogs(pydantic.BaseModel):
    designation: Designation | None = None
    additional_designations: list[AdditionalDesignation] | None = None
    coordinates: Coordinates | None = None
    corrected_cz: dict[str, AbsoluteVelocity] | None = None
    redshift: Redshift | None = None
    nature: Nature | None = None
    morphology: Morphology | None = None
    geometry: Geometry | None = None
    notes: list[NoteEntry] | None = None
    photometry: list[PhotometryTotalMeasurement] | None = None
    corrected_photometry: list[PhotometryTotalMeasurement] | None = None
    distance: list[DistanceMeasurement] | None = None


class PGCObject(pydantic.BaseModel):
    pgc: int
    catalogs: Catalogs


class EquatorialCoordinatesUnits(pydantic.BaseModel):
    ra: str
    dec: str
    e_ra: str
    e_dec: str


class GalacticCoordinatesUnits(pydantic.BaseModel):
    lon: str
    lat: str
    e_lon: str
    e_lat: str


class SupergalacticCoordinatesUnits(pydantic.BaseModel):
    lon: str
    lat: str
    e_lon: str
    e_lat: str


class CoordinateUnits(pydantic.BaseModel):
    equatorial: EquatorialCoordinatesUnits
    galactic: GalacticCoordinatesUnits
    supergalactic: SupergalacticCoordinatesUnits


class AbsoluteVelocityUnits(pydantic.BaseModel):
    v: str
    e_v: str


class DistanceUnits(pydantic.BaseModel):
    d: str
    e_d: str


class Units(pydantic.BaseModel):
    coordinates: CoordinateUnits
    corrected_cz: dict[str, AbsoluteVelocityUnits]
    distance: DistanceUnits


class Schema(pydantic.BaseModel):
    units: Units


class QuerySimpleRequest(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(arbitrary_types_allowed=True)

    pgcs: list[int] | None = pydantic.Field(
        default=None,
        description="List of PGC numbers",
    )
    ra: (
        Annotated[
            u.Quantity,
            BeforeValidator(_as_deg),
            AfterValidator(_in_range(0, 360)),
            WithJsonSchema({"type": "number"}),
        ]
        | None
    ) = pydantic.Field(
        default=None,
        description="Right ascension of the center of the search area in degrees [0, 360]",
    )
    dec: (
        Annotated[
            u.Quantity,
            BeforeValidator(_as_deg),
            AfterValidator(_in_range(-90, 90)),
            WithJsonSchema({"type": "number"}),
        ]
        | None
    ) = pydantic.Field(
        default=None,
        description="Declination of the center of the search area in degrees [-90, 90]",
    )
    glon: (
        Annotated[
            u.Quantity,
            BeforeValidator(_as_deg),
            AfterValidator(_in_range(0, 360)),
            WithJsonSchema({"type": "number"}),
        ]
        | None
    ) = pydantic.Field(
        default=None,
        description="Galactic longitude of the center of the search area in degrees [0, 360]",
    )
    glat: (
        Annotated[
            u.Quantity,
            BeforeValidator(_as_deg),
            AfterValidator(_in_range(-90, 90)),
            WithJsonSchema({"type": "number"}),
        ]
        | None
    ) = pydantic.Field(
        default=None,
        description="Galactic latitude of the center of the search area in degrees [-90, 90]",
    )
    sgl: (
        Annotated[
            u.Quantity,
            BeforeValidator(_as_deg),
            AfterValidator(_in_range(0, 360)),
            WithJsonSchema({"type": "number"}),
        ]
        | None
    ) = pydantic.Field(
        default=None,
        description="Supergalactic longitude of the center of the search area in degrees [0, 360]",
    )
    sgb: (
        Annotated[
            u.Quantity,
            BeforeValidator(_as_deg),
            AfterValidator(_in_range(-90, 90)),
            WithJsonSchema({"type": "number"}),
        ]
        | None
    ) = pydantic.Field(
        default=None,
        description="Supergalactic latitude of the center of the search area in degrees [-90, 90]",
    )
    radius: (
        Annotated[
            u.Quantity,
            BeforeValidator(_as_deg),
            AfterValidator(_in_range(0)),
            WithJsonSchema({"type": "number"}),
        ]
        | None
    ) = pydantic.Field(
        default=None,
        description="Radius of the search area in degrees (must be > 0)",
    )
    eq_epoch: str = pydantic.Field(
        default="J2000",
        description="Equinox of equatorial query coordinates (e.g. J2000, B1950)",
    )
    name: str | None = pydantic.Field(
        default=None,
        description="Exact object designation; use % as a wildcard",
    )
    page_size: int = pydantic.Field(
        default=25,
        description="Number of objects per page",
    )
    page: int = pydantic.Field(
        default=0,
        description="0-based page number",
    )
    catalogs: list[str] | None = pydantic.Field(
        default=None,
        description=(
            "Catalogs to include in the response "
            "(e.g. designation, icrs, redshift, nature, morphology, geometry, distance). "
            "If omitted, default set of catalogs is returned."
        ),
    )

    @pydantic.field_validator("eq_epoch")
    @classmethod
    def _validate_eq_epoch(cls, value: str) -> str:
        astronomy.parse_coordinate_epoch(value)
        return value

    @pydantic.model_validator(mode="after")
    def _exclusive_filter(self) -> "QuerySimpleRequest":
        if (self.ra is None) != (self.dec is None):
            raise ValueError("ra and dec must be specified together")
        if (self.glon is None) != (self.glat is None):
            raise ValueError("glon and glat must be specified together")
        if (self.sgl is None) != (self.sgb is None):
            raise ValueError("sgl and sgb must be specified together")

        equatorial = self.ra is not None
        galactic = self.glon is not None
        supergalactic = self.sgl is not None
        if self.radius is not None and not (equatorial or galactic or supergalactic):
            raise ValueError(
                "When radius is specified, a coordinate set must be specified: "
                "equatorial (ra/dec), galactic (glon/glat), or supergalactic (sgl/sgb)"
            )

        filters = [
            self.pgcs is not None,
            self.name is not None,
            equatorial,
            galactic,
            supergalactic,
        ]
        if sum(filters) > 1:
            raise ValueError(
                "Only one filter may be specified at a time: "
                "pgcs, name, or a single coordinate cone "
                "(equatorial ra/dec, galactic glon/glat, or supergalactic sgl/sgb)"
            )
        return self


class QuerySimpleResponse(pydantic.BaseModel):
    objects: list[PGCObject]
    schema_: Schema = pydantic.Field(alias="schema")


class J2000Coordinate(pydantic.BaseModel):
    ra: float = pydantic.Field(ge=0, lt=360)
    dec: float = pydantic.Field(ge=-90, le=90)


class ReddeningFilterValue(pydantic.BaseModel):
    filter: str
    wavelength: float
    a: float


class ReddeningAtPosition(pydantic.BaseModel):
    ebv: float
    filters: list[ReddeningFilterValue]


class CalculateReddeningRequest(pydantic.BaseModel):
    photsys: str
    coordinates: list[J2000Coordinate] = pydantic.Field(min_length=1, max_length=10_000)


class CalculateReddeningResponse(pydantic.BaseModel):
    photsys: str
    results: list[ReddeningAtPosition]


class ReddeningPhotometricSystem(pydantic.BaseModel):
    id: str
    description: str


class ListReddeningReferencesResponse(pydantic.BaseModel):
    systems: list[ReddeningPhotometricSystem]


class DistanceQueryTarget(pydantic.BaseModel):
    coordinate: J2000Coordinate
    z: float = pydantic.Field(gt=-0.1, lt=10.0)
    e_z: float = pydantic.Field(default=0.0, ge=0.0, lt=10.0)


class CalculateDistanceRequest(pydantic.BaseModel):
    targets: list[DistanceQueryTarget] = pydantic.Field(min_length=1, max_length=10_000)


class CalculatedDistanceSolution(pydantic.BaseModel):
    distance_mpc: float
    e_distance_mpc: float


class DistanceAtTarget(pydantic.BaseModel):
    solutions: list[CalculatedDistanceSolution]


class CalculateDistanceResponse(pydantic.BaseModel):
    results: list[DistanceAtTarget]
