#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request


def get(base: str, path: str, key: str = "") -> dict:
    request = urllib.request.Request(base.rstrip("/") + path, headers={"X-API-Key": key} if key else {})
    with urllib.request.urlopen(request, timeout=30) as response:
        if response.status != 200:
            raise RuntimeError(f"{path}: HTTP {response.status}")
        return json.loads(response.read())


def main() -> int:
    parser = argparse.ArgumentParser(description="WIMAEDV VVS ULTIMATIV API live deployment gate")
    parser.add_argument("--base", default="http://127.0.0.1:8088")
    parser.add_argument("--key", default="")
    parser.add_argument("--require-live", action="store_true", help="Fehlschlag, wenn die drei RT-Feeds nicht grün sind")
    args = parser.parse_args()
    checks = []
    try:
        ready = get(args.base, "/ready")
        assert ready.get("ready") is True
        checks.append("ready")

        health = get(args.base, "/health", args.key)
        assert health.get("static", {}).get("ready") is True
        assert health.get("static", {}).get("counts", {}).get("stops", 0) > 0
        assert health.get("history", {}).get("enabled") is True
        checks.append("static+history")

        search = get(args.base, "/api/v2/stops/search?" + urllib.parse.urlencode({"q":"Stuttgart Hauptbahnhof","source":"static"}), args.key)
        assert search.get("static")
        checks.append("static-search")

        board = get(args.base, "/api/v2/board/de:08111:6115?limit=3&horizon_minutes=240", args.key)
        assert board.get("stop", {}).get("stop_id") == "de:08111:6115"
        checks.append("board")

        if args.require_live:
            statuses = health.get("realtime", {})
            for feed in ("vehicles", "trip_updates", "alerts"):
                assert statuses.get(feed, {}).get("ok") is True, f"Realtime {feed} nicht grün: {statuses.get(feed)}"
            assert health.get("realtime_counts", {}).get("vehicles", 0) > 0
            checks.append("gtfs-rt")

        print(json.dumps({"ok": True, "checks": checks, "feed_version": health.get("static", {}).get("feed_version"), "realtime_counts": health.get("realtime_counts")}, indent=2, ensure_ascii=False))
        return 0
    except (AssertionError, RuntimeError, urllib.error.URLError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "checks_passed": checks, "error": str(exc)}, indent=2, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
