from dataclasses import dataclass


@dataclass
class DesignationRecord:
    design: str


@dataclass
class ICRSRecord:
    ra: float
    e_ra: float
    dec: float
    e_dec: float


@dataclass
class RedshiftRecord:
    cz: float
    e_cz: float


@dataclass
class NatureRecord:
    type_name: str


@dataclass
class Layer2Object:
    pgc: int
    name: str | None
    type_name: str | None
    ra: float | None
    e_ra: float | None
    dec: float | None
    e_dec: float | None
    cz: float | None
    e_cz: float | None
