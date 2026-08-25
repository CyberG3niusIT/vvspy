#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"
python3 -m pip install -e '.[dev]'
python3 -m compileall -q app tests
ruff check .
pytest -q
python3 -m pip check
printf '\n[OK] Offline release gate komplett grün.\n'
