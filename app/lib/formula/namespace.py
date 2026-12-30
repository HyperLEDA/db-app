from collections.abc import Mapping

from app.lib.formula.constants import NAMED_CONSTANTS
from app.lib.formula.functions import FUNCTIONS
from app.lib.formula.operators import OPERATORS
from app.lib.formula.values import Value


def build_namespace(lookups: Mapping[str, Mapping[str, Value]]) -> dict[str, object]:
    return {
        **{name: fields.__getitem__ for name, fields in lookups.items()},
        "__builtins__": {},
        **{constant.name: constant.value for constant in NAMED_CONSTANTS},
        **{fn.name: fn.impl for fn in FUNCTIONS if fn.impl is not None},
    }


def expression_syntax_help() -> str:
    constants = ", ".join(f"`{constant.name}` ({constant.detail})" for constant in NAMED_CONSTANTS)
    functions = ", ".join(f"`{fn.signature}` ({fn.detail})" for fn in FUNCTIONS)
    operators = ", ".join(f"`{op.name}` ({op.detail})" for op in OPERATORS)
    return f"""\
## Expression syntax

Mathematical operations:
- Operators: {operators}
- Functions: {functions}
- Numbers are dimensionless
- String literals are supported (use quotes; bare names are not strings)
- Expressions may span multiple lines

Available constants: {constants}."""
