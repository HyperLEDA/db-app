import math
from dataclasses import dataclass

_GROUP_TYPES = {"ClG", "M2", "M3", "M+"}
_GALAXY_TYPES = {"G", "ext"}


@dataclass(frozen=True)
class CandidateStatistics:
    p: float | None
    chi_squared_total: float | None
    chi_squared: dict[str, float]


def candidate_statistics(
    *,
    record_ra: float | None,
    record_e_ra: float | None,
    record_dec: float | None,
    record_e_dec: float | None,
    candidate_ra: float | None,
    candidate_e_ra: float | None,
    candidate_dec: float | None,
    candidate_e_dec: float | None,
    record_z: float | None,
    record_z_error: float | None,
    candidate_z: float | None,
    candidate_z_error: float | None,
    record_type: str | None,
    candidate_type: str | None,
) -> CandidateStatistics:
    chi_squared: dict[str, float] = {}
    if (
        record_ra is not None
        and record_e_ra is not None
        and record_dec is not None
        and record_e_dec is not None
        and candidate_ra is not None
        and candidate_e_ra is not None
        and candidate_dec is not None
        and candidate_e_dec is not None
    ):
        coordinates = coordinates_chi_squared(
            record_ra,
            record_e_ra,
            record_dec,
            record_e_dec,
            candidate_ra,
            candidate_e_ra,
            candidate_dec,
            candidate_e_dec,
        )
        if coordinates is not None:
            chi_squared["coordinates"] = coordinates

    if (
        record_z is not None
        and record_z_error is not None
        and candidate_z is not None
        and candidate_z_error is not None
    ):
        redshift = chi_squared_term(record_z - candidate_z, record_z_error, candidate_z_error)
        if redshift is not None:
            chi_squared["redshift"] = redshift

    penalty = nature_penalty(record_type, candidate_type)
    if penalty:
        chi_squared["nature"] = penalty

    total = sum(chi_squared.values()) if chi_squared else None
    has_coordinates = "coordinates" in chi_squared
    has_redshift = "redshift" in chi_squared
    if total is None or not (has_coordinates or has_redshift):
        return CandidateStatistics(p=None, chi_squared_total=total, chi_squared=chi_squared)

    # Nature shifts the score without adding a degree of freedom.
    half_chi_squared = total / 2
    if not has_coordinates:
        p = math.erfc(math.sqrt(half_chi_squared))
    elif not has_redshift:
        p = math.exp(-half_chi_squared)
    else:
        p = math.erfc(math.sqrt(half_chi_squared)) + 2 * math.exp(-half_chi_squared) * math.sqrt(
            half_chi_squared / math.pi
        )
    return CandidateStatistics(p=p, chi_squared_total=total, chi_squared=chi_squared)


def nature_penalty(record_type: str | None, candidate_type: str | None) -> float:
    if (record_type in _GROUP_TYPES) != (candidate_type in _GROUP_TYPES):
        return 25.0
    if (record_type == "*" and candidate_type in _GALAXY_TYPES) or (
        candidate_type == "*" and record_type in _GALAXY_TYPES
    ):
        return 4.0
    return 0.0


def coordinates_chi_squared(
    record_ra: float,
    record_e_ra: float,
    record_dec: float,
    record_e_dec: float,
    candidate_ra: float,
    candidate_e_ra: float,
    candidate_dec: float,
    candidate_e_dec: float,
) -> float | None:
    delta_ra = candidate_ra - record_ra
    if not math.isfinite(delta_ra) or not (-90 <= record_dec <= 90 and -90 <= candidate_dec <= 90):
        return None

    # RA uncertainties are projected onto the sky, so compare them with the east-west offset.
    mean_dec = math.radians((record_dec + candidate_dec) / 2)
    east = math.remainder(delta_ra, 360) * math.cos(mean_dec)
    north = candidate_dec - record_dec
    ra_chi_squared = chi_squared_term(east, record_e_ra, candidate_e_ra)
    dec_chi_squared = chi_squared_term(north, record_e_dec, candidate_e_dec)
    if ra_chi_squared is None or dec_chi_squared is None:
        return None
    return ra_chi_squared + dec_chi_squared


def chi_squared_term(residual: float, record_error: float, candidate_error: float) -> float | None:
    if not (0 < record_error < math.inf and 0 < candidate_error < math.inf):
        return None
    normalized = residual / math.hypot(record_error, candidate_error)
    value = normalized * normalized
    return value if math.isfinite(value) else None
