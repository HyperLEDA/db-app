#!/usr/bin/env python3

from __future__ import annotations

import ast
import re
import sys
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONST_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
NOQA_RE = re.compile(r"#\s*noqa(?::\s*([A-Z0-9,\s]+))?", re.IGNORECASE)


@dataclass(frozen=True)
class Definition:
    path: Path
    line: int
    col: int
    name: str


def _load_config(check_id: str) -> tuple[list[Path], list[Path]]:
    with (ROOT / "pyproject.toml").open("rb") as f:
        entry = tomllib.load(f)["tool"]["custom-checks"][check_id]

    definition_paths = [ROOT / path for path in entry["paths"]]
    reference_paths = [ROOT / path for path in entry.get("reference_paths", entry["paths"])]
    return definition_paths, reference_paths


def _is_suppressed(source_lines: list[str], line: int, code: str) -> bool:
    if line < 1 or line > len(source_lines):
        return False
    match = NOQA_RE.search(source_lines[line - 1])
    if not match:
        return False
    codes = match.group(1)
    return codes is None or code in {c.strip() for c in codes.split(",")}


def _iter_python_files(roots: list[Path]) -> list[Path]:
    files: list[Path] = []
    for root in roots:
        candidates = root.rglob("*.py") if root.is_dir() else [root]
        for path in candidates:
            if ".venv" in path.parts or "__pycache__" in path.parts:
                continue
            files.append(path)
    return sorted(files)


def _collect_definitions(tree: ast.Module, path: Path, lines: list[str], code: str) -> list[Definition]:
    defs: list[Definition] = []
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]

        for target in targets:
            if (
                isinstance(target, ast.Name)
                and CONST_RE.match(target.id)
                and not target.id.startswith("_")
                and not _is_suppressed(lines, node.lineno, code)
            ):
                defs.append(Definition(path, node.lineno, target.col_offset + 1, target.id))
    return defs


def _count_references(tree: ast.Module) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if CONST_RE.match(node.id):
                counts[node.id] += 1
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if CONST_RE.match(node.attr):
                counts[node.attr] += 1
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if CONST_RE.match(alias.name):
                    counts[alias.name] += 1
    return counts


def scan(definition_paths: list[Path], reference_paths: list[Path], code: str) -> list[str]:
    definitions: list[Definition] = []
    total_refs: dict[str, int] = defaultdict(int)

    for path in _iter_python_files(definition_paths):
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        tree = ast.parse(source, filename=str(path))
        definitions.extend(_collect_definitions(tree, path, lines, code))

    for path in _iter_python_files(reference_paths):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for name, count in _count_references(tree).items():
            total_refs[name] += count

    errors: list[str] = []
    for d in definitions:
        if total_refs[d.name] == 1:
            errors.append(f"{d.path}:{d.line}:{d.col}: {code} Constant `{d.name}` is only used once; inline it")
    return errors


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: check_single_use_constants.py <check-id>", file=sys.stderr)
        return 2

    code = sys.argv[1]
    definition_paths, reference_paths = _load_config(code)
    existing_definitions = [path for path in definition_paths if path.exists()]
    existing_references = [path for path in reference_paths if path.exists()]
    if not existing_definitions or not existing_references:
        return 0

    errors = scan(existing_definitions, existing_references, code)
    for err in errors:
        print(err)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
