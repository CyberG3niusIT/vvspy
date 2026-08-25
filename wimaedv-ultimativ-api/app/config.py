from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False)

    app_name: str = "WIMAEDV VVS ULTIMATIV API"
    environment: str = "internal"
    timezone: str = "Europe/Berlin"
    bind_host: str = "127.0.0.1"
    port: int = 8088

    gtfs_zip: Path = Path("/data/gtfs.zip")
    static_db: Path = Path("/data/vvs_static.sqlite3")
    history_db: Path = Path("/data/vvs_history.sqlite3")
    import_shapes: bool = False

    api_key: str = ""
    cors_origins: str = ""

    rt_enabled: bool = True
    rt_vehicle_url: str = "https://gtfsr-vehpos.vvs.de/gtfsr-vehpos/vp"
    rt_tripupdates_url: str = "https://gtfsr-tripupdate.vvs.de/"
    rt_alerts_url: str = "https://gtfsr-servicealerts.vvs.de/"
    rt_vehicle_interval: int = 15
    rt_tripupdates_interval: int = 20
    rt_alerts_interval: int = 60
    rt_stale_seconds: int = 120

    efa_enabled: bool = True
    efa_base_url: str = "https://www.efa-bw.de/mobidata-bw"
    efa_timeout_seconds: int = 20
    efa_prefer_country: str = "de"

    history_enabled: bool = True
    history_raw_retention_days: int = 30
    history_aggregate_retention_days: int = 365
    history_cleanup_interval_seconds: int = 3600

    stream_queue_size: int = 8
    stream_heartbeat_seconds: int = 20

    http_timeout_seconds: int = 20
    user_agent: str = "WIMAEDV-VVS-ULTIMATIV-API/2.0 (internal)"

    @property
    def cors_origin_list(self) -> list[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
