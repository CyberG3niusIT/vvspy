from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.static_gtfs import StaticGTFS
from app.utils import efa_coord, gtfs_time_to_seconds, route_mode


def test_static_import_search_modes_and_midnight(gtfs_zip: Path, tmp_path: Path):
    repo = StaticGTFS(gtfs_zip, tmp_path / "static.sqlite3", import_shapes=True)
    stats = repo.ensure_imported()
    assert stats["feed_version"] == "test"
    assert stats["counts"]["trips"] == 2
    assert repo.search_stops("Test Hauptbahnhof")[0]["stop_id"] == "de:test:1"
    assert repo.list_lines("S1")[0]["mode"] == "Rail"
    assert len(repo.get_shape("sh1")) == 2
    at = datetime(2026, 8, 24, 23, 55, tzinfo=ZoneInfo("Europe/Berlin"))
    deps = repo.scheduled_departures("de:test:1", at, 10, 30, True)
    assert any(x["trip_id"] == "t2" and str(x["planned_departure"]).startswith("2026-08-25T00:10:00") for x in deps)


def test_utils():
    assert gtfs_time_to_seconds("25:10:05") == 90605
    assert route_mode(402) == "Underground"
    assert route_mode(109) == "Rail"
    assert route_mode(715) == "Bus"
    coord = efa_coord([48704220.416307, 9471045.838306])
    assert round(coord["lat"], 6) == 48.704220
    assert round(coord["lon"], 6) == 9.471046
