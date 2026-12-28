from typing import override

import numpy as np
import pydantic
from numpy.typing import NDArray

from app.lib.crossmatch import parameters, statistics
from app.lib.crossmatch.rules import custom
from app.lib.crossmatch.rules.base import PairBatch, RuleDep, SubmitRule


class WithinRadius(SubmitRule):
    radius_arcsec: float

    @override
    def deps(self) -> frozenset[RuleDep]:
        return frozenset({RuleDep.COORDINATES})

    @override
    def evaluate(self, batch: PairBatch) -> NDArray[np.bool_]:
        if (
            batch.record_ra is None
            or batch.record_dec is None
            or batch.candidate_ra is None
            or batch.candidate_dec is None
        ):
            raise ValueError("within_radius requires coordinate columns")
        d_dec = batch.record_dec - batch.candidate_dec
        d_ra = (batch.record_ra - batch.candidate_ra) * np.cos(
            np.radians((batch.record_dec + batch.candidate_dec) * 0.5)
        )
        distance_arcsec = np.hypot(d_dec, d_ra) * 3600.0
        return (distance_arcsec <= self.radius_arcsec) & np.isfinite(distance_arcsec)


class MatchingName(SubmitRule):
    @override
    def deps(self) -> frozenset[RuleDep]:
        return frozenset({RuleDep.NAME})

    @override
    def evaluate(self, batch: PairBatch) -> NDArray[np.bool_]:
        if batch.same_name is None:
            raise ValueError("matching_name requires same_name")
        return batch.same_name


class ClaimedPgc(SubmitRule):
    column: str

    @override
    def deps(self) -> frozenset[RuleDep]:
        return frozenset({RuleDep.CLAIMED_PGC})

    @override
    def evaluate(self, batch: PairBatch) -> NDArray[np.bool_]:
        if batch.claimed_pgc is None or batch.claimed_pgc_exists is None:
            raise ValueError("claimed_pgc requires claimed_pgc columns")
        return batch.claimed_pgc_exists & (batch.claimed_pgc == batch.candidate_pgcs)


class Redshift(SubmitRule):
    tolerance: float

    @override
    def deps(self) -> frozenset[RuleDep]:
        return frozenset({RuleDep.REDSHIFT})

    @override
    def evaluate(self, batch: PairBatch) -> NDArray[np.bool_]:
        if batch.record_redshift is None or batch.candidate_redshift is None:
            raise ValueError("redshift requires redshift columns")
        delta = np.abs(batch.candidate_redshift - batch.record_redshift)
        return np.isfinite(delta) & (delta < self.tolerance)


class Nature(SubmitRule):
    @override
    def deps(self) -> frozenset[RuleDep]:
        return frozenset({RuleDep.NATURE})

    @override
    def evaluate(self, batch: PairBatch) -> NDArray[np.bool_]:
        if batch.record_type is None or batch.candidate_type is None:
            raise ValueError("nature requires type columns")
        return np.array(
            [
                parameters.nature_matches(str(record_type), str(candidate_type))
                for record_type, candidate_type in zip(batch.record_type, batch.candidate_type, strict=True)
            ],
            dtype=np.bool_,
        )


class PValue(SubmitRule):
    min_p: float = pydantic.Field(ge=0, le=1)

    @override
    def deps(self) -> frozenset[RuleDep]:
        return frozenset({RuleDep.COORDINATES, RuleDep.REDSHIFT, RuleDep.NATURE})

    @override
    def evaluate(self, batch: PairBatch) -> NDArray[np.bool_]:
        if (
            batch.record_ra is None
            or batch.record_e_ra is None
            or batch.record_dec is None
            or batch.record_e_dec is None
            or batch.candidate_ra is None
            or batch.candidate_e_ra is None
            or batch.candidate_dec is None
            or batch.candidate_e_dec is None
            or batch.record_redshift is None
            or batch.record_redshift_error is None
            or batch.candidate_redshift is None
            or batch.candidate_redshift_error is None
            or batch.record_type is None
            or batch.candidate_type is None
        ):
            raise ValueError("pvalue requires coordinate, redshift, and nature columns")
        passed = np.zeros(len(batch), dtype=np.bool_)
        for idx in range(len(batch)):
            stats = statistics.candidate_statistics(
                record_ra=_optional_float(batch.record_ra[idx]),
                record_e_ra=_optional_float(batch.record_e_ra[idx]),
                record_dec=_optional_float(batch.record_dec[idx]),
                record_e_dec=_optional_float(batch.record_e_dec[idx]),
                candidate_ra=_optional_float(batch.candidate_ra[idx]),
                candidate_e_ra=_optional_float(batch.candidate_e_ra[idx]),
                candidate_dec=_optional_float(batch.candidate_dec[idx]),
                candidate_e_dec=_optional_float(batch.candidate_e_dec[idx]),
                record_z=_optional_float(batch.record_redshift[idx]),
                record_z_error=_optional_float(batch.record_redshift_error[idx]),
                candidate_z=_optional_float(batch.candidate_redshift[idx]),
                candidate_z_error=_optional_float(batch.candidate_redshift_error[idx]),
                record_type=_optional_type(batch.record_type[idx]),
                candidate_type=_optional_type(batch.candidate_type[idx]),
            )
            passed[idx] = stats.p is not None and stats.p >= self.min_p
        return passed


def _optional_float(value: np.floating) -> float | None:
    number = float(value)
    return number if np.isfinite(number) else None


def _optional_type(value: np.str_) -> str | None:
    text = str(value)
    return text if text else None


RULES: dict[str, type[SubmitRule]] = {
    "custom": custom.CustomRule,
    "within_radius": WithinRadius,
    "matching_name": MatchingName,
    "claimed_pgc": ClaimedPgc,
    "redshift": Redshift,
    "nature": Nature,
    "pvalue": PValue,
}
