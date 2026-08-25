from __future__ import annotations

import math
import unicodedata
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

ROUTE_TYPES = {
    0: "Tram", 1: "Underground", 2: "Rail", 3: "Bus", 4: "Ferry", 5: "CableTram", 6: "AerialLift",
    7: "Funicular", 11: "Trolleybus", 12: "Monorail", 100: "RailwayService", 101: "HighSpeedRail",
    102: "LongDistanceRail", 103: "InterRegionalRail", 104: "CarTransportRail", 105: "SleeperRail",
    106: "RegionalRail", 107: "TouristRail", 108: "RailShuttle", 109: "SuburbanRail", 110: "ReplacementRail",
    111: "SpecialRail", 112: "LorryTransportRail", 113: "AllRail", 114: "CrossCountryRail",
    115: "VehicleTransportRail", 116: "RackAndPinionRail", 117: "AdditionalRail", 200: "Coach",
    400: "UrbanRailway", 401: "Metro", 402: "Underground", 403: "UrbanRailway", 404: "AllUrbanRailway",
    405: "Monorail", 700: "BusService", 701: "RegionalBus", 702: "ExpressBus", 703: "StoppingBus",
    704: "LocalBus", 705: "NightBus", 706: "PostBus", 707: "SpecialNeedsBus", 708: "MobilityBus",
    709: "MobilityBusRegistered", 710: "SightseeingBus", 711: "ShuttleBus", 712: "SchoolBus",
    713: "SchoolAndPublicBus", 714: "RailReplacementBus", 715: "DemandAndResponseBus", 716: "AllBus",
    1400: "Funicular",
}


def route_mode(route_type: int | None) -> str:
    if route_type is None:
        return "Unknown"
    if route_type in {3, 11} or 700 <= route_type <= 716:
        return "Bus"
    if route_type in {1, 401, 402}:
        return "Underground"
    if route_type == 0 or 900 <= route_type < 1000:
        return "Tram"
    if route_type in {2, 12} or 100 <= route_type <= 117 or route_type in {400, 403, 404, 405}:
        return "Rail"
    if route_type == 4:
        return "Ferry"
    if route_type in {5, 6, 7, 1400}:
        return "Funicular"
    return ROUTE_TYPES.get(route_type, f"GTFS-{route_type}")


def norm_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "")
    return " ".join("".join(c for c in value if not unicodedata.combining(c)).casefold().split())


def gtfs_time_to_seconds(value: str | None) -> int | None:
    if not value:
        return None
    try:
        h, m, s = (int(x) for x in value.split(":"))
        return h * 3600 + m * 60 + s
    except (ValueError, TypeError):
        return None


def utc_now() -> datetime:
    return datetime.now(UTC)


def epoch_to_iso(value: int | float | None) -> str | None:
    if not value:
        return None
    return datetime.fromtimestamp(float(value), UTC).isoformat().replace("+00:00", "Z")


def parse_local_datetime(value: str | None, timezone_name: str) -> datetime:
    if not value:
        return datetime.now(ZoneInfo(timezone_name))
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(timezone_name))
    return dt.astimezone(ZoneInfo(timezone_name))


def efa_coord(coord: object) -> dict[str, float] | None:
    if not isinstance(coord, list) or len(coord) < 2:
        return None
    try:
        lat, lon = float(coord[0]), float(coord[1])
        if abs(lat) > 180:
            lat /= 1_000_000.0
        if abs(lon) > 180:
            lon /= 1_000_000.0
        return {"lat": lat, "lon": lon}
    except (TypeError, ValueError):
        return None


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1 - a)))


def protobuf_has(message: object, field: str) -> bool:
    try:
        return bool(message.HasField(field))  # type: ignore[attr-defined]
    except (ValueError, AttributeError):
        return False


def translated_text(obj: object, preferred: tuple[str, ...] = ("de", "de-DE", "de-de", "en")) -> str | None:
    try:
        items = list(obj.translation)  # type: ignore[attr-defined]
    except AttributeError:
        return None
    for language in preferred:
        for item in items:
            if (getattr(item, "language", "") or "") == language and getattr(item, "text", ""):
                return item.text
    return next((item.text for item in items if getattr(item, "text", "")), None)
