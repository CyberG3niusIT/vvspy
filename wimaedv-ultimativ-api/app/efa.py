from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from .utils import efa_coord, utc_now


class EFAClient:
    def __init__(self, settings):
        self.settings = settings
        self.base = settings.efa_base_url.rstrip("/")
        self.last_status: dict[str, object] = {}
        self.client = httpx.AsyncClient(timeout=settings.efa_timeout_seconds, follow_redirects=True, headers={"User-Agent": settings.user_agent, "Accept": "application/json"})

    async def close(self) -> None:
        await self.client.aclose()

    async def _get(self, path: str, params: dict[str, str]) -> dict[str, object]:
        started = time.perf_counter()
        try:
            response = await self.client.get(f"{self.base}/{path}", params=params)
            response.raise_for_status()
            data = response.json()
            self.last_status = {"ok": True, "path": path, "url": str(response.url), "http_status": response.status_code, "fetched_at": utc_now().isoformat(), "duration_ms": round((time.perf_counter() - started) * 1000, 1), "efa_version": data.get("version"), "efa_server": (data.get("serverInfo") or {}).get("serverID"), "error": None}
            return data
        except Exception as exc:
            self.last_status = {"ok": False, "path": path, "fetched_at": utc_now().isoformat(), "duration_ms": round((time.perf_counter() - started) * 1000, 1), "error": f"{type(exc).__name__}: {exc}"}
            raise

    @staticmethod
    def _location(item: dict[str, object]) -> dict[str, object]:
        parent, props = item.get("parent") or {}, item.get("properties") or {}
        return {"id": item.get("id"), "efa_stop_id": props.get("stopId"), "name": item.get("name"), "disassembled_name": item.get("disassembledName"), "type": item.get("type"), "locality": parent.get("name"), "match_quality": item.get("matchQuality"), "is_best": bool(item.get("isBest")), "coord": efa_coord(item.get("coord")), "product_classes": item.get("productClasses") or []}

    async def stop_search(self, query: str, limit: int = 10) -> dict[str, object]:
        data = await self._get("XML_STOPFINDER_REQUEST", {"outputFormat": "rapidJSON", "coordOutputFormat": "WGS84", "language": "de", "locationServerActive": "1", "type_sf": "any", "name_sf": query})
        return {"source": "efa", "server": {"version": data.get("version"), "id": (data.get("serverInfo") or {}).get("serverID")}, "results": [self._location(x) for x in data.get("locations", [])[:limit]]}

    async def resolve(self, value: str) -> dict[str, object]:
        if value.isdigit():
            return {"input": value, "efa_stop_id": value, "resolved_by": "numeric"}
        results = (await self.stop_search(value, 12))["results"]
        if not results:
            raise ValueError(f"Keine EFA-Haltestelle für {value!r}")
        exact = next((x for x in results if str(x.get("id") or "").casefold() == value.casefold()), None)
        pref = self.settings.efa_prefer_country.strip().casefold()
        preferred = [x for x in results if str(x.get("id") or "").casefold().startswith(pref + ":")]
        best = exact or next((x for x in preferred if x.get("is_best")), None) or (preferred[0] if preferred else None) or next((x for x in results if x.get("is_best")), results[0])
        if not best.get("efa_stop_id"):
            raise ValueError(f"EFA-Treffer ohne stopId für {value!r}")
        return {"input": value, "efa_stop_id": best["efa_stop_id"], "id": best.get("id"), "name": best.get("name"), "locality": best.get("locality"), "match_quality": best.get("match_quality"), "resolved_by": "stopfinder", "country_preference": pref}

    @staticmethod
    def _delay(planned: str | None, estimated: str | None) -> int | None:
        if not planned or not estimated:
            return None
        try:
            return int((datetime.fromisoformat(estimated.replace("Z", "+00:00")) - datetime.fromisoformat(planned.replace("Z", "+00:00"))).total_seconds())
        except ValueError:
            return None

    def _point(self, item: dict[str, object], departure: bool) -> dict[str, object]:
        props, parent = item.get("properties") or {}, item.get("parent") or {}
        planned = item.get("departureTimePlanned" if departure else "arrivalTimePlanned") or item.get("departureTimeBaseTimetable" if departure else "arrivalTimeBaseTimetable")
        estimated = item.get("departureTimeEstimated" if departure else "arrivalTimeEstimated")
        return {"id": item.get("id"), "name": item.get("name"), "type": item.get("type"), "parent_id": parent.get("id"), "parent_name": parent.get("name"), "platform": props.get("platform"), "coord": efa_coord(item.get("coord")), "planned": planned, "estimated": estimated, "delay_seconds": self._delay(planned, estimated)}

    def _journey(self, journey: dict[str, object], include_stops: bool) -> dict[str, object]:
        legs = []
        for leg in journey.get("legs", []):
            transportation = leg.get("transportation") or {}
            product, operator, destination = transportation.get("product") or {}, transportation.get("operator") or {}, transportation.get("destination") or {}
            normalized = {"duration_seconds": leg.get("duration"), "distance_m": leg.get("distance"), "origin": self._point(leg.get("origin") or {}, True), "destination": self._point(leg.get("destination") or {}, False), "transport": {"id": transportation.get("id"), "name": transportation.get("name"), "line": transportation.get("disassembledName") or transportation.get("number"), "number": transportation.get("number"), "description": transportation.get("description"), "product": product.get("name"), "product_class": product.get("class"), "operator": operator.get("name"), "destination": destination.get("name")}, "infos": leg.get("infos") or []}
            if include_stops:
                normalized["stops"] = [{"id": s.get("id"), "name": s.get("name"), "platform": (s.get("properties") or {}).get("platform"), "zone": (s.get("properties") or {}).get("zone"), "coord": efa_coord(s.get("coord")), "arrival_planned": s.get("arrivalTimePlanned"), "arrival_estimated": s.get("arrivalTimeEstimated"), "departure_planned": s.get("departureTimePlanned"), "departure_estimated": s.get("departureTimeEstimated")} for s in leg.get("stopSequence", [])]
            legs.append(normalized)
        return {"rating": journey.get("rating"), "interchanges": journey.get("interchanges"), "is_additional": journey.get("isAdditional", False), "legs": legs, "fare": journey.get("fare"), "days_of_service": journey.get("daysOfService")}

    async def journeys(self, origin: str, destination: str, at: datetime, arrive_by: bool = False, limit: int = 5, include_stops: bool = False) -> dict[str, object]:
        resolved_origin, resolved_destination = await self.resolve(origin), await self.resolve(destination)
        local = at.astimezone(ZoneInfo(self.settings.timezone))
        params = {"outputFormat": "rapidJSON", "coordOutputFormat": "WGS84", "language": "de", "locationServerActive": "1", "type_origin": "any", "name_origin": str(resolved_origin["efa_stop_id"]), "type_destination": "any", "name_destination": str(resolved_destination["efa_stop_id"]), "itdDate": local.strftime("%Y%m%d"), "itdTime": local.strftime("%H%M"), "itdTripDateTimeDepArr": "arr" if arrive_by else "dep", "calcNumberOfTrips": str(limit), "useRealtime": "1", "allInterchangesAsLegs": "1"}
        data = await self._get("XML_TRIP_REQUEST2", params)
        return {"source": "efa", "requested_at": local.isoformat(), "arrive_by": arrive_by, "origin": resolved_origin, "destination": resolved_destination, "server": {"version": data.get("version"), "id": (data.get("serverInfo") or {}).get("serverID"), "calc_time_ms": (data.get("serverInfo") or {}).get("calcTime")}, "system_messages": data.get("systemMessages") or [], "journeys": [self._journey(j, include_stops) for j in data.get("journeys", [])[:limit]]}
