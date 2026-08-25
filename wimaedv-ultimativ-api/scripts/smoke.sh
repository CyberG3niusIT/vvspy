#!/usr/bin/env bash
set -euo pipefail
BASE="${BASE:-http://127.0.0.1:8088}"; H=()
[[ -n "${API_KEY:-}" ]] && H=(-H "X-API-Key: $API_KEY")
curl -fsS "$BASE/ready" | python3 -m json.tool
curl -fsS "${H[@]}" "$BASE/health" | python3 -m json.tool
curl -fsS "${H[@]}" "$BASE/api/v2/stops/search?q=Stuttgart%20Hauptbahnhof&source=static" | python3 -m json.tool | head -n 80
curl -fsS "${H[@]}" "$BASE/api/v2/live/vehicles?limit=3" | python3 -m json.tool | head -n 120
