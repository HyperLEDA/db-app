from collections.abc import Mapping
from typing import Self, override

import numpy as np
import pydantic
from numpy.typing import NDArray

from app.lib import formula
from app.lib.crossmatch.rules import base

_SHARED_FIELDS = ("ra", "e_ra", "dec", "e_dec", "redshift", "redshift_error", "type", "name")
_COLUMNS = {
    "record": {
        "id": "record_ids",
        **{field: f"record_{field}" for field in _SHARED_FIELDS},
    },
    "candidate": {
        "pgc": "candidate_pgcs",
        **{field: f"candidate_{field}" for field in _SHARED_FIELDS},
    },
}
_DEPS = frozenset({base.RuleDep.COORDINATES, base.RuleDep.REDSHIFT, base.RuleDep.NATURE, base.RuleDep.DESIGNATIONS})


def _column_values(batch: base.PairBatch, columns: Mapping[str, str]) -> dict[str, NDArray]:
    values: dict[str, NDArray | None] = {field: getattr(batch, attribute) for field, attribute in columns.items()}
    return {field: value for field, value in values.items() if value is not None}


class CustomRule(base.SubmitRule):
    expression: str = pydantic.Field(min_length=1, max_length=4096, frozen=True)
    _compiled: formula.Expression = pydantic.PrivateAttr()

    @pydantic.model_validator(mode="after")
    def _compile(self) -> Self:
        try:
            self._compiled = formula.parse(
                self.expression,
                lookup_fields={scope: columns.keys() for scope, columns in _COLUMNS.items()},
            )
        except formula.ExpressionError as e:
            raise ValueError(f"Invalid custom rule: {e}") from e
        return self

    @override
    def deps(self) -> frozenset[base.RuleDep]:
        return _DEPS

    @override
    def evaluate(self, batch: base.PairBatch) -> NDArray[np.bool_]:
        size = len(batch)
        if not size:
            return np.empty(0, dtype=np.bool_)
        result = formula.evaluate(
            self._compiled,
            {scope: _column_values(batch, columns) for scope, columns in _COLUMNS.items()},
        )
        if isinstance(result, (bool, np.bool_)):
            return np.full(size, result, dtype=np.bool_)
        if type(result) is np.ndarray and result.dtype == np.dtype(np.bool_):
            if result.shape == ():
                return np.full(size, result.item(), dtype=np.bool_)
            if result.shape == (size,):
                return result
        raise formula.ExpressionEvaluationError("Custom rule must return one boolean per record–candidate pair")
