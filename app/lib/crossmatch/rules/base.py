from enum import Enum

import numpy as np
import pydantic
from numpy.typing import NDArray


class RuleDep(Enum):
    COORDINATES = "coordinates"
    NAME = "name"
    CLAIMED_PGC = "claimed_pgc"
    REDSHIFT = "redshift"
    NATURE = "nature"


class PairBatch:
    def __init__(
        self,
        record_ids: NDArray[np.int64],
        candidate_pgcs: NDArray[np.int64],
        *,
        distance_arcsec: NDArray[np.float64] | None = None,
        same_name: NDArray[np.bool_] | None = None,
        claimed_pgc: NDArray[np.int64] | None = None,
        claimed_pgc_exists: NDArray[np.bool_] | None = None,
        record_redshift: NDArray[np.float64] | None = None,
        candidate_redshift: NDArray[np.float64] | None = None,
        record_type: NDArray[np.str_] | None = None,
        candidate_type: NDArray[np.str_] | None = None,
    ) -> None:
        self.record_ids = record_ids
        self.candidate_pgcs = candidate_pgcs
        self.distance_arcsec = distance_arcsec
        self.same_name = same_name
        self.claimed_pgc = claimed_pgc
        self.claimed_pgc_exists = claimed_pgc_exists
        self.record_redshift = record_redshift
        self.candidate_redshift = candidate_redshift
        self.record_type = record_type
        self.candidate_type = candidate_type

    def __len__(self) -> int:
        return len(self.record_ids)


class SubmitRule(pydantic.BaseModel):
    def deps(self) -> frozenset[RuleDep]:
        raise NotImplementedError

    def evaluate(self, batch: PairBatch) -> NDArray[np.bool_]:
        raise NotImplementedError
