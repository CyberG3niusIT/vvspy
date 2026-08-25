# WIMAEDV VVS ULTIMATIV API · 2.0.0

Interne Transit-Datenplattform für den Raspberry Pi. Sie verbindet **GTFS Static**, **GTFS-Realtime VehiclePositions**, **TripUpdates**, **ServiceAlerts** und **EFA rapidJSON** und ergänzt sie um Historie, Delta-Livestream, Live-Karte, echte Bahntafel, Delay-Analyse und Home-Assistant/Alexa-Verträge.

## Architektur

```text
GTFS Static ───────────► vvs_static.sqlite3 ─────┐
                                                  │
VehiclePositions ─┐                              │
TripUpdates ──────┼► Realtime Core / RAM ───────┼► FastAPI /api/v2
ServiceAlerts ────┘          │                   │      │
                             ├► SSE Delta Stream │      ├► Live Map + Track
                             └► Change-only ─────┘      ├► Bahntafel UI
                                  History Writer        ├► HA/Alexa
                                        │               └► Analyse
                                        ▼
                                vvs_history.sqlite3
                           raw 30d / 1m 365d

EFA StopFinder + Trip ───────────────────────────────► Journey/Commute
```

## Kernfunktionen

- GTFS Static mit Parent-Stations, Platforms, Extended Route Types und Zeiten >24:00
- GTFS-RT VehiclePositions / TripUpdates / ServiceAlerts
- Trip → Route → Linie/Modus Mapping
- Change-only Vehicle- und Trip/Stop-Delay-Historie
- 1-Minuten-Aggregation + Raw-/Aggregate-Retention
- SSE mit Backpressure-Resync statt still verlorener Deltas
- `/ui/map`: Live-Karte + auswählbarer 24h-Fahrzeugtrack
- `/ui/board/{stop_id}`: Vollbild-Abfahrtstafel
- Journey Planner via EFA
- HA/Alexa-Endpunkte mit stabilen `state`/`speech`-Verträgen
- historische Delay-Stats + Trip-Summary

## Pi Installation / Upgrade

```bash
cd wimaedv-ultimativ-api
sudo bash scripts/install-pi.sh
sudo cp /PFAD/gtfs_realtime.zip /opt/wimaedv-vvs/data/gtfs.zip
sudo chown wimaedv-vvs:wimaedv-vvs /opt/wimaedv-vvs/data/gtfs.zip
sudo nano /etc/wimaedv-vvs.env
sudo systemctl restart wimaedv-vvs-api
```

Das Installationsskript schützt `/opt/wimaedv-vvs/data/` vollständig vor `rsync --delete`. Upgrades ersetzen Code, aber weder Static-DB, History-DB noch GTFS-ZIP.

### Home Assistant auf anderem Host

```env
BIND_HOST=0.0.0.0
PORT=8088
API_KEY=HIER_EINEN_LANGEN_ZUFAELLIGEN_KEY_SETZEN
```

Nicht-Loopback ohne API-Key wird vom Python-Start **verweigert**. Firewall/Reverse-Proxy trotzdem auf das interne Netz begrenzen.

Danach:

```text
http://PI-IP:8088/docs
http://PI-IP:8088/ui/map
http://PI-IP:8088/ui/board/de:08111:6115
```

## API

```text
GET /ready
GET /health                              [Key wenn gesetzt]
GET /ui/map
GET /ui/board/{stop_id}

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
GET /api/v2/history/vehicles/{vehicle_id}?resolution=auto|raw|1m
GET /api/v2/history/trips/{trip_id}
GET /api/v2/history/trips/{trip_id}/summary
GET /api/v2/stats/delays
GET /api/v2/ha/next-departure
GET /api/v2/ha/board
GET /api/v2/ha/line-status
GET /api/v2/ha/commute
GET  /internal/source-health
POST /internal/history/compact
```

## Speicherstrategie

```text
Vehicle Raw Change-Points        30 Tage
Vehicle 1-Minuten-Aggregate     365 Tage
Trip/Stop Delay Change-Points   365 Tage
Alerts                          First/Last Seen
```

Ein GTFS-RT `FULL_DATASET` wird **nicht** alle 15/20 Sekunden blind persistiert. Vehicle- und Trip/Stop-Historie schreiben nur semantische Zustandsänderungen. So bleibt der Pi auch bei tausenden StopTimeUpdates schreib- und speicherseitig vernünftig.

Vehicle-Raw wird ab fünf Minuten Alter minutenweise verdichtet; gelöscht wird Raw erst nach der konfigurierten Retention. Historienabfragen mit `resolution=auto` kombinieren automatisch ältere Minutenaggregate mit neuerem Raw. Der Retention-Lauf passiert beim Start und danach stündlich.

## Home Assistant → Alexa

Konfigurationsbeispiele liegen unter `homeassistant/`:

```text
/api/v2/ha/next-departure?stop=de:08116:3906
/api/v2/ha/line-status?line=S1
/api/v2/ha/commute?from=5003906&to=5006115
```

Die Antworten enthalten `state` plus einen deutschen `speech`-Text. Die Alexa-Beispiele verwenden beispielhaft die optionale Alexa-Media-Player-Integration; den `notify.*`-Dienst an deine HA-Installation anpassen.

## Sicherheit

- Loopback als Default
- LAN-Bind ohne API-Key verweigert
- API-Key via `X-API-Key`, nicht URL
- `/ready` bleibt minimal/öffentlich; detailliertes `/health` ist bei gesetztem Key geschützt
- genau ein Uvicorn Worker
- keine Stage-/Test-/Admin-Systeme als Runtime-Quelle
- keine Schreibzugriffe gegen VVS/EFA
- mutierende interne Endpunkte ändern ausschließlich lokale History-Daten
- SSE-Overflow erzeugt Resync statt inkonsistenten Client-State

## Shapes

`shapes.txt` ist sehr groß; `IMPORT_SHAPES=false` bleibt deshalb Default. Für Liniengeometrien aktivieren und Static-DB neu aufbauen.

## Validierung

Offline-Code-Gate:

```bash
bash scripts/validate-release.sh
```

Live-Gate auf dem Pi:

```bash
python3 scripts/validate-pi-live.py --base http://127.0.0.1:8088 --key 'DEIN_KEY' --require-live
```

Details: `VALIDATION.md`.
