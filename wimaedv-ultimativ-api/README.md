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
                             └► Change-only ─────┘      ├► Bahntafel
                                  History Writer        ├► HA/Alexa
                                        │               └► Analyse
                                        ▼
                                vvs_history.sqlite3
                           raw 30d / 1m 365d

EFA StopFinder + Trip ───────────────────────────────► Journey/Commute
```

## Kernfunktionen

- GTFS Static Import mit Parent-Stations, Platforms, Extended Route Types und GTFS-Zeiten >24:00
- GTFS-RT VehiclePositions / TripUpdates / ServiceAlerts
- Trip → Route → Linie/Modus Mapping
- persistente Vehicle- und Delay-Historie
- **Change-only-Historisierung**: reine Feed-Timestamp-Wiederholungen werden nicht gespeichert
- 1-Minuten-Aggregation + Raw-/Aggregate-Retention
- Live-Delta-SSE ohne Vollpolling
- Live-Karte inkl. auswählbarem 24h-Fahrzeugtrack
- normalisierte Bahntafel
- Journey Planner via EFA
- Home-Assistant/Alexa-Endpunkte mit stabilen `state`/`speech`-Verträgen
- historische Delay-Statistik und Trip-Summary

## Raspberry Pi Installation

```bash
cd wimaedv-ultimativ-api
sudo bash scripts/install-pi.sh
sudo cp /PFAD/gtfs_realtime.zip /opt/wimaedv-vvs/data/gtfs.zip
sudo chown wimaedv-vvs:wimaedv-vvs /opt/wimaedv-vvs/data/gtfs.zip
sudo nano /etc/wimaedv-vvs.env
sudo systemctl start wimaedv-vvs-api
sudo systemctl status wimaedv-vvs-api
```

### Home Assistant läuft auf einem anderen Host

Der sichere Default ist nur Loopback. Für dein HA auf einer anderen VM/Maschine im internen Netz:

```env
BIND_HOST=0.0.0.0
PORT=8088
API_KEY=HIER_EINEN_LANGEN_ZUFAELLIGEN_KEY_SETZEN
```

`app.server` **verweigert den Start**, wenn auf eine Nicht-Loopback-Adresse gebunden werden soll und `API_KEY` leer ist. Firewall/Reverse-Proxy trotzdem auf dein internes Netz begrenzen.

Danach:

```text
http://PI-IP:8088/docs
http://PI-IP:8088/ui/map
http://PI-IP:8088/health
```

## API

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

## Live Map

`/ui/map` lädt über den SSE-Endpunkt genau einen initialen Snapshot. Danach kommen nur Delta-Events mit `upserts` und `removed`. Ein Fahrzeug kann angeklickt und sein letzter 24h-Track aus der lokalen History-DB als Polyline eingeblendet werden.

Der API-Key wird nur in `sessionStorage` gehalten und als `X-API-Key` gesendet; er landet nicht als Query-Parameter in Access-Logs.

Leaflet/OSM werden vom Browser per CDN geladen. Das Backend ist davon unabhängig.

## Bahntafel

```bash
curl -H 'X-API-Key: ...' \
  'http://PI-IP:8088/api/v2/board/de:08111:6115?limit=20'
```

Enthalten: Sollzeit, Echtzeit, Delay, Ziel, Gleis/Steig, Countdown, Ausfall und Status.

## Historie / Speicherstrategie

Default:

```text
Vehicle Raw Change-Points        30 Tage
Vehicle 1-Minuten-Aggregate     365 Tage
Trip/Stop Delay Change-Points   365 Tage
Alerts                          First/Last Seen
```

Wichtig: ein GTFS-RT `FULL_DATASET` wird **nicht** alle 15/20 Sekunden blind in SQLite gespiegelt. Vehicle- und Trip/Stop-Historie speichern semantische Zustandsänderungen. Das reduziert Schreiblast und SD-/SSD-Verschleiß erheblich.

Der Aggregator verdichtet Vehicle-Rohdaten ab fünf Minuten Alter auf Minutenebene. Rohdaten werden erst nach der konfigurierten Raw-Retention gelöscht. Langzeit-Statistiken kombinieren automatisch Raw- und 1m-Daten ohne Doppelzählung.

## Home Assistant → Alexa

Beispiele unter `homeassistant/`.

```text
/api/v2/ha/next-departure?stop=de:08116:3906
/api/v2/ha/line-status?line=S1
/api/v2/ha/commute?from=5003906&to=5006115
```

Beispiel:

```json
{
  "state": "7 min",
  "speech": "Die nächste 168 Richtung Reichenbach fährt in 7 Minuten. Sie ist aktuell pünktlich.",
  "line": "168",
  "delay_seconds": 0
}
```

Die Alexa-Beispiele verwenden `notify.alexa_media_*` der optionalen Alexa-Media-Player-Integration. Den Dienstnamen an deine HA-Installation anpassen.

## Sicherheit

- Loopback als Default-Bind
- Nicht-Loopback-Bind ohne API-Key wird beim systemd/Python-Start verweigert
- API-Key als Header, nicht als URL-Token
- genau ein Uvicorn Worker; Live-State liegt bewusst im Prozess
- keine Stage-/Test-/Admin-Systeme als Runtime-Datenquelle
- keine Schreibzugriffe gegen VVS/EFA
- mutierende interne Endpunkte ändern ausschließlich die lokale History-DB

## Shapes

Der VVS-`shapes.txt`-Bestand ist groß. Deshalb `IMPORT_SHAPES=false` per Default. Für Liniengeometrie aktivieren und Static-DB neu importieren.

## Validierung

```bash
python -m pip install -e '.[dev]'
python -m compileall -q app tests
ruff check .
pytest -q
python -m pip check
```

CI ist zusätzlich für Python 3.11/3.12 und Docker-Build definiert. Siehe `VALIDATION.md`.
