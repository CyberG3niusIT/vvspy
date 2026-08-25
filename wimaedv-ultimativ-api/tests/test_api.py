from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_api_key_board_ha_and_ui(gtfs_zip: Path, tmp_path: Path):
    settings = Settings(gtfs_zip=gtfs_zip, static_db=tmp_path / "static.sqlite3", history_db=tmp_path / "history.sqlite3", import_shapes=True, api_key="secret", rt_enabled=False, efa_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/ui/map").status_code == 200
        assert client.get("/api/v2/lines").status_code == 401
        headers = {"X-API-Key":"secret"}
        assert client.get("/api/v2/lines", headers=headers).status_code == 200
        board = client.get("/api/v2/board/de:test:1", params={"at":"2026-08-24T11:55:00+02:00"}, headers=headers)
        assert board.status_code == 200
        assert board.json()["departures"][0]["route_short_name"] == "S1"
        ha = client.get("/api/v2/ha/next-departure", params={"stop":"de:test:1","at":"2026-08-24T11:55:00+02:00"}, headers=headers)
        assert ha.status_code == 200
        assert "S1" in ha.json()["speech"]
        shape = client.get("/api/v2/trips/t1/shape", headers=headers)
        assert shape.status_code == 200 and len(shape.json()["points"]) == 2
