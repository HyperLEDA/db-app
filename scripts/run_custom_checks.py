#!/usr/bin/env python3

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"


def _load_scripts() -> dict[str, str]:
    with (ROOT / "pyproject.toml").open("rb") as f:
        config = tomllib.load(f)["tool"]["custom-checks"]
    return {check_id: entry["script"] for check_id, entry in config.items()}


def main() -> int:
    failed = False
    for check_id, script_name in _load_scripts().items():
        result = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / script_name), check_id],
            check=False,
        )
        if result.returncode != 0:
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
