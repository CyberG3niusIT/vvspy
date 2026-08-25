from __future__ import annotations

import asyncio
import json
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse

from . import __version__
from .config import Settings, get_settings
from .efa import EFAClient
from .eventbus import EventBus
from .history import HistoryStore
from .realtime import RealtimeManager
from .services import TransitService
from .static_gtfs import StaticGTFS
from .utils import parse_local_datetime


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()

    async def require_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
        if cfg.api_key and (not x_api_key or not secrets.compare_digest(x_api_key, cfg.api_key)):
            raise HTTPException(401, "X-API-Key fehlt oder ist ungültig")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        static = StaticGTFS(cfg.gtfs_zip, cfg.static_db, cfg.timezone, cfg.import_shapes)
        await asyncio.to_thread(static.ensure_imported)
        history = HistoryStore(cfg.history_db, cfg.history_raw_retention_days, cfg.history_aggregate_retention_days, cfg.history_enabled)
        await history.initialize()
        if cfg.history_enabled:
            await history.compact_and_retain()
        bus = EventBus(cfg.stream_queue_size)
        efa = EFAClient(cfg)
        realtime = RealtimeManager(cfg, static, history, bus)
        service = TransitService(static, realtime, efa, cfg.timezone)
        app.state.settings, app.state.static, app.state.history, app.state.bus = cfg, static, history, bus
        app.state.efa, app.state.realtime, app.state.service = efa, realtime, service
        cleanup_stop = asyncio.Event()

        async def cleanup_loop() -> None:
            while not cleanup_stop.is_set():
                try:
                    await asyncio.wait_for(cleanup_stop.wait(), timeout=max(60, cfg.history_cleanup_interval_seconds))
                except TimeoutError:
                    await history.compact_and_retain()

        cleanup_task = asyncio.create_task(cleanup_loop(), name="vvs-history-retention") if cfg.history_enabled else None
        await realtime.start()
        try:
            yield
        finally:
            cleanup_stop.set()
            if cleanup_task:
                cleanup_task.cancel()
                try:
                    await cleanup_task
                except asyncio.CancelledError:
                    pass
            await realtime.stop()
            await efa.close()

    app = FastAPI(title=cfg.app_name, version=__version__, description="Interne WIMAEDV VVS Transit Data Platform", lifespan=lifespan)
    if cfg.cors_origin_list:
        app.add_middleware(CORSMiddleware, allow_origins=cfg.cors_origin_list, allow_credentials=False, allow_methods=["GET", "POST"], allow_headers=["X-API-Key", "Content-Type"])

    @app.get("/", tags=["system"])
    def root() -> dict[str, object]:
        return {"name": cfg.app_name, "version": __version__, "environment": cfg.environment, "docs": "/docs", "map": "/ui/map", "board_example": "/ui/board/de:08111:6115", "api": "/api/v2"}

    @app.get("/health", dependencies=[Depends(require_api_key)], tags=["system"])
    async def health(request: Request) -> dict[str, object]:
        return {"ok": True, "static": request.app.state.static.stats(), "realtime": request.app.state.realtime.status, "realtime_counts": request.app.state.realtime.snapshot_counts(), "history": await request.app.state.history.status(), "stream_subscribers": request.app.state.bus.subscriber_count}

    @app.get("/ready", tags=["system"])
    def ready(request: Request) -> dict[str, bool]:
        try:
            ready_state = bool(request.app.state.static.stats().get("ready"))
        except Exception:
            ready_state = False
        return {"ready": ready_state}

    @app.get("/ui/map", response_class=HTMLResponse, tags=["ui"])
    def map_ui() -> str:
        return (Path(__file__).parent / "static" / "map.html").read_text(encoding="utf-8")

    @app.get("/ui/board/{stop_id}", response_class=HTMLResponse, tags=["ui"])
    def board_ui(stop_id: str) -> str:
        del stop_id
        return (Path(__file__).parent / "static" / "board.html").read_text(encoding="utf-8")

    @app.get("/api/v2/stops/search", dependencies=[Depends(require_api_key)], tags=["stops"])
    async def stop_search(request: Request, q: str = Query(min_length=2), source: str = Query("both", pattern="^(static|efa|both)$"), limit: int = Query(20, ge=1, le=100)) -> dict[str, object]:
        result: dict[str, object] = {"query": q, "static": [], "efa": []}
        if source in {"static", "both"}:
            result["static"] = request.app.state.static.search_stops(q, limit)
        if source in {"efa", "both"} and cfg.efa_enabled:
            try:
                result["efa"] = (await request.app.state.efa.stop_search(q, limit))["results"]
            except Exception as exc:
                result["efa_error"] = f"{type(exc).__name__}: {exc}"
        return result

    @app.get("/api/v2/stops/nearby", dependencies=[Depends(require_api_key)], tags=["stops"])
    def nearby(request: Request, lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180), radius_m: int = Query(1000, ge=50, le=20000), limit: int = Query(30, ge=1, le=200), stations_only: bool = True) -> dict[str, object]:
        return {"lat": lat, "lon": lon, "radius_m": radius_m, "stops": request.app.state.static.nearby_stops(lat, lon, radius_m, limit, stations_only)}

    @app.get("/api/v2/stops/{stop_id}", dependencies=[Depends(require_api_key)], tags=["stops"])
    def stop_detail(request: Request, stop_id: str, include_children: bool = True) -> dict[str, object]:
        item = request.app.state.static.get_stop(stop_id, include_children)
        if not item:
            raise HTTPException(404, "Stop nicht gefunden")
        return item

    @app.get("/api/v2/board/{stop_id}", dependencies=[Depends(require_api_key)], tags=["board"])
    def board(request: Request, stop_id: str, at: str | None = None, limit: int = Query(20, ge=1, le=100), horizon_minutes: int = Query(180, ge=10, le=720)) -> dict[str, object]:
        try:
            return request.app.state.service.board(stop_id, parse_local_datetime(at, cfg.timezone), limit, horizon_minutes)
        except KeyError:
            raise HTTPException(404, "Stop nicht gefunden") from None

    @app.get("/api/v2/agencies", dependencies=[Depends(require_api_key)], tags=["static"])
    def agencies(request: Request) -> dict[str, object]:
        return {"agencies": request.app.state.static.list_agencies()}

    @app.get("/api/v2/lines", dependencies=[Depends(require_api_key)], tags=["static"])
    def lines(request: Request, q: str | None = None, limit: int = Query(500, ge=1, le=2000)) -> dict[str, object]:
        return {"lines": request.app.state.static.list_lines(q, limit)}

    @app.get("/api/v2/routes", dependencies=[Depends(require_api_key)], tags=["static"])
    def routes(request: Request, line: str | None = None, route_type: int | None = None, limit: int = Query(500, ge=1, le=2000)) -> dict[str, object]:
        return {"routes": request.app.state.static.list_routes(line, route_type, limit)}

    @app.get("/api/v2/trips/{trip_id}", dependencies=[Depends(require_api_key)], tags=["static"])
    def trip(request: Request, trip_id: str, include_stops: bool = False) -> dict[str, object]:
        item = request.app.state.static.get_trip(trip_id, include_stops)
        if not item:
            raise HTTPException(404, "Trip nicht gefunden")
        item["realtime_update"] = request.app.state.realtime.trip_updates.get(trip_id)
        return item

    @app.get("/api/v2/trips/{trip_id}/shape", dependencies=[Depends(require_api_key)], tags=["static"])
    def shape(request: Request, trip_id: str) -> dict[str, object]:
        trip_item = request.app.state.static.get_trip(trip_id, False)
        if not trip_item:
            raise HTTPException(404, "Trip nicht gefunden")
        points = request.app.state.static.get_shape(str(trip_item.get("shape_id") or ""))
        if not points:
            raise HTTPException(503, "Shape fehlt oder IMPORT_SHAPES=false")
        return {"trip_id": trip_id, "shape_id": trip_item.get("shape_id"), "points": points}

    @app.get("/api/v2/live/vehicles", dependencies=[Depends(require_api_key)], tags=["live"])
    def live_vehicles(request: Request, line: str | None = None, mode: str | None = None, include_stale: bool = True, limit: int = Query(5000, ge=1, le=10000)) -> dict[str, object]:
        vehicles = request.app.state.service.live_vehicles(line, mode, include_stale, limit)
        return {"count": len(vehicles), "vehicles": vehicles, "feed": request.app.state.realtime.status.get("vehicles")}

    @app.get("/api/v2/live/vehicles/{vehicle_id}", dependencies=[Depends(require_api_key)], tags=["live"])
    def vehicle(request: Request, vehicle_id: str) -> dict[str, object]:
        item = request.app.state.realtime.vehicles_by_id.get(vehicle_id) or request.app.state.realtime.vehicles_by_entity.get(vehicle_id)
        if not item:
            raise HTTPException(404, "Fahrzeug nicht im aktuellen Snapshot")
        enriched = request.app.state.service.live_vehicles(limit=10000)
        return next((v for v in enriched if v.get("vehicle_id") == vehicle_id or v.get("entity_id") == vehicle_id), item)

    @app.get("/api/v2/live/alerts", dependencies=[Depends(require_api_key)], tags=["live"])
    def alerts(request: Request, active_only: bool = True) -> dict[str, object]:
        now = int(time.time())
        items = []
        for alert in request.app.state.realtime.alerts.values():
            periods = alert.get("active_periods") or []
            active = not periods or any((p.get("start") is None or now >= p["start"]) and (p.get("end") is None or now <= p["end"]) for p in periods)
            if active_only and not active:
                continue
            item = dict(alert)
            item["active_now"] = active
            items.append(item)
        return {"count": len(items), "alerts": items}

    @app.get("/api/v2/stream/vehicles", dependencies=[Depends(require_api_key)], tags=["stream"])
    async def stream_vehicles(request: Request) -> StreamingResponse:
        async def snapshot_event(event_name: str = "snapshot") -> str:
            payload = {"type": "snapshot", "vehicles": request.app.state.service.live_vehicles(limit=10000), "feed": request.app.state.realtime.status.get("vehicles")}
            return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"

        async def generator():
            async with request.app.state.bus.subscribe() as queue:
                yield await snapshot_event()
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=max(5, cfg.stream_heartbeat_seconds))
                        if event.get("type") == "vehicles":
                            yield f"event: vehicles\ndata: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"
                        elif event.get("type") == "resync":
                            yield await snapshot_event("snapshot")
                    except TimeoutError:
                        yield f"event: heartbeat\ndata: {json.dumps({'ts': int(time.time())})}\n\n"
        return StreamingResponse(generator(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/v2/journeys", dependencies=[Depends(require_api_key)], tags=["journeys"])
    async def journeys(request: Request, origin: str = Query(alias="from"), destination: str = Query(alias="to"), at: str | None = None, arrive_by: bool = False, limit: int = Query(5, ge=1, le=10), include_stops: bool = False) -> dict[str, object]:
        if not cfg.efa_enabled:
            raise HTTPException(503, "EFA ist deaktiviert")
        try:
            return await request.app.state.efa.journeys(origin, destination, parse_local_datetime(at, cfg.timezone), arrive_by, limit, include_stops)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(502, f"EFA-Fehler: {type(exc).__name__}: {exc}") from exc

    def _range(from_ts: int | None, to_ts: int | None) -> tuple[int, int]:
        end = to_ts or int(time.time())
        start = from_ts or end - 24 * 3600
        if start > end:
            raise HTTPException(422, "from_ts muss <= to_ts sein")
        return start, end

    @app.get("/api/v2/history/vehicles/{vehicle_id}", dependencies=[Depends(require_api_key)], tags=["history"])
    async def vehicle_history(request: Request, vehicle_id: str, from_ts: int | None = None, to_ts: int | None = None, limit: int = Query(5000, ge=1, le=50000), resolution: str = Query("auto", pattern="^(auto|raw|1m)$")) -> dict[str, object]:
        start, end = _range(from_ts, to_ts)
        rows = await request.app.state.history.vehicle_history(vehicle_id, start, end, limit, resolution)
        return {"vehicle_id": vehicle_id, "from_ts": start, "to_ts": end, "resolution": resolution, "count": len(rows), "observations": rows}

    @app.get("/api/v2/history/trips/{trip_id}", dependencies=[Depends(require_api_key)], tags=["history"])
    async def trip_history(request: Request, trip_id: str, from_ts: int | None = None, to_ts: int | None = None, limit: int = Query(10000, ge=1, le=50000)) -> dict[str, object]:
        start, end = _range(from_ts, to_ts)
        rows = await request.app.state.history.trip_history(trip_id, start, end, limit)
        return {"trip_id": trip_id, "from_ts": start, "to_ts": end, "count": len(rows), "observations": rows}

    @app.get("/api/v2/history/trips/{trip_id}/summary", dependencies=[Depends(require_api_key)], tags=["history"])
    async def trip_summary(request: Request, trip_id: str, from_ts: int | None = None, to_ts: int | None = None) -> dict[str, object]:
        start, end = _range(from_ts, to_ts)
        return {"from_ts": start, "to_ts": end, **await request.app.state.history.trip_summary(trip_id, start, end)}

    @app.get("/api/v2/stats/delays", dependencies=[Depends(require_api_key)], tags=["history"])
    async def delay_stats(request: Request, from_ts: int | None = None, to_ts: int | None = None, line: str | None = None) -> dict[str, object]:
        start, end = _range(from_ts, to_ts)
        return {"from_ts": start, "to_ts": end, "line": line, **await request.app.state.history.delay_stats(start, end, line)}

    @app.get("/api/v2/ha/next-departure", dependencies=[Depends(require_api_key)], tags=["home-assistant"])
    def ha_next(request: Request, stop: str, at: str | None = None) -> dict[str, object]:
        try:
            return request.app.state.service.ha_next_departure(stop, parse_local_datetime(at, cfg.timezone))
        except KeyError:
            raise HTTPException(404, "Stop nicht gefunden") from None

    @app.get("/api/v2/ha/board", dependencies=[Depends(require_api_key)], tags=["home-assistant"])
    def ha_board(request: Request, stop: str, at: str | None = None, limit: int = Query(6, ge=1, le=20)) -> dict[str, object]:
        try:
            board_data = request.app.state.service.board(stop, parse_local_datetime(at, cfg.timezone), limit, 180)
        except KeyError:
            raise HTTPException(404, "Stop nicht gefunden") from None
        speech = " ".join(request.app.state.service._departure_speech(dep) for dep in board_data["departures"][:3])
        return {"state": f"{len(board_data['departures'])} departures", "speech": speech, **board_data}

    @app.get("/api/v2/ha/line-status", dependencies=[Depends(require_api_key)], tags=["home-assistant"])
    def ha_line_status(request: Request, line: str) -> dict[str, object]:
        return request.app.state.service.ha_line_status(line)

    @app.get("/api/v2/ha/commute", dependencies=[Depends(require_api_key)], tags=["home-assistant"])
    async def ha_commute(request: Request, origin: str = Query(alias="from"), destination: str = Query(alias="to"), at: str | None = None, limit: int = Query(3, ge=1, le=5)) -> dict[str, object]:
        if not cfg.efa_enabled:
            raise HTTPException(503, "EFA ist deaktiviert")
        try:
            return await request.app.state.service.ha_commute(origin, destination, parse_local_datetime(at, cfg.timezone), limit)
        except Exception as exc:
            raise HTTPException(502, f"EFA-Fehler: {type(exc).__name__}: {exc}") from exc

    @app.get("/internal/source-health", dependencies=[Depends(require_api_key)], tags=["internal"])
    async def source_health(request: Request) -> dict[str, object]:
        return {"static": request.app.state.static.stats(), "realtime": request.app.state.realtime.status, "efa": request.app.state.efa.last_status, "history": await request.app.state.history.status()}

    @app.post("/internal/history/compact", dependencies=[Depends(require_api_key)], tags=["internal"])
    async def compact(request: Request) -> dict[str, int]:
        return await request.app.state.history.compact_and_retain()

    return app


app = create_app()
