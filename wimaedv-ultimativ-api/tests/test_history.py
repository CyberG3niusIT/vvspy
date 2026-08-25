import time
from pathlib import Path

import pytest

from app.history import HistoryStore


@pytest.mark.asyncio
async def test_history_deduplicates_vehicle_snapshots(tmp_path: Path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    await store.initialize()
    vehicle = {"entity_id":"e1","vehicle_id":"v1","trip":{"trip_id":"t1","route_id":"r1"},"position":{"lat":48.78,"lon":9.18,"bearing":12.0,"speed_mps":5.0},"current_stop_sequence":1,"stop_id":"de:test:1:1","timestamp":100,"current_status":"IN_TRANSIT_TO","stale":False}
    mapping = {"t1":{"route_id":"r1","route_short_name":"S1","mode":"Rail"}}
    updates = {"t1":{"trip":{"trip_id":"t1"},"delay":60,"stops":[]}}
    assert await store.record_vehicle_snapshot([vehicle], mapping, updates, 100) == 1
    assert await store.record_vehicle_snapshot([vehicle], mapping, updates, 100) == 0
    rows = await store.vehicle_history("v1", 0, int(time.time()) + 10)
    assert len(rows) == 1
    assert rows[0]["line"] == "S1"
    assert rows[0]["delay_seconds"] == 60
