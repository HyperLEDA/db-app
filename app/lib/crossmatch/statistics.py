from dataclasses import dataclass

from app.lib import statistics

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
        coordinates = statistics.coordinates_chi_squared(
            record_ra,
            record_dec,
            record_e_ra,
            record_e_dec,
            candidate_ra,
            candidate_dec,
            candidate_e_ra,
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
        redshift = statistics.chi_squared_term(record_z - candidate_z, record_z_error, candidate_z_error)
        if redshift is not None:
            chi_squared["redshift"] = redshift

    penalty = nature_penalty(record_type, candidate_type)
    if penalty:
        chi_squared["nature"] = penalty

    total = sum(chi_squared.values()) if chi_squared else None
    # Nature shifts the score without adding a degree of freedom.
    dof = 2 * ("coordinates" in chi_squared) + ("redshift" in chi_squared)
    p = statistics.chi_squared_sf(total, dof) if total is not None else None
    return CandidateStatistics(p=p, chi_squared_total=total, chi_squared=chi_squared)


def nature_penalty(record_type: str | None, candidate_type: str | None) -> float:
    if (record_type in _GROUP_TYPES) != (candidate_type in _GROUP_TYPES):
        return 25.0
    if (record_type == "*" and candidate_type in _GALAXY_TYPES) or (
        candidate_type == "*" and record_type in _GALAXY_TYPES
    ):
        return 4.0
    return 0.0
