from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Iterable

from .utils import utc_now

HISTORY_SCHEMA_VERSION = "2.0.0"


class HistoryStore:
    def __init__(self, path: Path, raw_retention_days: int = 30, aggregate_retention_days: int = 365, enabled: bool = True):
        self.path = Path(path)
        self.raw_retention_days = raw_retention_days
        self.aggregate_retention_days = aggregate_retention_days
        self.enabled = enabled
        self._lock = asyncio.Lock()
        self._last_vehicle_fingerprint: dict[str, tuple[object, ...]] = {}

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA busy_timeout=30000")
        return con

    async def initialize(self) -> None:
        if not self.enabled:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self._initialize_sync)

    def _initialize_sync(self) -> None:
        with self._connect() as con:
            con.executescript("""
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS vehicle_observations(
 id INTEGER PRIMARY KEY AUTOINCREMENT, observed_at INTEGER NOT NULL, feed_timestamp INTEGER,
 vehicle_id TEXT NOT NULL, entity_id TEXT, trip_id TEXT, route_id TEXT, line TEXT, mode TEXT,
 lat REAL, lon REAL, bearing REAL, speed_mps REAL, stop_id TEXT, stop_sequence INTEGER,
 current_status TEXT, delay_seconds INTEGER, stale INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_vo_vehicle_time ON vehicle_observations(vehicle_id,observed_at);
CREATE INDEX IF NOT EXISTS idx_vo_trip_time ON vehicle_observations(trip_id,observed_at);
CREATE INDEX IF NOT EXISTS idx_vo_line_time ON vehicle_observations(line,observed_at);
CREATE INDEX IF NOT EXISTS idx_vo_time ON vehicle_observations(observed_at);
CREATE TABLE IF NOT EXISTS vehicle_observations_1m(
 bucket_ts INTEGER NOT NULL, vehicle_id TEXT NOT NULL, trip_id TEXT, route_id TEXT, line TEXT, mode TEXT,
 lat REAL, lon REAL, avg_speed_mps REAL, max_delay_seconds INTEGER, samples INTEGER NOT NULL,
 PRIMARY KEY(bucket_ts,vehicle_id)
);
CREATE INDEX IF NOT EXISTS idx_vo1m_vehicle_time ON vehicle_observations_1m(vehicle_id,bucket_ts);
CREATE TABLE IF NOT EXISTS trip_delay_observations(
 observed_at INTEGER NOT NULL, feed_timestamp INTEGER, trip_id TEXT NOT NULL, route_id TEXT,
 stop_id TEXT, stop_sequence INTEGER, delay_seconds INTEGER, schedule_relationship TEXT,
 PRIMARY KEY(observed_at,trip_id,stop_id,stop_sequence)
);
CREATE INDEX IF NOT EXISTS idx_tdo_trip_time ON trip_delay_observations(trip_id,observed_at);
CREATE INDEX IF NOT EXISTS idx_tdo_time ON trip_delay_observations(observed_at);
CREATE TABLE IF NOT EXISTS alerts_history(
 entity_id TEXT PRIMARY KEY, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
 header TEXT, effect TEXT, cause TEXT, payload_json TEXT NOT NULL
);
""")
            con.execute("INSERT INTO meta(key,value) VALUES('schema_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (HISTORY_SCHEMA_VERSION,))
            con.commit()

    @staticmethod
    def _delay_for_vehicle(vehicle: dict[str, object], trip_update: dict[str, object] | None) -> int | None:
        if not trip_update:
            return None
        sequence = vehicle.get("current_stop_sequence")
        stop_id = vehicle.get("stop_id")
        for stop in trip_update.get("stops", []):  # type: ignore[union-attr]
            if stop.get("stop_sequence") == sequence or (stop_id and stop.get("stop_id") == stop_id):
                event = stop.get("departure") or stop.get("arrival") or {}
                if event.get("delay") is not None:
                    return int(event["delay"])
        delay = trip_update.get("delay")
        return int(delay) if delay is not None else None

    async def record_vehicle_snapshot(self, vehicles: Iterable[dict[str, object]], mapping: dict[str, dict[str, object]], trip_updates: dict[str, dict[str, object]], feed_timestamp: int | None) -> int:
        if not self.enabled:
            return 0
        observed_at = int(time.time())
        rows = []
        for vehicle in vehicles:
            vehicle_id = str(vehicle.get("vehicle_id") or vehicle.get("entity_id") or "")
            if not vehicle_id:
                continue
            trip = vehicle.get("trip") or {}
            trip_id = str(trip.get("trip_id") or "")  # type: ignore[union-attr]
            route = mapping.get(trip_id, {})
            position = vehicle.get("position") or {}
            delay = self._delay_for_vehicle(vehicle, trip_updates.get(trip_id))
            fingerprint = (trip_id, position.get("lat"), position.get("lon"), vehicle.get("current_stop_sequence"), vehicle.get("stop_id"), vehicle.get("timestamp"), delay)
            if self._last_vehicle_fingerprint.get(vehicle_id) == fingerprint:
                continue
            self._last_vehicle_fingerprint[vehicle_id] = fingerprint
            rows.append((observed_at, feed_timestamp, vehicle_id, vehicle.get("entity_id"), trip_id or None, route.get("route_id") or trip.get("route_id"), route.get("route_short_name"), route.get("mode"), position.get("lat"), position.get("lon"), position.get("bearing"), position.get("speed_mps"), vehicle.get("stop_id"), vehicle.get("current_stop_sequence"), vehicle.get("current_status"), delay, int(bool(vehicle.get("stale")))))
        if not rows:
            return 0
        async with self._lock:
            await asyncio.to_thread(self._insert_vehicle_rows, rows)
        return len(rows)

    def _insert_vehicle_rows(self, rows: list[tuple[object, ...]]) -> None:
        with self._connect() as con:
            con.executemany("INSERT INTO vehicle_observations(observed_at,feed_timestamp,vehicle_id,entity_id,trip_id,route_id,line,mode,lat,lon,bearing,speed_mps,stop_id,stop_sequence,current_status,delay_seconds,stale) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            con.commit()

    async def record_trip_updates(self, trip_updates: dict[str, dict[str, object]], feed_timestamp: int | None) -> int:
        if not self.enabled:
            return 0
        observed_at = int(time.time())
        rows = []
        for trip_id, update in trip_updates.items():
            trip = update.get("trip") or {}
            for stop in update.get("stops", []):  # type: ignore[union-attr]
                event = stop.get("departure") or stop.get("arrival") or {}
                delay = event.get("delay")
                rows.append((observed_at, feed_timestamp, trip_id, trip.get("route_id"), stop.get("stop_id") or "", stop.get("stop_sequence") or 0, delay, stop.get("schedule_relationship")))
        if not rows:
            return 0
        async with self._lock:
            await asyncio.to_thread(self._insert_trip_rows, rows)
        return len(rows)

    def _insert_trip_rows(self, rows: list[tuple[object, ...]]) -> None:
        with self._connect() as con:
            con.executemany("INSERT OR REPLACE INTO trip_delay_observations(observed_at,feed_timestamp,trip_id,route_id,stop_id,stop_sequence,delay_seconds,schedule_relationship) VALUES (?,?,?,?,?,?,?,?)", rows)
            con.commit()

    async def record_alerts(self, alerts: dict[str, dict[str, object]]) -> int:
        if not self.enabled or not alerts:
            return 0
        now = int(time.time())
        rows = [(entity_id, now, now, alert.get("header"), alert.get("effect"), alert.get("cause"), json.dumps(alert, ensure_ascii=False, separators=(",", ":"))) for entity_id, alert in alerts.items()]
        async with self._lock:
            await asyncio.to_thread(self._upsert_alerts, rows)
        return len(rows)

    def _upsert_alerts(self, rows: list[tuple[object, ...]]) -> None:
        with self._connect() as con:
            con.executemany("INSERT INTO alerts_history(entity_id,first_seen,last_seen,header,effect,cause,payload_json) VALUES (?,?,?,?,?,?,?) ON CONFLICT(entity_id) DO UPDATE SET last_seen=excluded.last_seen,header=excluded.header,effect=excluded.effect,cause=excluded.cause,payload_json=excluded.payload_json", rows)
            con.commit()

    async def compact_and_retain(self) -> dict[str, int]:
        if not self.enabled:
            return {"aggregated": 0, "deleted_raw": 0, "deleted_aggregate": 0}
        async with self._lock:
            return await asyncio.to_thread(self._compact_sync)

    def _compact_sync(self) -> dict[str, int]:
        now = int(time.time())
        raw_cutoff = now - self.raw_retention_days * 86400
        aggregate_cutoff = now - self.aggregate_retention_days * 86400
        with self._connect() as con:
            before = con.total_changes
            con.execute("""INSERT OR REPLACE INTO vehicle_observations_1m(bucket_ts,vehicle_id,trip_id,route_id,line,mode,lat,lon,avg_speed_mps,max_delay_seconds,samples) SELECT (observed_at/60)*60,vehicle_id,MAX(trip_id),MAX(route_id),MAX(line),MAX(mode),AVG(lat),AVG(lon),AVG(speed_mps),MAX(delay_seconds),COUNT(*) FROM vehicle_observations WHERE observed_at<? GROUP BY (observed_at/60)*60,vehicle_id""", (raw_cutoff,))
            aggregated = con.total_changes - before
            cur = con.execute("DELETE FROM vehicle_observations WHERE observed_at<?", (raw_cutoff,))
            deleted_raw = cur.rowcount
            cur = con.execute("DELETE FROM vehicle_observations_1m WHERE bucket_ts<?", (aggregate_cutoff,))
            deleted_aggregate = cur.rowcount
            con.execute("DELETE FROM trip_delay_observations WHERE observed_at<?", (aggregate_cutoff,))
            con.commit()
        return {"aggregated": aggregated, "deleted_raw": deleted_raw, "deleted_aggregate": deleted_aggregate}

    def _query(self, sql: str, args: tuple[object, ...]) -> list[dict[str, object]]:
        with self._connect() as con:
            return [dict(r) for r in con.execute(sql, args)]

    async def vehicle_history(self, vehicle_id: str, start_ts: int, end_ts: int, limit: int = 5000) -> list[dict[str, object]]:
        if not self.enabled:
            return []
        return await asyncio.to_thread(self._query, "SELECT * FROM vehicle_observations WHERE vehicle_id=? AND observed_at BETWEEN ? AND ? ORDER BY observed_at LIMIT ?", (vehicle_id, start_ts, end_ts, limit))

    async def trip_history(self, trip_id: str, start_ts: int, end_ts: int, limit: int = 10000) -> list[dict[str, object]]:
        if not self.enabled:
            return []
        return await asyncio.to_thread(self._query, "SELECT * FROM trip_delay_observations WHERE trip_id=? AND observed_at BETWEEN ? AND ? ORDER BY observed_at,stop_sequence LIMIT ?", (trip_id, start_ts, end_ts, limit))

    async def delay_stats(self, start_ts: int, end_ts: int, line: str | None = None) -> dict[str, object]:
        if not self.enabled:
            return {"samples": 0}
        sql = "SELECT COUNT(*) samples,AVG(delay_seconds) avg_delay_seconds,MAX(delay_seconds) max_delay_seconds,SUM(CASE WHEN delay_seconds>=300 THEN 1 ELSE 0 END) over_5min,SUM(CASE WHEN delay_seconds>=600 THEN 1 ELSE 0 END) over_10min FROM vehicle_observations WHERE observed_at BETWEEN ? AND ? AND delay_seconds IS NOT NULL"
        args: list[object] = [start_ts, end_ts]
        if line:
            sql += " AND line=?"
            args.append(line)
        rows = await asyncio.to_thread(self._query, sql, tuple(args))
        return rows[0] if rows else {"samples": 0}

    async def status(self) -> dict[str, object]:
        if not self.enabled:
            return {"enabled": False}
        def read() -> dict[str, object]:
            with self._connect() as con:
                tables = {}
                for table in ("vehicle_observations", "vehicle_observations_1m", "trip_delay_observations", "alerts_history"):
                    tables[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                version = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            return {"enabled": True, "db": str(self.path), "schema_version": version[0] if version else None, "counts": tables, "size_bytes": self.path.stat().st_size if self.path.exists() else 0, "checked_at": utc_now().isoformat()}
        return await asyncio.to_thread(read)
