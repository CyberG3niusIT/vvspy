from __future__ import annotations

import csv
import io
import os
import sqlite3
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .utils import ROUTE_TYPES, gtfs_time_to_seconds, haversine_m, norm_text, route_mode

SCHEMA_VERSION = "2.0.0"
REQUIRED = {"stops.txt", "routes.txt", "trips.txt", "stop_times.txt", "calendar.txt", "calendar_dates.txt", "feed_info.txt"}


class StaticGTFS:
    def __init__(self, zip_path: Path, db_path: Path, timezone_name: str = "Europe/Berlin", import_shapes: bool = False):
        self.zip_path = Path(zip_path)
        self.db_path = Path(db_path)
        self.timezone_name = timezone_name
        self.import_shapes = import_shapes

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=30000")
        return con

    def _zip_meta(self) -> dict[str, str]:
        if not self.zip_path.exists():
            raise FileNotFoundError(f"GTFS ZIP fehlt: {self.zip_path}")
        with zipfile.ZipFile(self.zip_path) as zf:
            missing = REQUIRED - set(zf.namelist())
            if missing:
                raise RuntimeError(f"Kein vollständiges GTFS Static ZIP; fehlt: {sorted(missing)}")
            with zf.open("feed_info.txt") as fh:
                row = next(csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig")), {})
        return {
            "schema_version": SCHEMA_VERSION,
            "feed_version": row.get("feed_version", ""),
            "feed_start_date": row.get("feed_start_date", ""),
            "feed_end_date": row.get("feed_end_date", ""),
            "zip_size": str(self.zip_path.stat().st_size),
            "import_shapes": "1" if self.import_shapes else "0",
        }

    def ensure_imported(self, force: bool = False) -> dict[str, object]:
        desired = self._zip_meta()
        current: dict[str, str] = {}
        if self.db_path.exists():
            try:
                with self._connect() as con:
                    current = {r["key"]: r["value"] for r in con.execute("SELECT key,value FROM meta")}
            except sqlite3.Error:
                current = {}
        keys = ("schema_version", "feed_version", "feed_start_date", "feed_end_date", "zip_size", "import_shapes")
        if not force and current and all(current.get(k) == desired.get(k) for k in keys):
            return self.stats()
        return self.import_zip(desired)

    def import_zip(self, meta: dict[str, str] | None = None) -> dict[str, object]:
        meta = meta or self._zip_meta()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.db_path.with_suffix(self.db_path.suffix + ".building")
        tmp.unlink(missing_ok=True)
        con = sqlite3.connect(tmp)
        try:
            con.executescript("""
PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=MEMORY; PRAGMA cache_size=-160000;
CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE agencies(agency_id TEXT PRIMARY KEY,agency_name TEXT,agency_url TEXT,agency_timezone TEXT,agency_lang TEXT,agency_phone TEXT);
CREATE TABLE stops(stop_id TEXT PRIMARY KEY,stop_name TEXT,stop_name_norm TEXT,stop_lat REAL,stop_lon REAL,location_type INTEGER,parent_station TEXT,platform_code TEXT);
CREATE TABLE routes(route_id TEXT PRIMARY KEY,agency_id TEXT,route_short_name TEXT,route_long_name TEXT,route_type INTEGER,route_color TEXT,route_text_color TEXT);
CREATE TABLE trips(trip_id TEXT PRIMARY KEY,route_id TEXT,service_id TEXT,shape_id TEXT,trip_headsign TEXT,direction_id INTEGER,block_id TEXT);
CREATE TABLE stop_times(trip_id TEXT,arrival_time TEXT,departure_time TEXT,arrival_secs INTEGER,departure_secs INTEGER,stop_id TEXT,stop_sequence INTEGER,stop_headsign TEXT,pickup_type INTEGER,drop_off_type INTEGER,shape_dist_traveled REAL);
CREATE TABLE calendar(service_id TEXT PRIMARY KEY,monday INTEGER,tuesday INTEGER,wednesday INTEGER,thursday INTEGER,friday INTEGER,saturday INTEGER,sunday INTEGER,start_date TEXT,end_date TEXT);
CREATE TABLE calendar_dates(service_id TEXT,date TEXT,exception_type INTEGER,PRIMARY KEY(service_id,date));
CREATE TABLE feed_info(feed_publisher_name TEXT,feed_publisher_url TEXT,feed_lang TEXT,feed_start_date TEXT,feed_end_date TEXT,feed_version TEXT);
CREATE TABLE shapes(shape_id TEXT,shape_pt_lat REAL,shape_pt_lon REAL,shape_pt_sequence INTEGER,shape_dist_traveled REAL);
""")
            counts: dict[str, int] = {}
            with zipfile.ZipFile(self.zip_path) as zf:
                counts["agencies"] = self._load_simple(con, zf, "agency.txt", "agencies", ["agency_id", "agency_name", "agency_url", "agency_timezone", "agency_lang", "agency_phone"], set()) if "agency.txt" in zf.namelist() else 0
                counts["stops"] = self._load_stops(con, zf)
                counts["routes"] = self._load_simple(con, zf, "routes.txt", "routes", ["route_id", "agency_id", "route_short_name", "route_long_name", "route_type", "route_color", "route_text_color"], {"route_type"})
                counts["trips"] = self._load_simple(con, zf, "trips.txt", "trips", ["trip_id", "route_id", "service_id", "shape_id", "trip_headsign", "direction_id", "block_id"], {"direction_id"})
                counts["stop_times"] = self._load_stop_times(con, zf)
                counts["calendar"] = self._load_simple(con, zf, "calendar.txt", "calendar", ["service_id", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "start_date", "end_date"], {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"})
                counts["calendar_dates"] = self._load_simple(con, zf, "calendar_dates.txt", "calendar_dates", ["service_id", "date", "exception_type"], {"exception_type"})
                counts["feed_info"] = self._load_simple(con, zf, "feed_info.txt", "feed_info", ["feed_publisher_name", "feed_publisher_url", "feed_lang", "feed_start_date", "feed_end_date", "feed_version"], set())
                counts["shapes"] = self._load_shapes(con, zf) if self.import_shapes and "shapes.txt" in zf.namelist() else 0
            con.executescript("""
CREATE INDEX idx_stops_name ON stops(stop_name_norm); CREATE INDEX idx_stops_parent ON stops(parent_station);
CREATE INDEX idx_routes_short ON routes(route_short_name); CREATE INDEX idx_trips_route ON trips(route_id); CREATE INDEX idx_trips_service ON trips(service_id);
CREATE INDEX idx_stop_times_stop_dep ON stop_times(stop_id,departure_secs); CREATE INDEX idx_stop_times_trip_seq ON stop_times(trip_id,stop_sequence);
CREATE INDEX idx_calendar_dates_date ON calendar_dates(date,exception_type); CREATE INDEX idx_shapes_id_seq ON shapes(shape_id,shape_pt_sequence);
""")
            all_meta = {**meta, "imported_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"), **{f"count_{k}": str(v) for k, v in counts.items()}}
            con.executemany("INSERT INTO meta(key,value) VALUES (?,?)", all_meta.items())
            con.commit()
            con.execute("ANALYZE")
            con.commit()
        finally:
            con.close()
        os.replace(tmp, self.db_path)
        return self.stats()

    @staticmethod
    def _reader(zf: zipfile.ZipFile, name: str) -> csv.DictReader:
        return csv.DictReader(io.TextIOWrapper(zf.open(name), encoding="utf-8-sig", newline=""))

    def _load_simple(self, con: sqlite3.Connection, zf: zipfile.ZipFile, filename: str, table: str, cols: list[str], ints: set[str]) -> int:
        sql = f"INSERT INTO {table}({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})"
        batch: list[list[object]] = []
        count = 0
        for row in self._reader(zf, filename):
            vals: list[object] = []
            for col in cols:
                value: object = row.get(col, "")
                if col in ints:
                    value = int(value) if value not in ("", None) else None
                vals.append(value)
            batch.append(vals)
            count += 1
            if len(batch) >= 20_000:
                con.executemany(sql, batch)
                batch.clear()
        if batch:
            con.executemany(sql, batch)
        con.commit()
        return count

    def _load_stops(self, con: sqlite3.Connection, zf: zipfile.ZipFile) -> int:
        batch = []
        count = 0
        for row in self._reader(zf, "stops.txt"):
            batch.append((row.get("stop_id", ""), row.get("stop_name", ""), norm_text(row.get("stop_name", "")), float(row["stop_lat"]) if row.get("stop_lat") else None, float(row["stop_lon"]) if row.get("stop_lon") else None, int(row["location_type"]) if row.get("location_type") else 0, row.get("parent_station", ""), row.get("platform_code", "")))
            count += 1
            if len(batch) >= 20_000:
                con.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?,?,?)", batch)
                batch.clear()
        if batch:
            con.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?,?,?)", batch)
        con.commit()
        return count

    def _load_stop_times(self, con: sqlite3.Connection, zf: zipfile.ZipFile) -> int:
        batch = []
        count = 0
        for row in self._reader(zf, "stop_times.txt"):
            arrival = row.get("arrival_time", "")
            departure = row.get("departure_time", "") or arrival
            batch.append((row.get("trip_id", ""), arrival, departure, gtfs_time_to_seconds(arrival), gtfs_time_to_seconds(departure), row.get("stop_id", ""), int(row["stop_sequence"]) if row.get("stop_sequence") else None, row.get("stop_headsign", ""), int(row["pickup_type"]) if row.get("pickup_type") else 0, int(row["drop_off_type"]) if row.get("drop_off_type") else 0, float(row["shape_dist_traveled"]) if row.get("shape_dist_traveled") else None))
            count += 1
            if len(batch) >= 50_000:
                con.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?,?,?,?)", batch)
                batch.clear()
        if batch:
            con.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?,?,?,?)", batch)
        con.commit()
        return count

    def _load_shapes(self, con: sqlite3.Connection, zf: zipfile.ZipFile) -> int:
        batch = []
        count = 0
        for row in self._reader(zf, "shapes.txt"):
            batch.append((row.get("shape_id", ""), float(row["shape_pt_lat"]), float(row["shape_pt_lon"]), int(row["shape_pt_sequence"]), float(row["shape_dist_traveled"]) if row.get("shape_dist_traveled") else None))
            count += 1
            if len(batch) >= 50_000:
                con.executemany("INSERT INTO shapes VALUES (?,?,?,?,?)", batch)
                batch.clear()
        if batch:
            con.executemany("INSERT INTO shapes VALUES (?,?,?,?,?)", batch)
        con.commit()
        return count

    def stats(self) -> dict[str, object]:
        with self._connect() as con:
            meta = {r["key"]: r["value"] for r in con.execute("SELECT key,value FROM meta")}
        today = datetime.now(ZoneInfo(self.timezone_name)).strftime("%Y%m%d")
        start, end = meta.get("feed_start_date", ""), meta.get("feed_end_date", "")
        return {"ready": True, "db": str(self.db_path), "schema_version": meta.get("schema_version"), "feed_version": meta.get("feed_version"), "feed_start_date": start, "feed_end_date": end, "feed_valid_now": bool(start and end and start <= today <= end), "imported_at": meta.get("imported_at"), "counts": {k[6:]: int(v) for k, v in meta.items() if k.startswith("count_")}}

    @staticmethod
    def _stop_dict(row: sqlite3.Row | dict[str, object]) -> dict[str, object]:
        out = dict(row)
        out.pop("stop_name_norm", None)
        out["location_type_name"] = "station" if out.get("location_type") == 1 else "platform_or_stop"
        return out

    def search_stops(self, query: str, limit: int = 20) -> list[dict[str, object]]:
        nq, like, starts = norm_text(query), f"%{norm_text(query)}%", f"{norm_text(query)}%"
        with self._connect() as con:
            rows = con.execute("""SELECT s.* FROM stops s WHERE s.stop_id=? OR s.stop_name_norm LIKE ? OR EXISTS (SELECT 1 FROM stops c WHERE c.parent_station=s.stop_id AND c.stop_name_norm LIKE ?) ORDER BY CASE WHEN s.stop_id=? THEN 0 WHEN s.location_type=1 AND EXISTS (SELECT 1 FROM stops c2 WHERE c2.parent_station=s.stop_id AND c2.stop_name_norm LIKE ?) THEN 1 WHEN s.stop_name_norm=? THEN 2 WHEN s.stop_name_norm LIKE ? THEN 3 ELSE 4 END, CASE WHEN s.location_type=1 THEN 0 ELSE 1 END, s.stop_name,s.platform_code LIMIT ?""", (query, like, like, query, like, nq, starts, limit)).fetchall()
        return [self._stop_dict(row) for row in rows]

    def get_stop(self, stop_id: str, include_children: bool = False) -> dict[str, object] | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM stops WHERE stop_id=?", (stop_id,)).fetchone()
            if not row:
                return None
            out = self._stop_dict(row)
            if include_children:
                out["children"] = [self._stop_dict(r) for r in con.execute("SELECT * FROM stops WHERE parent_station=? ORDER BY platform_code,stop_id", (stop_id,))]
            return out

    def nearby_stops(self, lat: float, lon: float, radius_m: int = 1000, limit: int = 30, stations_only: bool = True) -> list[dict[str, object]]:
        dlat = radius_m / 111_320.0
        import math
        dlon = radius_m / (111_320.0 * max(0.2, math.cos(math.radians(lat))))
        sql = "SELECT * FROM stops WHERE stop_lat BETWEEN ? AND ? AND stop_lon BETWEEN ? AND ?"
        args: list[object] = [lat - dlat, lat + dlat, lon - dlon, lon + dlon]
        if stations_only:
            sql += " AND location_type=1"
        with self._connect() as con:
            rows = con.execute(sql, args).fetchall()
        out = []
        for row in rows:
            item = self._stop_dict(row)
            distance = haversine_m(lat, lon, float(item["stop_lat"]), float(item["stop_lon"]))
            if distance <= radius_m:
                item["distance_m"] = round(distance, 1)
                out.append(item)
        out.sort(key=lambda x: float(x["distance_m"]))
        return out[:limit]

    @staticmethod
    def _route_dict(row: sqlite3.Row | dict[str, object]) -> dict[str, object]:
        out = dict(row)
        rt = int(out["route_type"]) if out.get("route_type") is not None else None
        out["route_type_name"] = ROUTE_TYPES.get(rt, f"GTFS-{rt}")
        out["mode"] = route_mode(rt)
        return out

    def list_agencies(self) -> list[dict[str, object]]:
        with self._connect() as con:
            return [dict(r) for r in con.execute("SELECT * FROM agencies ORDER BY agency_name")]

    def list_lines(self, query: str | None = None, limit: int = 500) -> list[dict[str, object]]:
        sql = "SELECT route_short_name,route_type,COUNT(*) route_count FROM routes WHERE route_short_name<>''"
        args: list[object] = []
        if query:
            sql += " AND route_short_name LIKE ?"
            args.append(f"%{query}%")
        sql += " GROUP BY route_short_name,route_type ORDER BY route_short_name LIMIT ?"
        args.append(limit)
        with self._connect() as con:
            return [self._route_dict(r) for r in con.execute(sql, args)]

    def list_routes(self, line: str | None = None, route_type: int | None = None, limit: int = 500) -> list[dict[str, object]]:
        sql, args = "SELECT * FROM routes WHERE 1=1", []
        if line:
            sql += " AND route_short_name=?"
            args.append(line)
        if route_type is not None:
            sql += " AND route_type=?"
            args.append(route_type)
        sql += " ORDER BY route_short_name,route_long_name LIMIT ?"
        args.append(limit)
        with self._connect() as con:
            return [self._route_dict(r) for r in con.execute(sql, args)]

    def get_trip(self, trip_id: str, include_stops: bool = False) -> dict[str, object] | None:
        with self._connect() as con:
            row = con.execute("SELECT t.*,r.route_short_name,r.route_long_name,r.route_type FROM trips t LEFT JOIN routes r ON r.route_id=t.route_id WHERE t.trip_id=?", (trip_id,)).fetchone()
            if not row:
                return None
            out = self._route_dict(row)
            if include_stops:
                out["stops"] = [dict(r) for r in con.execute("SELECT st.*,s.stop_name,s.platform_code,s.stop_lat,s.stop_lon FROM stop_times st LEFT JOIN stops s ON s.stop_id=st.stop_id WHERE st.trip_id=? ORDER BY st.stop_sequence", (trip_id,))]
            return out

    def trip_route_map(self, trip_ids: list[str]) -> dict[str, dict[str, object]]:
        ids = sorted({x for x in trip_ids if x})
        out: dict[str, dict[str, object]] = {}
        if not ids:
            return out
        with self._connect() as con:
            for start in range(0, len(ids), 800):
                chunk = ids[start:start + 800]
                placeholders = ",".join("?" for _ in chunk)
                rows = con.execute(f"SELECT t.trip_id,t.route_id,t.service_id,t.shape_id,t.trip_headsign,t.direction_id,r.route_short_name,r.route_long_name,r.route_type,r.route_color,r.route_text_color FROM trips t LEFT JOIN routes r ON r.route_id=t.route_id WHERE t.trip_id IN ({placeholders})", chunk)
                for row in rows:
                    item = self._route_dict(row)
                    out[str(item["trip_id"])] = item
        return out

    def get_shape(self, shape_id: str) -> list[dict[str, object]]:
        with self._connect() as con:
            return [dict(r) for r in con.execute("SELECT * FROM shapes WHERE shape_id=? ORDER BY shape_pt_sequence", (shape_id,))]

    def active_services(self, date_obj) -> set[str]:
        ds = date_obj.strftime("%Y%m%d")
        weekday = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"][date_obj.weekday()]
        with self._connect() as con:
            active = {r["service_id"] for r in con.execute(f"SELECT service_id FROM calendar WHERE start_date<=? AND end_date>=? AND {weekday}=1", (ds, ds))}
            for row in con.execute("SELECT service_id,exception_type FROM calendar_dates WHERE date=?", (ds,)):
                if row["exception_type"] == 1:
                    active.add(row["service_id"])
                elif row["exception_type"] == 2:
                    active.discard(row["service_id"])
        return active

    def _target_stop_ids(self, con: sqlite3.Connection, stop_id: str, station_scope: bool) -> list[str]:
        ids = [stop_id]
        if station_scope:
            row = con.execute("SELECT location_type,parent_station FROM stops WHERE stop_id=?", (stop_id,)).fetchone()
            if row and row["location_type"] == 1:
                ids += [r["stop_id"] for r in con.execute("SELECT stop_id FROM stops WHERE parent_station=?", (stop_id,))]
            elif row and row["parent_station"]:
                parent = row["parent_station"]
                ids += [parent] + [r["stop_id"] for r in con.execute("SELECT stop_id FROM stops WHERE parent_station=?", (parent,))]
        return sorted(set(ids))

    def scheduled_departures(self, stop_id: str, when: datetime, limit: int = 30, horizon_minutes: int = 180, station_scope: bool = True) -> list[dict[str, object]]:
        tz = ZoneInfo(self.timezone_name)
        when, end = when.astimezone(tz), when.astimezone(tz) + timedelta(minutes=horizon_minutes)
        with self._connect() as con:
            target_ids = self._target_stop_ids(con, stop_id, station_scope)
        service_dates = [when.date() - timedelta(days=1)]
        cursor = when.date()
        while cursor <= end.date():
            if cursor not in service_dates:
                service_dates.append(cursor)
            cursor += timedelta(days=1)
        all_rows: list[dict[str, object]] = []
        for service_date in service_dates:
            active = self.active_services(service_date)
            if not active:
                continue
            midnight = datetime.combine(service_date, datetime.min.time(), tzinfo=tz)
            low, high = max(0, int((when - midnight).total_seconds())), int((end - midnight).total_seconds())
            if high < 0:
                continue
            with self._connect() as con:
                con.execute("CREATE TEMP TABLE act(service_id TEXT PRIMARY KEY)")
                con.executemany("INSERT OR IGNORE INTO act VALUES (?)", [(x,) for x in active])
                con.execute("CREATE TEMP TABLE tgt(stop_id TEXT PRIMARY KEY)")
                con.executemany("INSERT OR IGNORE INTO tgt VALUES (?)", [(x,) for x in target_ids])
                rows = con.execute("""SELECT st.trip_id,st.stop_id,st.stop_sequence,st.arrival_time,st.departure_time,st.arrival_secs,st.departure_secs,s.stop_name,s.platform_code,t.route_id,t.service_id,t.trip_headsign,r.route_short_name,r.route_long_name,r.route_type FROM stop_times st JOIN tgt x ON x.stop_id=st.stop_id JOIN trips t ON t.trip_id=st.trip_id JOIN act a ON a.service_id=t.service_id LEFT JOIN stops s ON s.stop_id=st.stop_id LEFT JOIN routes r ON r.route_id=t.route_id WHERE st.departure_secs BETWEEN ? AND ? AND st.pickup_type<>1 ORDER BY st.departure_secs LIMIT ?""", (low, high, max(limit * 8, 160))).fetchall()
                for row in rows:
                    item = self._route_dict(row)
                    dep = midnight + timedelta(seconds=int(item["departure_secs"]))
                    if when <= dep <= end:
                        item["planned_departure"] = dep.isoformat()
                        all_rows.append(item)
        all_rows.sort(key=lambda x: str(x["planned_departure"]))
        return all_rows[:limit]
