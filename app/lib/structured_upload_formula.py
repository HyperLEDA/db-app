from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Annotated, Any

import numpy as np
import pydantic
from astropy import units as u
from pydantic_core import PydanticCustomError

from app.lib import formula, record_id

_COLUMN_LOOKUP = "col"
_LOOKUP_FIELDS = {_COLUMN_LOOKUP: None}


def parse(source: str) -> formula.Expression:
    return formula.parse(source, lookup_fields=_LOOKUP_FIELDS)


def referenced_columns(expression: formula.Expression) -> frozenset[str]:
    return frozenset(field for lookup, field in expression.referenced_fields if lookup == _COLUMN_LOOKUP)


def _validate_expression_str(source: str) -> str:
    diagnostics = formula.validate_expression(source, lookup_fields=_LOOKUP_FIELDS)
    if not diagnostics:
        return source
    raise PydanticCustomError(
        "expression",
        "invalid expression",
        {"diagnostics": [asdict(item) for item in diagnostics]},
    )


ExpressionStr = Annotated[str, pydantic.AfterValidator(_validate_expression_str)]


def expression_syntax_help() -> str:
    return f"""\
{formula.expression_syntax_help()}

## Rawdata columns

Use `{_COLUMN_LOOKUP}("name")` to read a rawdata column. Values carry the units from column metadata.
Log columns (`mag`/`dex`) yield the bare exponent. Multiply by the scale yourself.

## Examples

- Fill a column with a constant such as `1.5`, `180 * deg`, or `"G"`
- Copy another column with `col("ra")`
- Apply a mathematical expression with `3 * 10 ** col("logd25") * arcsec`
- Choose a value with `where(col("v") > 0, col("v"), 0)`
- Choose among several values with `select(col("t") == "E", 1, col("t") == "S", 2, 0)`
- Combine conditions with `and_(col("v") > 0, not_(isin(col("t"), "E", "S0")))`
- Match text with `where(contains(col("name"), "NGC"), 1, 0)`
- Slice and concatenate text with `"NGC " + slice(col("name"), 3, 7)`
- Normalize a designation with `normalize_name(col("name"))`
- Parse text as a number with `num(slice(col("id"), 1, 5)) * deg`
- Convert coordinates to ICRS with `to_icrs_ra(col("al1950"), col("de1950"), "B1950")`
- Convert a velocity to heliocentric cz with `to_heliocentric_cz(col("VLSR"), col("ra"), col("dec"), "lsr")`"""


@dataclass(frozen=True)
class OutputField:
    name: str
    data_type: str
    unit: str | None = None


_FLOAT_TYPES = frozenset({"float", "double", "double precision", "real", "number"})
_INT_TYPES = frozenset(
    {
        "short",
        "int",
        "long",
        "integer",
        "smallint",
        "unsignedLong",
        "unsignedInt",
        "unsignedShort",
        "unsignedByte",
        "positiveInteger",
    }
)


def prepare_batch(
    rows: Sequence[Mapping[str, Any]],
    referenced: Sequence[str],
    column_units: Mapping[str, str],
    id_column: str,
) -> tuple[list[Mapping[str, Any]], list[int], dict[str, formula.Value]]:
    keep = np.ones(len(rows), dtype=bool)
    for column in referenced:
        keep &= np.fromiter((row.get(column) is not None for row in rows), dtype=bool, count=len(rows))
    kept = [row for row, flag in zip(rows, keep, strict=True) if flag]
    ids = [int(row[id_column]) for row in kept]
    columns = {
        column: formula.column_quantity([row[column] for row in kept], column_units.get(column, ""))
        for column in referenced
    }
    return kept, ids, columns


def evaluate_batch(
    rows: Sequence[Mapping[str, Any]],
    output_columns: Sequence[str],
    expressions: Mapping[str, str],
    parsed: Mapping[str, formula.Expression],
    fields_by_name: Mapping[str, OutputField],
    column_units: Mapping[str, str],
    id_column: str,
) -> tuple[list[int], list[list[Any]]]:
    referenced = sorted(set().union(*(referenced_columns(expr) for expr in parsed.values())))
    kept, ids, columns = prepare_batch(rows, referenced, column_units, id_column)
    if not kept:
        return [], []

    results = [
        evaluate_field(fields_by_name[name], expressions[name], parsed[name], columns, column_units, kept, ids)
        for name in output_columns
    ]
    return ids, [list(row) for row in zip(*results, strict=True)]


def evaluate_field(
    field: OutputField,
    source: str,
    expression: formula.Expression,
    columns: Mapping[str, formula.Value],
    column_units: Mapping[str, str],
    rows: Sequence[Mapping[str, Any]],
    ids: Sequence[int],
) -> list[Any]:
    if field.data_type in _FLOAT_TYPES or field.data_type in _INT_TYPES:
        return _evaluate_numeric(field, source, expression, columns, column_units, rows, ids)
    return _evaluate_text(field, source, expression, columns, column_units, len(rows))


def _evaluate_numeric(
    field: OutputField,
    source: str,
    expression: formula.Expression,
    columns: Mapping[str, formula.Value],
    column_units: Mapping[str, str],
    rows: Sequence[Mapping[str, Any]],
    ids: Sequence[int],
) -> list[Any]:
    size = len(rows)
    try:
        with np.errstate(all="ignore"):
            quantity = _as_quantity(formula.evaluate(expression, {_COLUMN_LOOKUP: columns}))
    except (formula.ExpressionEvaluationError, ValueError, u.UnitConversionError) as e:
        raise RuntimeError(
            f"failed to evaluate {field.name!r} ({source!r}){_context(expression, column_units)}: {e}"
        ) from e
    target = u.Unit(field.unit) if field.unit else u.Unit("")
    try:
        converted = np.asarray(quantity.to_value(target), dtype=float)
        if converted.shape == ():
            converted = np.full(size, converted.item())
        elif converted.shape != (size,):
            raise ValueError("expression must evaluate to a scalar value per row")
    except (ValueError, u.UnitConversionError) as e:
        raise RuntimeError(
            f"failed to convert {field.name!r} ({source!r}) to {field.unit or 'dimensionless'}"
            f"{_context(expression, column_units)}: {e}"
        ) from e
    _check_finite(field, source, expression, converted, rows, ids)
    if field.data_type in _INT_TYPES:
        return converted.astype(np.int64).tolist()
    return converted.tolist()


def _check_finite(
    field: OutputField,
    source: str,
    expression: formula.Expression,
    numbers: np.ndarray,
    rows: Sequence[Mapping[str, Any]],
    ids: Sequence[int],
) -> None:
    bad = np.flatnonzero(~np.isfinite(numbers))
    if len(bad) == 0:
        return
    first = int(bad[0])
    inputs = ", ".join(f"{column}={rows[first][column]!r}" for column in sorted(referenced_columns(expression)))
    raise RuntimeError(
        f"{field.name!r} ({source!r}) produced {len(bad)} non-finite value(s) out of {len(numbers)} rows; "
        f"first at record {record_id.format_record_id(ids[first])}, value {numbers[first]!r}"
        + (f", inputs: {inputs}" if inputs else "")
    )


def _evaluate_text(
    field: OutputField,
    source: str,
    expression: formula.Expression,
    columns: Mapping[str, formula.Value],
    column_units: Mapping[str, str],
    size: int,
) -> list[str]:
    try:
        with np.errstate(all="ignore"):
            return formula.value_to_str_list(formula.evaluate(expression, {_COLUMN_LOOKUP: columns}), size)
    except (formula.ExpressionEvaluationError, ValueError, TypeError) as e:
        raise RuntimeError(
            f"failed to evaluate {field.name!r} ({source!r}){_context(expression, column_units)}: {e}"
        ) from e


def _context(expression: formula.Expression, column_units: Mapping[str, str]) -> str:
    columns = referenced_columns(expression)
    if not columns:
        return ""
    parts = [f"{column}={column_units.get(column, '')!r}" for column in sorted(columns)]
    return f"; columns: {', '.join(parts)}"


def _as_quantity(value: object) -> u.Quantity:
    if isinstance(value, u.Quantity):
        return value
    if isinstance(value, (np.ndarray, np.number, int, float)) and np.asarray(value).dtype.kind in "fiu":
        return np.asarray(value, dtype=float) * u.Unit("")
    raise ValueError(f"numeric expression must evaluate to a quantity, got {type(value).__name__}")
