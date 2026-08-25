import time
from pathlib import Path

import pytest

from app.history import HistoryStore


@pytest.mark.asyncio
async def test_history_deduplicates_semantically_identical_snapshots(tmp_path: Path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    await store.initialize()
    vehicle = {"entity_id":"e1","vehicle_id":"v1","trip":{"trip_id":"t1","route_id":"r1"},"position":{"lat":48.78,"lon":9.18,"bearing":12.0,"speed_mps":5.0},"current_stop_sequence":1,"stop_id":"de:test:1:1","timestamp":100,"current_status":"IN_TRANSIT_TO","stale":False}
    mapping = {"t1":{"route_id":"r1","route_short_name":"S1","mode":"Rail"}}
    updates = {"t1":{"trip":{"trip_id":"t1"},"delay":60,"stops":[]}}
    assert await store.record_vehicle_snapshot([vehicle], mapping, updates, 100) == 1
    newer_timestamp_only = {**vehicle, "timestamp": 101}
    assert await store.record_vehicle_snapshot([newer_timestamp_only], mapping, updates, 101) == 0
    rows = await store.vehicle_history("v1", 0, int(time.time()) + 10, resolution="raw")
    assert len(rows) == 1 and rows[0]["line"] == "S1" and rows[0]["delay_seconds"] == 60


@pytest.mark.asyncio
async def test_trip_updates_are_change_only(tmp_path: Path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    await store.initialize()
    update = {"t1":{"trip":{"trip_id":"t1","route_id":"r1","schedule_relationship":"SCHEDULED"},"stops":[{"stop_id":"s1","stop_sequence":1,"schedule_relationship":"SCHEDULED","departure":{"delay":60,"time":1000}}]}}
    assert await store.record_trip_updates(update, 1000) == 1
    assert await store.record_trip_updates(update, 1020) == 0
    changed = {"t1":{"trip":{"trip_id":"t1","route_id":"r1","schedule_relationship":"SCHEDULED"},"stops":[{"stop_id":"s1","stop_sequence":1,"schedule_relationship":"SCHEDULED","departure":{"delay":120,"time":1060}}]}}
    assert await store.record_trip_updates(changed, 1060) == 1
    rows = await store.trip_history("t1", 0, int(time.time()) + 10)
    assert len(rows) == 2 and [row["delay_seconds"] for row in rows] == [60, 120]


@pytest.mark.asyncio
async def test_history_compaction_is_incremental_and_auto_resolution_works(tmp_path: Path):
    store = HistoryStore(tmp_path / "history.sqlite3", raw_retention_days=0, aggregate_retention_days=365)
    await store.initialize()
    vehicle = {"entity_id":"e1","vehicle_id":"v1","trip":{"trip_id":"t1","route_id":"r1"},"position":{"lat":48.78,"lon":9.18,"bearing":0.0,"speed_mps":2.0},"current_stop_sequence":1,"stop_id":"de:test:1:1","timestamp":100,"current_status":"IN_TRANSIT_TO","stale":False}
    mapping = {"t1":{"route_id":"r1","route_short_name":"S1","mode":"Rail"}}
    updates = {"t1":{"trip":{"trip_id":"t1"},"delay":360,"stops":[]}}
    await store.record_vehicle_snapshot([vehicle], mapping, updates, 100)
    old = int(time.time()) - 3600
    with store._connect() as con:
        con.execute("UPDATE vehicle_observations SET observed_at=?", (old,)); con.commit()
    first = await store.compact_and_retain()
    second = await store.compact_and_retain()
    assert first["aggregated"] >= 1
    assert second["aggregated"] == 0
    rows = await store.vehicle_history("v1", old - 60, int(time.time()), resolution="auto")
    assert rows and rows[0]["resolution"] == "1m"
    stats = await store.delay_stats(old - 60, int(time.time()), "S1")
    assert stats["samples"] >= 1 and stats["max_delay_seconds"] == 360 and stats["over_5min"] >= 1
