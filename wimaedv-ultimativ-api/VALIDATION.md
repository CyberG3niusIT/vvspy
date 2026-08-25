# Validation Matrix · WIMAEDV VVS ULTIMATIV API 2.0

## Release-Gates

### A · Offline-Code-Gate

```bash
bash scripts/validate-release.sh
```

Führt aus:

1. Installation des Standalone-Pakets samt Dev-Dependencies.
2. `compileall` über `app` und `tests`.
3. Ruff Critical Checks (`E9`, `F63`, `F7`, `F82`).
4. Pytest gegen synthetische GTFS-/GTFS-RT-Daten.
5. `pip check`.

### B · Deployment-Gate auf dem Raspberry Pi

Nach Service-Start:

```bash
python3 scripts/validate-pi-live.py --base http://127.0.0.1:8088 --key 'DEIN_KEY' --require-live
```

Prüft:

- Readiness,
- vollständigen Static-Import,
- aktivierte History-DB,
- Stuttgart-Hbf-Stopauflösung,
- echte Bahntafel gegen `de:08111:6115`,
- alle drei GTFS-RT-Feeds,
- mindestens ein aktuelles Live-Fahrzeug.

`--require-live` kann für reine Offline-/Wartungstests weggelassen werden.

## Automatische Testfälle im Repository

- GTFS-Static-Import inklusive Agency, Stops, Routes, Trips, StopTimes, Calendar und Shapes.
- Parent-Station-Suche.
- Extended GTFS route_type 109 → Rail sowie 402/715.
- GTFS-Zeit >24:00 und Abfahrtsfenster über Mitternacht.
- EFA-Mikrograd → WGS84-Dezimalgrad.
- Vehicle-History: reine Timestamp-Wiederholung erzeugt keinen neuen Datensatz.
- TripUpdate-History: unveränderter FULL_DATASET-Zustand erzeugt keinen neuen Datensatz.
- Delay-Änderung erzeugt einen Change-Point.
- Raw→1m-Compaction und Langzeit-Delay-Statistik.
- synthetischer GTFS-RT TripUpdate-Decode.
- synthetischer GTFS-RT VehiclePosition-Decode und Join auf Static Route/Line.
- EventBus-Backpressure erzwingt Resync statt still Delta zu verlieren.
- API-Key: 401 ohne Header, 200 mit korrektem Header.
- Nicht-Loopback-Bind ohne API-Key wird verweigert.
- Bahntafel und HA-Sprechtext.
- Shape-Endpunkt.
- Live-Map und Bahntafel-UI werden ausgeliefert.

## CI

Workflow: `.github/workflows/wimaedv-ultimativ-api.yml`

- Python 3.11
- Python 3.12
- Compile
- Ruff critical
- Pytest
- Dependency consistency
- Docker build

**Wichtig:** Ein GitHub-Actions-Lauf zählt nur als Validierung, wenn ein Runner zugewiesen wurde und die Steps tatsächlich ausgeführt wurden. Ein Workflow-Run mit `runner_id=0` / leerer Step-Liste ist ein Runner-/Actions-Infrastrukturproblem und kein Testresultat des Codes.
