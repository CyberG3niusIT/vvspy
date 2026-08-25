from __future__ import annotations

import math
from datetime import datetime, timedelta

from .efa import EFAClient
from .realtime import RealtimeManager
from .static_gtfs import StaticGTFS


class TransitService:
    def __init__(self, static: StaticGTFS, realtime: RealtimeManager, efa: EFAClient, timezone_name: str):
        self.static, self.realtime, self.efa, self.timezone_name = static, realtime, efa, timezone_name

    def board(self, stop_id: str, at: datetime, limit: int = 20, horizon_minutes: int = 180) -> dict[str, object]:
        stop = self.static.get_stop(stop_id, False)
        if not stop:
            raise KeyError(stop_id)
        rows = self.static.scheduled_departures(stop_id, at, limit, horizon_minutes, True)
        for item in rows:
            update = self.realtime.trip_updates.get(str(item["trip_id"]))
            delay = None
            estimated = None
            relationship = None
            if update:
                candidate = next((s for s in update.get("stops", []) if s.get("stop_sequence") == item.get("stop_sequence") or s.get("stop_id") == item.get("stop_id")), None)
                if candidate:
                    event = candidate.get("departure") or candidate.get("arrival") or {}
                    delay = event.get("delay")
                    estimated = event.get("time_iso")
                    relationship = candidate.get("schedule_relationship")
                if delay is None:
                    delay = update.get("delay")
                trip_rel = (update.get("trip") or {}).get("schedule_relationship")
            else:
                trip_rel = None
            planned = datetime.fromisoformat(str(item["planned_departure"]))
            if estimated is None and delay is not None:
                estimated = (planned + timedelta(seconds=int(delay))).isoformat()
            effective = datetime.fromisoformat(str(estimated).replace("Z", "+00:00")) if estimated else planned
            local_effective = effective.astimezone(at.tzinfo)
            item["estimated_departure"] = local_effective.isoformat() if estimated else None
            item["delay_seconds"] = int(delay) if delay is not None else None
            item["delay_minutes"] = round(int(delay) / 60, 1) if delay is not None else None
            item["minutes_until"] = max(0, math.ceil((local_effective - at).total_seconds() / 60))
            item["realtime"] = bool(update)
            item["stop_schedule_relationship"] = relationship
            item["trip_schedule_relationship"] = trip_rel
            item["canceled"] = trip_rel == "CANCELED" or relationship == "SKIPPED"
            if item["canceled"]:
                item["status_text"] = "fällt aus"
            elif delay is None:
                item["status_text"] = "keine Echtzeitdaten"
            elif int(delay) < -30:
                item["status_text"] = f"{round(int(delay) / 60)} min"
            elif int(delay) <= 30:
                item["status_text"] = "pünktlich"
            else:
                item["status_text"] = f"+{max(1, round(int(delay) / 60))} min"
        return {"stop": stop, "at": at.isoformat(), "departures": rows}

    def live_vehicles(self, line: str | None = None, mode: str | None = None, include_stale: bool = True, limit: int = 5000) -> list[dict[str, object]]:
        out = []
        for item in self.realtime.enriched_vehicles():
            if line and item.get("line") != line:
                continue
            if mode and str(item.get("mode") or "").casefold() != mode.casefold():
                continue
            if not include_stale and item.get("stale"):
                continue
            out.append(item)
            if len(out) >= limit:
                break
        return out

    @staticmethod
    def _departure_speech(dep: dict[str, object]) -> str:
        line = dep.get("route_short_name") or "unbekannte Linie"
        destination = dep.get("trip_headsign") or "unbekanntes Ziel"
        minutes = dep.get("minutes_until")
        platform = dep.get("platform_code")
        if dep.get("canceled"):
            return f"Die Fahrt der Linie {line} Richtung {destination} fällt aus."
        if minutes == 0:
            when = "jetzt"
        elif minutes == 1:
            when = "in einer Minute"
        else:
            when = f"in {minutes} Minuten"
        delay = dep.get("delay_seconds")
        if delay is None:
            punctuality = "Für diese Fahrt liegen keine Echtzeitdaten vor."
        elif int(delay) < -30:
            punctuality = f"Sie ist aktuell ungefähr {max(1, round(abs(int(delay)) / 60))} Minuten früher."
        elif int(delay) <= 30:
            punctuality = "Sie ist aktuell pünktlich."
        else:
            punctuality = f"Sie hat aktuell ungefähr {max(1, round(int(delay) / 60))} Minuten Verspätung."
        platform_text = f" Abfahrt von Gleis oder Steig {platform}." if platform else ""
        return f"Die nächste Fahrt der Linie {line} Richtung {destination} fährt {when}.{platform_text} {punctuality}"

    def ha_next_departure(self, stop_id: str, at: datetime) -> dict[str, object]:
        board = self.board(stop_id, at, limit=8, horizon_minutes=180)
        departures = [d for d in board["departures"] if not d.get("canceled")]
        if not departures:
            return {"state": "none", "available": False, "speech": "In den nächsten drei Stunden finde ich keine fahrende Verbindung.", "stop": board["stop"]}
        dep = departures[0]
        return {"state": f"{dep['minutes_until']} min", "available": True, "speech": self._departure_speech(dep), "line": dep.get("route_short_name"), "destination": dep.get("trip_headsign"), "platform": dep.get("platform_code"), "planned": dep.get("planned_departure"), "estimated": dep.get("estimated_departure"), "delay_seconds": dep.get("delay_seconds"), "minutes_until": dep.get("minutes_until"), "stop": board["stop"]}

    def ha_line_status(self, line: str) -> dict[str, object]:
        vehicles = self.live_vehicles(line=line, include_stale=False)
        delays = [int(v["delay_seconds"]) for v in vehicles if v.get("delay_seconds") is not None]
        max_delay = max(delays) if delays else None
        avg_delay = round(sum(delays) / len(delays)) if delays else None
        if not vehicles:
            speech = f"Für die Linie {line} sehe ich aktuell kein frisches Fahrzeug im Live-Feed."
            state = "unknown"
        elif max_delay is not None and max_delay >= 300:
            speech = f"Auf der Linie {line} sehe ich aktuell {len(vehicles)} Fahrzeuge. Die höchste beobachtete Verspätung liegt bei ungefähr {round(max_delay / 60)} Minuten."
            state = "delayed"
        else:
            speech = f"Auf der Linie {line} sehe ich aktuell {len(vehicles)} Fahrzeuge ohne größere beobachtete Verspätung."
            state = "ok"
        return {"state": state, "line": line, "vehicle_count": len(vehicles), "avg_delay_seconds": avg_delay, "max_delay_seconds": max_delay, "speech": speech}

    async def ha_commute(self, origin: str, destination: str, at: datetime, limit: int = 3) -> dict[str, object]:
        result = await self.efa.journeys(origin, destination, at, False, limit, False)
        journeys = result.get("journeys", [])
        if not journeys:
            return {"state": "none", "available": False, "speech": "Ich finde aktuell keine passende Verbindung.", "journeys": []}
        first = journeys[0]
        transit_legs = [leg for leg in first.get("legs", []) if (leg.get("transport") or {}).get("line")]
        if not transit_legs:
            speech = "Die gefundene Verbindung enthält keine auswertbare Fahrt mit Linie."
        else:
            parts = []
            for leg in transit_legs:
                tr = leg.get("transport") or {}
                dest = tr.get("destination") or (leg.get("destination") or {}).get("name")
                delay = (leg.get("origin") or {}).get("delay_seconds")
                delay_text = "pünktlich" if delay is not None and -30 <= int(delay) <= 30 else (f"etwa {max(1, round(int(delay) / 60))} Minuten verspätet" if delay is not None and int(delay) > 30 else (f"etwa {max(1, round(abs(int(delay)) / 60))} Minuten früher" if delay is not None else "ohne Echtzeitstatus"))
                parts.append(f"{tr.get('line')} Richtung {dest}, {delay_text}")
            speech = "Deine nächste Verbindung ist: " + "; danach ".join(parts) + "."
        return {"state": "ok", "available": True, "speech": speech, "journey": first, "origin": result.get("origin"), "destination": result.get("destination")}
