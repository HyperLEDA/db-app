import ast
from collections.abc import Mapping, Set
from dataclasses import asdict, dataclass
from typing import Annotated, final

import pydantic
from pydantic_core import PydanticCustomError

from app.lib.formula.constants import NAMED_CONSTANTS
from app.lib.formula.functions import COL_FUNCTION, FUNCTIONS

_RESTRICTED_NODES = (
    ast.Constant,
    ast.Call,
    ast.Name,
    ast.Load,
    ast.BinOp,
    ast.UnaryOp,
    ast.Compare,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.Mod,
    ast.Pow,
    ast.UAdd,
    ast.USub,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
)


@final
@dataclass(frozen=True)
class ExpressionDiagnostic:
    message: str
    start_line: int
    start_column: int
    end_line: int
    end_column: int


def _validate_expression_str(source: str) -> str:
    diagnostics = validate_expression(source)
    if not diagnostics:
        return source
    raise PydanticCustomError(
        "expression",
        "invalid expression",
        {"diagnostics": [asdict(item) for item in diagnostics]},
    )


ExpressionStr = Annotated[str, pydantic.AfterValidator(_validate_expression_str)]


def _from_syntax_error(error: SyntaxError, source: str) -> ExpressionDiagnostic:
    start_line = error.lineno if error.lineno and error.lineno > 0 else 1
    start_column = error.offset if error.offset and error.offset > 0 else 1
    end_line = error.end_lineno if error.end_lineno and error.end_lineno > 0 else start_line
    end_column = error.end_offset if error.end_offset and error.end_offset > start_column else start_column + 1
    lines = source.splitlines() or [source]
    if start_line == end_line and start_line <= len(lines):
        end_column = min(max(end_column, start_column + 1), len(lines[start_line - 1]) + 1)
    return ExpressionDiagnostic(
        message=error.msg or "invalid syntax",
        start_line=start_line,
        start_column=start_column,
        end_line=end_line,
        end_column=end_column,
    )


def _from_node(node: ast.AST, message: str) -> ExpressionDiagnostic:
    start_line = getattr(node, "lineno", 1) or 1
    start_column = (getattr(node, "col_offset", 0) or 0) + 1
    end_line = getattr(node, "end_lineno", None) or start_line
    end_offset = getattr(node, "end_col_offset", None)
    end_column = end_offset + 1 if end_offset is not None else start_column + 1
    if end_line == start_line and end_column <= start_column:
        end_column = start_column + 1
    return ExpressionDiagnostic(
        message=message,
        start_line=start_line,
        start_column=start_column,
        end_line=end_line,
        end_column=end_column,
    )


def _literal_lookup_arg(node: ast.Call, name: str) -> str:
    if node.keywords or len(node.args) != 1:
        raise ValueError(f"{name}() takes exactly one string argument")
    arg = node.args[0]
    if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
        raise ValueError(f"{name}() argument must be a string literal")
    return arg.value


def _collect_diagnostics(
    root: ast.AST,
    lookup_fields: Mapping[str, Set[str]] | None,
) -> tuple[frozenset[str], list[ExpressionDiagnostic]]:
    columns: set[str] = set()
    diagnostics: list[ExpressionDiagnostic] = []
    functions = {fn.name for fn in FUNCTIONS}
    names = {constant.name for constant in NAMED_CONSTANTS}
    lookups = {COL_FUNCTION.name: None} if lookup_fields is None else lookup_fields
    if lookup_fields is None:
        names |= functions

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            name = node.func.id
            if name in lookups:
                try:
                    field = _literal_lookup_arg(node, name)
                    allowed_fields = lookups[name]
                    if allowed_fields is None:
                        columns.add(field)
                    elif field not in allowed_fields:
                        diagnostics.append(_from_node(node.args[0], f"unknown {name} field: {field!r}"))
                except ValueError as exc:
                    diagnostics.append(_from_node(node, str(exc)))
                return
            if name not in functions:
                diagnostics.append(_from_node(node.func, f"unknown function: {name}"))
            if node.keywords:
                diagnostics.append(_from_node(node, "keyword arguments are not allowed"))
            for arg in node.args:
                visit(arg)
            return
        if isinstance(node, ast.Call):
            diagnostics.append(_from_node(node.func, "only simple function calls are allowed"))
        if isinstance(node, ast.Name) and node.id not in names:
            message = f"unknown name {node.id!r}"
            if lookup_fields is None:
                message += (
                    f"; use {COL_FUNCTION.name}() for columns, "
                    "a predefined constant/function, or quotes for a string literal"
                )
            diagnostics.append(_from_node(node, message))
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(root)
    return frozenset(columns), diagnostics


def _parse_expression_ast(source: str) -> tuple[ast.AST | None, SyntaxError | None]:
    try:
        return ast.parse(source, mode="eval"), None
    except SyntaxError as first:
        if "\n" not in source:
            return None, first
        try:
            return ast.parse(f"({source})", mode="eval"), None
        except SyntaxError as wrapped:
            return None, wrapped


def _restricted_syntax_diagnostic(node: ast.AST) -> ExpressionDiagnostic | None:
    if not isinstance(node, _RESTRICTED_NODES):
        return _from_node(node, f"{type(node).__name__} is not allowed in this expression")
    if isinstance(node, ast.Constant) and type(node.value) not in {bool, int, float, str}:
        return _from_node(node, "expected a number, string, or boolean literal")
    if isinstance(node, ast.Compare) and len(node.ops) > 1:
        return _from_node(node, "combine comparisons with and_()")
    return None


def diagnose_expression(
    source: str,
    *,
    lookup_fields: Mapping[str, Set[str]] | None = None,
) -> tuple[ast.AST | None, frozenset[str], list[ExpressionDiagnostic]]:
    tree, syntax_error = _parse_expression_ast(source)
    if tree is None:
        message = (
            _from_syntax_error(syntax_error, source)
            if syntax_error is not None
            else ExpressionDiagnostic("invalid expression", 1, 1, 1, 2)
        )
        return None, frozenset(), [message]
    if lookup_fields is not None:
        for node in ast.walk(tree.body):
            if diagnostic := _restricted_syntax_diagnostic(node):
                return tree, frozenset(), [diagnostic]
    columns, diagnostics = _collect_diagnostics(tree.body, lookup_fields)
    return tree, columns, diagnostics


def validate_expression(source: str) -> list[ExpressionDiagnostic]:
    if not source.strip():
        return []
    _, _, diagnostics = diagnose_expression(source)
    return diagnostics
