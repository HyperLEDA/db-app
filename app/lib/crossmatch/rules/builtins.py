from typing import override

import numpy as np
from numpy.typing import NDArray

from app.lib.crossmatch.parameters import SIMILAR_TYPES
from app.lib.crossmatch.rules.base import PairBatch, RuleDep, SubmitRule


class WithinRadius(SubmitRule):
    radius_arcsec: float

    @override
    def deps(self) -> frozenset[RuleDep]:
        return frozenset({RuleDep.COORDINATES})

    @override
    def evaluate(self, batch: PairBatch) -> NDArray[np.bool_]:
        if batch.distance_arcsec is None:
            raise ValueError("within_radius requires distance_arcsec")
        return (batch.distance_arcsec <= self.radius_arcsec) & np.isfinite(batch.distance_arcsec)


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
        result = np.zeros(len(batch), dtype=np.bool_)
        for i, (record_type, candidate_type) in enumerate(zip(batch.record_type, batch.candidate_type, strict=True)):
            record_name = str(record_type)
            other_name = str(candidate_type)
            if not record_name or not other_name:
                continue
            result[i] = record_name == other_name or other_name in SIMILAR_TYPES.get(record_name, set())
        return result


RULES: dict[str, type[SubmitRule]] = {
    "within_radius": WithinRadius,
    "matching_name": MatchingName,
    "claimed_pgc": ClaimedPgc,
    "redshift": Redshift,
    "nature": Nature,
}
