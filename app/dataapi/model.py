from dataclasses import dataclass


@dataclass
class ObjectsCatalog:
    name: str
    objtype: str | None
    ra: float | None
    e_ra: float | None
    dec: float | None
    e_dec: float | None
    galactic_l: float | None
    galactic_b: float | None
    sgl: float | None
    sgb: float | None
    ebv: float | None


@dataclass
class RedshiftCatalog:
    cz: float
    e_cz: float


@dataclass
class Velocity:
    v: float
    e_v: float


@dataclass
class MorphologyCatalog:
    t: float
    em: float | None
    ep: float | None


@dataclass
class GeometryCatalog:
    a25: float | None
    b25: float | None
    pa25: float | None
    a_re: float | None
    b_re: float | None
    pa_re: float | None


@dataclass
class Source:
    bibcode: str
    title: str
    authors: list[str]
    year: int


@dataclass
class AdditionalDesignation:
    name: str
    source: Source


@dataclass
class AdditionalDesignationsCatalog:
    names: list[AdditionalDesignation]


@dataclass
class NoteEntry:
    note: str
    source: Source


@dataclass
class NotesCatalog:
    notes: list[NoteEntry]


@dataclass
class PhotometryTotalMeasurement:
    band: str
    magsys: str | None
    wavelength: float
    mag: float
    e_mag: float | None
    photsys: str
    filter: str


@dataclass
class PhotometryTotalCatalog:
    measurements: list[PhotometryTotalMeasurement]


@dataclass
class DistanceMeasurement:
    method: str
    indicator: str
    d: float
    e_d: float


@dataclass
class DistanceCatalog:
    measurements: list[DistanceMeasurement]


@dataclass
class Catalogs:
    additional_designations: AdditionalDesignationsCatalog | None = None
    objects: ObjectsCatalog | None = None
    redshift: RedshiftCatalog | None = None
    morphology: MorphologyCatalog | None = None
    geometry: GeometryCatalog | None = None
    notes: NotesCatalog | None = None
    photometry: PhotometryTotalCatalog | None = None
    corrected_photometry: PhotometryTotalCatalog | None = None
    corrected_cz: dict[str, Velocity] | None = None
    distance: DistanceCatalog | None = None


@dataclass
class Layer2Object:
    pgc: int
    catalogs: Catalogs


__all__ = [
    "AdditionalDesignation",
    "AdditionalDesignationsCatalog",
    "Catalogs",
    "DistanceCatalog",
    "DistanceMeasurement",
    "GeometryCatalog",
    "Layer2Object",
    "MorphologyCatalog",
    "NoteEntry",
    "NotesCatalog",
    "ObjectsCatalog",
    "PhotometryTotalCatalog",
    "PhotometryTotalMeasurement",
    "RedshiftCatalog",
    "Source",
    "Velocity",
]
