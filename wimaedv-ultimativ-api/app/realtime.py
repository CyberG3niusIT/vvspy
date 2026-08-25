from __future__ import annotations

import asyncio
import time
from collections import Counter
from typing import Any

import httpx
from google.transit import gtfs_realtime_pb2

from .eventbus import EventBus
from .history import HistoryStore
from .static_gtfs import StaticGTFS
from .utils import epoch_to_iso, protobuf_has, translated_text, utc_now


def _enum_name(enum_type: Any, value: int) -> str:
    try:
        return str(enum_type.Name(value))
    except (ValueError, AttributeError):
        return f"UNKNOWN_{value}"


class RealtimeManager:
    def __init__(self, settings, static: StaticGTFS, history: HistoryStore, bus: EventBus):
        self.settings, self.static, self.history, self.bus = settings, static, history, bus
        self.client = httpx.AsyncClient(timeout=settings.http_timeout_seconds, follow_redirects=True, headers={"User-Agent": settings.user_agent})
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._due: dict[str, float] = {}
        self.vehicles_by_entity: dict[str, dict[str, object]] = {}
        self.vehicles_by_id: dict[str, dict[str, object]] = {}
        self.trip_updates: dict[str, dict[str, object]] = {}
        self.alerts: dict[str, dict[str, object]] = {}
        self.status: dict[str, dict[str, object]] = {}
        self.sources = {"vehicles": (settings.rt_vehicle_url, settings.rt_vehicle_interval), "trip_updates": (settings.rt_tripupdates_url, settings.rt_tripupdates_interval), "alerts": (settings.rt_alerts_url, settings.rt_alerts_interval)}

    async def start(self) -> None:
        if not self.settings.rt_enabled:
            return
        self._stop.clear()
        await asyncio.gather(*(self.fetch(kind, url) for kind, (url, _) in self.sources.items()), return_exceptions=True)
        now = time.monotonic()
        self._due = {kind: now + max(5, interval) for kind, (_, interval) in self.sources.items()}
        self._task = asyncio.create_task(self._loop(), name="vvs-gtfsrt")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self.client.aclose()

    async def _loop(self) -> None:
        while not self._stop.is_set():
            now = time.monotonic()
            jobs = []
            for kind, (url, interval) in self.sources.items():
                if now >= self._due.get(kind, 0):
                    self._due[kind] = now + max(5, interval)
                    jobs.append(self.fetch(kind, url))
            if jobs:
                await asyncio.gather(*jobs, return_exceptions=True)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=1.0)
            except TimeoutError:
                pass

    async def fetch(self, kind: str, url: str) -> None:
        started = time.perf_counter()
        try:
            response = await self.client.get(url)
            response.raise_for_status()
            parsed = await self.ingest_bytes(kind, response.content)
            self.status.setdefault(kind, {}).update({"ok": True, "url": str(response.url), "http_status": response.status_code, "bytes": len(response.content), "content_type": response.headers.get("content-type"), "server": response.headers.get("server"), "fetched_at": utc_now().isoformat(), "duration_ms": round((time.perf_counter() - started) * 1000, 1), "error": None, **parsed})
        except Exception as exc:
            previous = self.status.get(kind, {})
            self.status[kind] = {"ok": False, "url": url, "fetched_at": utc_now().isoformat(), "duration_ms": round((time.perf_counter() - started) * 1000, 1), "error": f"{type(exc).__name__}: {exc}", "feed_timestamp": previous.get("feed_timestamp"), "normalized_count": previous.get("normalized_count")}

    async def ingest_bytes(self, kind: str, data: bytes) -> dict[str, object]:
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.ParseFromString(data)
        feed_timestamp = int(feed.header.timestamp) if feed.header.timestamp else None
        header = {"gtfs_realtime_version": feed.header.gtfs_realtime_version, "incrementality": int(feed.header.incrementality), "feed_timestamp": feed_timestamp, "feed_timestamp_iso": epoch_to_iso(feed_timestamp), "raw_entities": len(feed.entity)}
        if kind == "vehicles":
            old = self.vehicles_by_entity
            extra = self._parse_vehicles(feed)
            enriched = self.enriched_vehicles()
            await self.history.record_vehicle_snapshot(enriched, self.static.trip_route_map([str((v.get("trip") or {}).get("trip_id") or "") for v in enriched]), self.trip_updates, feed_timestamp)
            old_keys, new_keys = set(old), set(self.vehicles_by_entity)
            upserts = []
            for item in enriched:
                key = str(item.get("entity_id") or item.get("vehicle_id") or "")
                if not key:
                    continue
                previous = old.get(key)
                if previous is None or self._vehicle_fingerprint(previous) != self._vehicle_fingerprint(item):
                    upserts.append(item)
            self.bus.publish({"type": "vehicles", "feed_timestamp": feed_timestamp, "upserts": upserts, "removed": sorted(old_keys - new_keys)})
        elif kind == "trip_updates":
            extra = self._parse_trip_updates(feed)
            await self.history.record_trip_updates(self.trip_updates, feed_timestamp)
            self.bus.publish({"type": "trip_updates", "feed_timestamp": feed_timestamp, "count": len(self.trip_updates)})
        elif kind == "alerts":
            extra = self._parse_alerts(feed)
            await self.history.record_alerts(self.alerts)
            self.bus.publish({"type": "alerts", "feed_timestamp": feed_timestamp, "alerts": list(self.alerts.values())})
        else:
            raise ValueError(f"Unbekannter Feedtyp: {kind}")
        header.update(extra)
        self.status.setdefault(kind, {}).update(header)
        return header

    @staticmethod
    def _vehicle_fingerprint(item: dict[str, object]) -> tuple[object, ...]:
        position = item.get("position") or {}
        trip = item.get("trip") or {}
        return (trip.get("trip_id"), position.get("lat"), position.get("lon"), item.get("current_stop_sequence"), item.get("stop_id"), item.get("timestamp"))

    def _trip_descriptor(self, trip) -> dict[str, object]:
        return {"trip_id": trip.trip_id or None, "route_id": trip.route_id or None, "direction_id": int(trip.direction_id) if protobuf_has(trip, "direction_id") else None, "start_time": trip.start_time or None, "start_date": trip.start_date or None, "schedule_relationship": _enum_name(gtfs_realtime_pb2.TripDescriptor.ScheduleRelationship, int(trip.schedule_relationship))}

    def _parse_vehicles(self, feed) -> dict[str, object]:
        counts = Counter(entity.id for entity in feed.entity if entity.id)
        by_entity: dict[str, dict[str, object]] = {}
        for entity in feed.entity:
            if not entity.HasField("vehicle"):
                continue
            value, position, descriptor = entity.vehicle, entity.vehicle.position, entity.vehicle.vehicle
            item = {"entity_id": entity.id or None, "is_deleted": bool(entity.is_deleted), "trip": self._trip_descriptor(value.trip), "vehicle_id": descriptor.id or None, "vehicle_label": descriptor.label or None, "license_plate": descriptor.license_plate or None, "position": {"lat": float(position.latitude), "lon": float(position.longitude), "bearing": float(position.bearing) if protobuf_has(position, "bearing") else None, "speed_mps": float(position.speed) if protobuf_has(position, "speed") else None}, "current_stop_sequence": int(value.current_stop_sequence) if value.current_stop_sequence else None, "stop_id": value.stop_id or None, "current_status": _enum_name(gtfs_realtime_pb2.VehiclePosition.VehicleStopStatus, int(value.current_status)), "timestamp": int(value.timestamp) if value.timestamp else None, "timestamp_iso": epoch_to_iso(value.timestamp) if value.timestamp else None, "occupancy_status": _enum_name(gtfs_realtime_pb2.VehiclePosition.OccupancyStatus, int(value.occupancy_status)) if protobuf_has(value, "occupancy_status") else None}
            key = entity.id or str(item["vehicle_id"] or item["trip"].get("trip_id") or f"anon:{len(by_entity)}")
            old = by_entity.get(key)
            if old is None or int(item.get("timestamp") or 0) >= int(old.get("timestamp") or 0):
                by_entity[key] = item
        by_id: dict[str, dict[str, object]] = {}
        for item in by_entity.values():
            key = str(item.get("vehicle_id") or item.get("entity_id") or "")
            if not key:
                continue
            old = by_id.get(key)
            if old is None or int(item.get("timestamp") or 0) >= int(old.get("timestamp") or 0):
                by_id[key] = item
        self.vehicles_by_entity, self.vehicles_by_id = by_entity, by_id
        return {"unique_entity_ids": len(counts), "duplicate_entity_ids": sum(1 for n in counts.values() if n > 1), "normalized_count": len(by_entity), "unique_vehicle_ids": len(by_id)}

    @staticmethod
    def _event(event) -> dict[str, object]:
        return {"delay": int(event.delay) if protobuf_has(event, "delay") else None, "time": int(event.time) if protobuf_has(event, "time") else None, "time_iso": epoch_to_iso(event.time) if protobuf_has(event, "time") else None, "uncertainty": int(event.uncertainty) if protobuf_has(event, "uncertainty") else None}

    def _parse_trip_updates(self, feed) -> dict[str, object]:
        by_trip: dict[str, dict[str, object]] = {}
        for entity in feed.entity:
            if not entity.HasField("trip_update"):
                continue
            update = entity.trip_update
            stops = [{"stop_sequence": int(s.stop_sequence) if s.stop_sequence else None, "stop_id": s.stop_id or None, "arrival": self._event(s.arrival) if protobuf_has(s, "arrival") else None, "departure": self._event(s.departure) if protobuf_has(s, "departure") else None, "schedule_relationship": _enum_name(gtfs_realtime_pb2.TripUpdate.StopTimeUpdate.ScheduleRelationship, int(s.schedule_relationship))} for s in update.stop_time_update]
            item = {"entity_id": entity.id or None, "trip": self._trip_descriptor(update.trip), "vehicle_id": update.vehicle.id or None, "timestamp": int(update.timestamp) if update.timestamp else None, "timestamp_iso": epoch_to_iso(update.timestamp) if update.timestamp else None, "delay": int(update.delay) if protobuf_has(update, "delay") else None, "stops": stops}
            key = str(item["trip"].get("trip_id") or entity.id or "")
            if key:
                old = by_trip.get(key)
                if old is None or int(item.get("timestamp") or 0) >= int(old.get("timestamp") or 0):
                    by_trip[key] = item
        self.trip_updates = by_trip
        return {"normalized_count": len(by_trip)}

    def _parse_alerts(self, feed) -> dict[str, object]:
        out: dict[str, dict[str, object]] = {}
        for entity in feed.entity:
            if not entity.HasField("alert"):
                continue
            alert = entity.alert
            periods = [{"start": int(p.start) if protobuf_has(p, "start") else None, "start_iso": epoch_to_iso(p.start) if protobuf_has(p, "start") else None, "end": int(p.end) if protobuf_has(p, "end") else None, "end_iso": epoch_to_iso(p.end) if protobuf_has(p, "end") else None} for p in alert.active_period]
            informed = [{"agency_id": x.agency_id or None, "route_id": x.route_id or None, "route_type": int(x.route_type) if protobuf_has(x, "route_type") else None, "trip_id": x.trip.trip_id if protobuf_has(x, "trip") and x.trip.trip_id else None, "stop_id": x.stop_id or None} for x in alert.informed_entity]
            out[entity.id or f"alert:{len(out)}"] = {"entity_id": entity.id or None, "active_periods": periods, "informed_entities": informed, "cause": _enum_name(gtfs_realtime_pb2.Alert.Cause, int(alert.cause)), "effect": _enum_name(gtfs_realtime_pb2.Alert.Effect, int(alert.effect)), "url": translated_text(alert.url), "header": translated_text(alert.header_text), "description": translated_text(alert.description_text)}
        self.alerts = out
        return {"normalized_count": len(out)}

    def enriched_vehicles(self) -> list[dict[str, object]]:
        items = [dict(v) for v in self.vehicles_by_entity.values()]
        mapping = self.static.trip_route_map([str((v.get("trip") or {}).get("trip_id") or "") for v in items])
        now = time.time()
        for item in items:
            trip_id = str((item.get("trip") or {}).get("trip_id") or "")
            route = mapping.get(trip_id, {})
            item["route"] = route or None
            item["line"] = route.get("route_short_name")
            item["mode"] = route.get("mode")
            timestamp = item.get("timestamp")
            item["age_seconds"] = max(0, int(now - int(timestamp))) if timestamp else None
            item["stale"] = item["age_seconds"] is None or int(item["age_seconds"]) > self.settings.rt_stale_seconds
            update = self.trip_updates.get(trip_id)
            item["delay_seconds"] = HistoryStore._delay_for_vehicle(item, update)
        return items

    def snapshot_counts(self) -> dict[str, int]:
        return {"vehicles": len(self.vehicles_by_entity), "vehicle_ids": len(self.vehicles_by_id), "trip_updates": len(self.trip_updates), "alerts": len(self.alerts)}
