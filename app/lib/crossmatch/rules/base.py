from enum import Enum

import numpy as np
import pydantic
from numpy.typing import NDArray


class RuleDep(Enum):
    COORDINATES = "coordinates"
    NAME = "name"
    DESIGNATIONS = "designations"
    CLAIMED_PGC = "claimed_pgc"
    REDSHIFT = "redshift"
    NATURE = "nature"


class PairBatch:
    def __init__(
        self,
        record_ids: NDArray[np.int64],
        candidate_pgcs: NDArray[np.int64],
        *,
        record_ra: NDArray[np.float64] | None = None,
        record_e_ra: NDArray[np.float64] | None = None,
        record_dec: NDArray[np.float64] | None = None,
        record_e_dec: NDArray[np.float64] | None = None,
        candidate_ra: NDArray[np.float64] | None = None,
        candidate_e_ra: NDArray[np.float64] | None = None,
        candidate_dec: NDArray[np.float64] | None = None,
        candidate_e_dec: NDArray[np.float64] | None = None,
        same_name: NDArray[np.bool_] | None = None,
        claimed_pgc: NDArray[np.int64] | None = None,
        claimed_pgc_exists: NDArray[np.bool_] | None = None,
        record_redshift: NDArray[np.float64] | None = None,
        record_redshift_error: NDArray[np.float64] | None = None,
        candidate_redshift: NDArray[np.float64] | None = None,
        candidate_redshift_error: NDArray[np.float64] | None = None,
        record_type: NDArray[np.str_] | None = None,
        candidate_type: NDArray[np.str_] | None = None,
        record_name: NDArray[np.str_] | None = None,
        candidate_name: NDArray[np.str_] | None = None,
    ) -> None:
        self.record_ids = record_ids
        self.candidate_pgcs = candidate_pgcs
        self.record_ra = record_ra
        self.record_e_ra = record_e_ra
        self.record_dec = record_dec
        self.record_e_dec = record_e_dec
        self.candidate_ra = candidate_ra
        self.candidate_e_ra = candidate_e_ra
        self.candidate_dec = candidate_dec
        self.candidate_e_dec = candidate_e_dec
        self.same_name = same_name
        self.claimed_pgc = claimed_pgc
        self.claimed_pgc_exists = claimed_pgc_exists
        self.record_redshift = record_redshift
        self.record_redshift_error = record_redshift_error
        self.candidate_redshift = candidate_redshift
        self.candidate_redshift_error = candidate_redshift_error
        self.record_type = record_type
        self.candidate_type = candidate_type
        self.record_name = record_name
        self.candidate_name = candidate_name

    def __len__(self) -> int:
        return len(self.record_ids)


class SubmitRule(pydantic.BaseModel):
    def deps(self) -> frozenset[RuleDep]:
        raise NotImplementedError

    def evaluate(self, batch: PairBatch) -> NDArray[np.bool_]:
        raise NotImplementedError
