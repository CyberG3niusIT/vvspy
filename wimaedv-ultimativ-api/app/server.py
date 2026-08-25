from __future__ import annotations

import uvicorn

from .config import Settings, get_settings

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def validate_network_exposure(settings: Settings) -> None:
    if settings.bind_host not in LOOPBACK_HOSTS and not settings.api_key:
        raise RuntimeError("Unsicherer Start verweigert: BIND_HOST ist nicht Loopback, aber API_KEY ist leer.")


def main() -> None:
    settings = get_settings()
    try:
        validate_network_exposure(settings)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    uvicorn.run("app.main:app", host=settings.bind_host, port=settings.port, workers=1)


if __name__ == "__main__":
    main()
