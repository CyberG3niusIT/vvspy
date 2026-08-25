# WIMAEDV VVS ULTIMATIV API · 2.0.0

Interne Transit-Datenplattform für den Raspberry Pi. Sie verbindet **GTFS Static**, **GTFS-Realtime VehiclePositions**, **TripUpdates**, **ServiceAlerts** und **EFA rapidJSON** und ergänzt sie um Historie, Live-Delta-Streaming, Bahntafel, Home-Assistant/Alexa-Verträge und eine Live-Karte.

## Architektur

```text
GTFS Static ───────────► vvs_static.sqlite3 ─────┐
                                                  │
VehiclePositions ─┐                              │
TripUpdates ──────┼► Realtime Core / RAM ───────┼► FastAPI /api/v2
ServiceAlerts ────┘          │                   │      │
                             ├► SSE Delta Stream │      ├► Live Map
                             └► History Writer ──┘      ├► Bahntafel
                                   │                    ├► HA/Alexa
                                   ▼                    └► Analyse
                           vvs_history.sqlite3
                          raw 30d / 1m 365d

EFA StopFinder + Trip ───────────────────────────────► Journey/Commute
```

## Was 2.0 gegenüber v1.0 ergänzt

- persistente Fahrzeughistorie und Trip-Delay-Historie
- Deduplizierung unveränderter Vehicle-Snapshots
- automatische Raw-Retention + 1-Minuten-Aggregation
- `/api/v2/stream/vehicles` als Delta-SSE statt Vollpolling
- Live-Karte unter `/ui/map`
- normalisierte Bahntafel `/api/v2/board/{stop_id}`
- Home-Assistant-Endpunkte mit `state` + `speech`
- Alexa-freundliche deutsche Sprechtexte
- historische Delay-Statistik
- Raspberry-Pi-systemd-Hardening
- API-Key für `/api/v2/*` und `/internal/*`

## Raspberry Pi Installation

Auf Raspberry Pi OS / Debian:

```bash
cd wimaedv-ultimativ-api
sudo bash scripts/install-pi.sh
sudo cp /PFAD/gtfs_realtime.zip /opt/wimaedv-vvs/data/gtfs.zip
sudo chown wimaedv-vvs:wimaedv-vvs /opt/wimaedv-vvs/data/gtfs.zip
sudo nano /etc/wimaedv-vvs.env
sudo systemctl start wimaedv-vvs-api
sudo systemctl status wimaedv-vvs-api
```

Danach lokal auf dem Pi:

```text
http://127.0.0.1:8088/docs
http://127.0.0.1:8088/ui/map
http://127.0.0.1:8088/health
```

Der Dateiname `gtfs_realtime.zip` aus der Untersuchung ist irreführend: diese Datei enthält GTFS **Static** und wird beim Import anhand der enthaltenen Tabellen geprüft.

## Relevante Endpunkte

```text
GET /health
GET /ready
GET /ui/map

GET /api/v2/stops/search
GET /api/v2/stops/nearby
GET /api/v2/stops/{stop_id}
GET /api/v2/board/{stop_id}
GET /api/v2/agencies
GET /api/v2/lines
GET /api/v2/routes
GET /api/v2/trips/{trip_id}
GET /api/v2/trips/{trip_id}/shape

GET /api/v2/live/vehicles
GET /api/v2/live/vehicles/{vehicle_id}
GET /api/v2/live/alerts
GET /api/v2/stream/vehicles

GET /api/v2/journeys
GET /api/v2/history/vehicles/{vehicle_id}
GET /api/v2/history/trips/{trip_id}
GET /api/v2/stats/delays

GET /api/v2/ha/next-departure
GET /api/v2/ha/board
GET /api/v2/ha/line-status
GET /api/v2/ha/commute

GET  /internal/source-health
POST /internal/history/compact
```

## Bahntafel

```bash
curl -H 'X-API-Key: ...' \
  'http://PI:8088/api/v2/board/de:08111:6115?limit=20'
```

Jede Zeile enthält Sollzeit, Echtzeit, Verspätung, Ziel, Gleis/Steig, Countdown, Cancellation und einen normalisierten Status.

## Live Map

`/ui/map` zeigt alle aktuell gemeldeten Fahrzeuge. Der Browser lädt genau einen Snapshot und wechselt danach auf **Delta-Streaming**. Nur geänderte/entfernte Fahrzeuge werden übertragen. Der API-Key wird ausschließlich in `sessionStorage` gehalten und als Header gesendet; er landet nicht als Query-Parameter in Access-Logs.

Leaflet/OSM werden im mitgelieferten UI per CDN geladen. Das Backend selbst benötigt diese externen UI-Ressourcen nicht.

## Historie / Retention

Default:

```text
Raw Vehicle Observations       30 Tage
1-Minuten-Aggregate           365 Tage
Trip Delay Observations       365 Tage
```

Unveränderte Fahrzeugstände werden nicht erneut geschrieben. Vor dem Löschen alter Raw-Daten werden sie auf Minutenbasis aggregiert.

## Home Assistant → Alexa

Beispiele liegen unter `homeassistant/`.

HA fragt kleine, stabile JSON-Verträge ab:

```text
/api/v2/ha/next-departure?stop=de:08116:3906
/api/v2/ha/line-status?line=S1
/api/v2/ha/commute?from=5003906&to=5006115
```

Beispielantwort:

```json
{
  "state": "7 min",
  "speech": "Die nächste 168 Richtung Reichenbach fährt in 7 Minuten. Sie ist aktuell pünktlich.",
  "line": "168",
  "delay_seconds": 0
}
```

Die beiliegende Alexa-Automation verwendet beispielhaft die optionale Alexa-Media-Player-Integration. Den `notify.*`-Dienst an die eigene HA-Installation anpassen.

## Sicherheit

- systemd bindet standardmäßig nur `127.0.0.1:8088`
- für LAN/Reverse Proxy `API_KEY` setzen
- API-Key per `X-API-Key`, nicht in URLs
- ein Uvicorn Worker: der Live-State liegt bewusst im Prozess
- keine Test-/Stage-/Admin-Systeme werden abgefragt
- keine Schreibzugriffe gegen VVS/EFA
- History-Compact mutiert ausschließlich die lokale WIMAEDV-History-DB

## Shapes

`shapes.txt` ist im VVS-Feed sehr groß. Deshalb `IMPORT_SHAPES=false` per Default. Für Linienverläufe auf der Karte aktivieren und Static-DB neu aufbauen.

## Validierung

```bash
python -m pip install -e '.[dev]'
python -m compileall -q app tests
ruff check .
pytest -q
pip check
```

CI führt zusätzlich einen Docker-Build aus. Details: `VALIDATION.md`.
