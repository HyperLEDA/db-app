from collections.abc import Mapping, Set
from dataclasses import dataclass
from types import CodeType
from typing import final

from astropy import units as u

from app.lib.formula.errors import ExpressionEvaluationError, ExpressionSyntaxError
from app.lib.formula.namespace import build_namespace
from app.lib.formula.validate import diagnose_expression
from app.lib.formula.values import Value


@final
@dataclass(frozen=True)
class Expression:
    referenced_columns: frozenset[str]
    code: CodeType


def parse(
    source: str,
    *,
    lookup_fields: Mapping[str, Set[str]] | None = None,
) -> Expression:
    tree, referenced_columns, diagnostics = diagnose_expression(source.strip(), lookup_fields=lookup_fields)
    if tree is None or diagnostics:
        message = diagnostics[0].message if diagnostics else "invalid expression"
        raise ExpressionSyntaxError(message)
    code = compile(tree, "<expression>", "eval")
    return Expression(referenced_columns=referenced_columns, code=code)


def evaluate(expression: Expression, lookups: Mapping[str, Mapping[str, Value]]) -> Value:
    try:
        return eval(expression.code, build_namespace(lookups))  # noqa: S307
    except (KeyError, NameError, TypeError, ValueError, ArithmeticError, u.UnitsError) as e:
        raise ExpressionEvaluationError(str(e)) from e
