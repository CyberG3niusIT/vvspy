#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"
VENV="${VALIDATION_VENV:-$HERE/.validate-venv}"
python3 -m venv "$VENV"
"$VENV/bin/python" -m pip install --upgrade pip
"$VENV/bin/python" -m pip install -e '.[dev]'
"$VENV/bin/python" -m compileall -q app tests
"$VENV/bin/ruff" check .
"$VENV/bin/pytest" -q
"$VENV/bin/python" -m pip check
printf '\n[OK] Offline release gate komplett grün.\n'
