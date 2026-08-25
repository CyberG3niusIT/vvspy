from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Iterable

from .utils import utc_now

HISTORY_SCHEMA_VERSION = "2.2.0"


class HistoryStore:
    def __init__(self, path: Path, raw_retention_days: int = 30, aggregate_retention_days: int = 365, enabled: bool = True):
        self.path = Path(path)
        self.raw_retention_days = raw_retention_days
        self.aggregate_retention_days = aggregate_retention_days
        self.enabled = enabled
        self._lock = asyncio.Lock()
        self._last_vehicle_fingerprint: dict[str, tuple[object, ...]] = {}
        self._last_trip_stop_fingerprint: dict[tuple[str, str, int], tuple[object, ...]] = {}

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

    @staticmethod
    def _ensure_column(con: sqlite3.Connection, table: str, name: str, ddl: str) -> None:
        columns = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
        if name not in columns:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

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
 lat REAL, lon REAL, avg_speed_mps REAL, avg_delay_seconds REAL, max_delay_seconds INTEGER,
 over_5min_samples INTEGER NOT NULL DEFAULT 0, over_10min_samples INTEGER NOT NULL DEFAULT 0,
 samples INTEGER NOT NULL, PRIMARY KEY(bucket_ts,vehicle_id)
);
CREATE INDEX IF NOT EXISTS idx_vo1m_vehicle_time ON vehicle_observations_1m(vehicle_id,bucket_ts);
CREATE INDEX IF NOT EXISTS idx_vo1m_line_time ON vehicle_observations_1m(line,bucket_ts);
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
            self._ensure_column(con, "vehicle_observations_1m", "avg_delay_seconds", "REAL")
            self._ensure_column(con, "vehicle_observations_1m", "over_5min_samples", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(con, "vehicle_observations_1m", "over_10min_samples", "INTEGER NOT NULL DEFAULT 0")
            con.execute("INSERT INTO meta(key,value) VALUES('schema_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (HISTORY_SCHEMA_VERSION,))
            con.commit()

    @staticmethod
    def _delay_for_vehicle(vehicle: dict[str, object], trip_update: dict[str, object] | None) -> int | None:
        if not trip_update:
            return None
        sequence, stop_id = vehicle.get("current_stop_sequence"), vehicle.get("stop_id")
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
            route, position = mapping.get(trip_id, {}), vehicle.get("position") or {}
            delay = self._delay_for_vehicle(vehicle, trip_updates.get(trip_id))
            fingerprint = (trip_id, position.get("lat"), position.get("lon"), position.get("bearing"), position.get("speed_mps"), vehicle.get("current_stop_sequence"), vehicle.get("stop_id"), vehicle.get("current_status"), delay)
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
        """Persist semantic trip/stop changes, never every row of every FULL_DATASET poll."""
        if not self.enabled:
            return 0
        observed_at = int(time.time())
        rows = []
        live_keys: set[tuple[str, str, int]] = set()
        for trip_id, update in trip_updates.items():
            trip = update.get("trip") or {}
            route_id = trip.get("route_id")
            for stop in update.get("stops", []):  # type: ignore[union-attr]
                stop_id = str(stop.get("stop_id") or "")
                stop_sequence = int(stop.get("stop_sequence") or 0)
                key = (trip_id, stop_id, stop_sequence)
                live_keys.add(key)
                departure = stop.get("departure") or {}
                arrival = stop.get("arrival") or {}
                event = departure or arrival
                fingerprint = (event.get("delay"), event.get("time"), stop.get("schedule_relationship"), trip.get("schedule_relationship"))
                if self._last_trip_stop_fingerprint.get(key) == fingerprint:
                    continue
                self._last_trip_stop_fingerprint[key] = fingerprint
                rows.append((observed_at, feed_timestamp, trip_id, route_id, stop_id, stop_sequence, event.get("delay"), stop.get("schedule_relationship")))
        if len(self._last_trip_stop_fingerprint) > max(10_000, len(live_keys) * 2):
            self._last_trip_stop_fingerprint = {k: v for k, v in self._last_trip_stop_fingerprint.items() if k in live_keys}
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
        # Only completed minutes older than five minutes become immutable aggregates.
        compact_before = ((now - 300) // 60) * 60
        raw_retention_cutoff = now - self.raw_retention_days * 86400
        aggregate_retention_cutoff = now - self.aggregate_retention_days * 86400
        with self._connect() as con:
            row = con.execute("SELECT value FROM meta WHERE key='vehicle_1m_compacted_before'").fetchone()
            compact_from = int(row[0]) if row else 0
            aggregated = 0
            if compact_before > compact_from:
                before = con.total_changes
                con.execute("""INSERT OR REPLACE INTO vehicle_observations_1m(bucket_ts,vehicle_id,trip_id,route_id,line,mode,lat,lon,avg_speed_mps,avg_delay_seconds,max_delay_seconds,over_5min_samples,over_10min_samples,samples) SELECT (observed_at/60)*60,vehicle_id,MAX(trip_id),MAX(route_id),MAX(line),MAX(mode),AVG(lat),AVG(lon),AVG(speed_mps),AVG(delay_seconds),MAX(delay_seconds),SUM(CASE WHEN delay_seconds>=300 THEN 1 ELSE 0 END),SUM(CASE WHEN delay_seconds>=600 THEN 1 ELSE 0 END),COUNT(*) FROM vehicle_observations WHERE observed_at>=? AND observed_at<? GROUP BY (observed_at/60)*60,vehicle_id""", (compact_from, compact_before))
                aggregated = con.total_changes - before
                con.execute("INSERT INTO meta(key,value) VALUES('vehicle_1m_compacted_before',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(compact_before),))
            # Never delete a raw row that was not eligible for aggregation yet.
            safe_raw_delete_cutoff = min(raw_retention_cutoff, compact_before)
            deleted_raw = con.execute("DELETE FROM vehicle_observations WHERE observed_at<?", (safe_raw_delete_cutoff,)).rowcount
            deleted_aggregate = con.execute("DELETE FROM vehicle_observations_1m WHERE bucket_ts<?", (aggregate_retention_cutoff,)).rowcount
            con.execute("DELETE FROM trip_delay_observations WHERE observed_at<?", (aggregate_retention_cutoff,))
            con.commit()
        return {"aggregated": aggregated, "deleted_raw": deleted_raw, "deleted_aggregate": deleted_aggregate}

    def _query(self, sql: str, args: tuple[object, ...]) -> list[dict[str, object]]:
        with self._connect() as con:
            return [dict(r) for r in con.execute(sql, args)]

    async def vehicle_history(self, vehicle_id: str, start_ts: int, end_ts: int, limit: int = 5000, resolution: str = "auto") -> list[dict[str, object]]:
        if not self.enabled:
            return []
        raw_cutoff = int(time.time()) - self.raw_retention_days * 86400
        parts: list[dict[str, object]] = []
        if resolution in {"auto", "1m"} and (resolution == "1m" or start_ts < raw_cutoff):
            aggregate_end = end_ts if resolution == "1m" else min(end_ts, raw_cutoff - 1)
            if start_ts <= aggregate_end:
                rows = await asyncio.to_thread(self._query, "SELECT bucket_ts observed_at,vehicle_id,trip_id,route_id,line,mode,lat,lon,avg_speed_mps speed_mps,avg_delay_seconds delay_seconds,max_delay_seconds,samples,'1m' resolution FROM vehicle_observations_1m WHERE vehicle_id=? AND bucket_ts BETWEEN ? AND ? ORDER BY bucket_ts LIMIT ?", (vehicle_id, start_ts, aggregate_end, limit))
                parts.extend(rows)
        if resolution in {"auto", "raw"}:
            raw_start = start_ts if resolution == "raw" else max(start_ts, raw_cutoff)
            if raw_start <= end_ts and len(parts) < limit:
                rows = await asyncio.to_thread(self._query, "SELECT *, 'raw' resolution FROM vehicle_observations WHERE vehicle_id=? AND observed_at BETWEEN ? AND ? ORDER BY observed_at LIMIT ?", (vehicle_id, raw_start, end_ts, limit - len(parts)))
                parts.extend(rows)
        parts.sort(key=lambda x: int(x["observed_at"]))
        return parts[:limit]

    async def trip_history(self, trip_id: str, start_ts: int, end_ts: int, limit: int = 10000) -> list[dict[str, object]]:
        if not self.enabled:
            return []
        return await asyncio.to_thread(self._query, "SELECT * FROM trip_delay_observations WHERE trip_id=? AND observed_at BETWEEN ? AND ? ORDER BY observed_at,stop_sequence LIMIT ?", (trip_id, start_ts, end_ts, limit))

    async def trip_summary(self, trip_id: str, start_ts: int, end_ts: int) -> dict[str, object]:
        if not self.enabled:
            return {"trip_id": trip_id, "samples": 0}
        rows = await asyncio.to_thread(self._query, "SELECT COUNT(*) samples,MIN(observed_at) first_observed,MAX(observed_at) last_observed,AVG(delay_seconds) avg_delay_seconds,MAX(delay_seconds) max_delay_seconds FROM trip_delay_observations WHERE trip_id=? AND observed_at BETWEEN ? AND ? AND delay_seconds IS NOT NULL", (trip_id, start_ts, end_ts))
        peak = await asyncio.to_thread(self._query, "SELECT stop_id,stop_sequence,delay_seconds,observed_at FROM trip_delay_observations WHERE trip_id=? AND observed_at BETWEEN ? AND ? AND delay_seconds IS NOT NULL ORDER BY delay_seconds DESC LIMIT 1", (trip_id, start_ts, end_ts))
        summary = rows[0] if rows else {"samples": 0}
        summary["trip_id"] = trip_id
        summary["peak"] = peak[0] if peak else None
        return summary

    async def delay_stats(self, start_ts: int, end_ts: int, line: str | None = None) -> dict[str, object]:
        if not self.enabled:
            return {"samples": 0}
        raw_cutoff = int(time.time()) - self.raw_retention_days * 86400
        total_samples = 0
        weighted_delay = 0.0
        weighted_delay_samples = 0
        max_delay: int | None = None
        over_5, over_10 = 0, 0

        raw_start = max(start_ts, raw_cutoff)
        if raw_start <= end_ts:
            sql = "SELECT COUNT(delay_seconds) samples,SUM(delay_seconds) sum_delay,MAX(delay_seconds) max_delay,SUM(CASE WHEN delay_seconds>=300 THEN 1 ELSE 0 END) over5,SUM(CASE WHEN delay_seconds>=600 THEN 1 ELSE 0 END) over10 FROM vehicle_observations WHERE observed_at BETWEEN ? AND ? AND delay_seconds IS NOT NULL"
            args: list[object] = [raw_start, end_ts]
            if line:
                sql += " AND line=?"; args.append(line)
            row = (await asyncio.to_thread(self._query, sql, tuple(args)))[0]
            samples = int(row.get("samples") or 0)
            total_samples += samples
            weighted_delay += float(row.get("sum_delay") or 0)
            weighted_delay_samples += samples
            max_delay = int(row["max_delay"]) if row.get("max_delay") is not None else max_delay
            over_5 += int(row.get("over5") or 0); over_10 += int(row.get("over10") or 0)

        aggregate_end = min(end_ts, raw_cutoff - 1)
        if start_ts <= aggregate_end:
            sql = "SELECT SUM(samples) samples,SUM(CASE WHEN avg_delay_seconds IS NOT NULL THEN avg_delay_seconds*samples ELSE 0 END) weighted_delay,SUM(CASE WHEN avg_delay_seconds IS NOT NULL THEN samples ELSE 0 END) delay_samples,MAX(max_delay_seconds) max_delay,SUM(over_5min_samples) over5,SUM(over_10min_samples) over10 FROM vehicle_observations_1m WHERE bucket_ts BETWEEN ? AND ?"
            args = [start_ts, aggregate_end]
            if line:
                sql += " AND line=?"; args.append(line)
            row = (await asyncio.to_thread(self._query, sql, tuple(args)))[0]
            total_samples += int(row.get("samples") or 0)
            weighted_delay += float(row.get("weighted_delay") or 0)
            weighted_delay_samples += int(row.get("delay_samples") or 0)
            if row.get("max_delay") is not None:
                max_delay = max(max_delay or int(row["max_delay"]), int(row["max_delay"]))
            over_5 += int(row.get("over5") or 0); over_10 += int(row.get("over10") or 0)

        return {"samples": total_samples, "delay_samples": weighted_delay_samples, "avg_delay_seconds": round(weighted_delay / weighted_delay_samples, 1) if weighted_delay_samples else None, "max_delay_seconds": max_delay, "over_5min": over_5, "over_10min": over_10}

    async def status(self) -> dict[str, object]:
        if not self.enabled:
            return {"enabled": False}
        def read() -> dict[str, object]:
            with self._connect() as con:
                tables = {table: con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("vehicle_observations", "vehicle_observations_1m", "trip_delay_observations", "alerts_history")}
                version = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                watermark = con.execute("SELECT value FROM meta WHERE key='vehicle_1m_compacted_before'").fetchone()
            return {"enabled": True, "db": str(self.path), "schema_version": version[0] if version else None, "vehicle_1m_compacted_before": int(watermark[0]) if watermark else None, "counts": tables, "size_bytes": self.path.stat().st_size if self.path.exists() else 0, "checked_at": utc_now().isoformat()}
        return await asyncio.to_thread(read)
