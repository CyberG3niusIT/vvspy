from pathlib import Path

import pytest
from google.transit import gtfs_realtime_pb2

from app.config import Settings
from app.eventbus import EventBus
from app.history import HistoryStore
from app.realtime import RealtimeManager
from app.static_gtfs import StaticGTFS


@pytest.mark.asyncio
async def test_vehicle_and_tripupdate_ingest(gtfs_zip: Path, tmp_path: Path):
    static = StaticGTFS(gtfs_zip, tmp_path / "static.sqlite3")
    static.ensure_imported()
    history = HistoryStore(tmp_path / "history.sqlite3")
    await history.initialize()
    settings = Settings(gtfs_zip=gtfs_zip, static_db=tmp_path / "static.sqlite3", history_db=tmp_path / "history.sqlite3", rt_enabled=False, efa_enabled=False)
    rt = RealtimeManager(settings, static, history, EventBus())
    try:
        trip_feed = gtfs_realtime_pb2.FeedMessage()
        trip_feed.header.gtfs_realtime_version = "2.0"; trip_feed.header.timestamp = 1000
        entity = trip_feed.entity.add(); entity.id = "tu1"; entity.trip_update.trip.trip_id = "t1"; entity.trip_update.trip.route_id = "r1"; entity.trip_update.timestamp = 1000
        stu = entity.trip_update.stop_time_update.add(); stu.stop_sequence = 1; stu.stop_id = "de:test:1:1"; stu.departure.delay = 180
        await rt.ingest_bytes("trip_updates", trip_feed.SerializeToString())

        vehicle_feed = gtfs_realtime_pb2.FeedMessage()
        vehicle_feed.header.gtfs_realtime_version = "2.0"; vehicle_feed.header.timestamp = 1001
        ve = vehicle_feed.entity.add(); ve.id = "e1"; ve.vehicle.trip.trip_id = "t1"; ve.vehicle.vehicle.id = "v1"; ve.vehicle.position.latitude = 48.78; ve.vehicle.position.longitude = 9.18; ve.vehicle.current_stop_sequence = 1; ve.vehicle.stop_id = "de:test:1:1"; ve.vehicle.timestamp = 1001
        info = await rt.ingest_bytes("vehicles", vehicle_feed.SerializeToString())
        assert info["normalized_count"] == 1
        live = rt.enriched_vehicles()[0]
        assert live["line"] == "S1"
        assert live["delay_seconds"] == 180
        status = await history.status()
        assert status["counts"]["vehicle_observations"] == 1
    finally:
        await rt.client.aclose()
