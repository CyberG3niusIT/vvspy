# Validation Matrix

## Automatisch in CI

1. Installation des Standalone-Pakets auf Python 3.11 und 3.12.
2. `compileall` über `app` und `tests`.
3. Ruff Critical Checks (`E9`, `F63`, `F7`, `F82`).
4. Pytest mit synthetischem GTFS-Feed.
5. `pip check` für Dependency-Konsistenz.
6. Docker-Build.

## Testfälle

- GTFS-Static-Import inklusive Agency, Stops, Routes, Trips, StopTimes, Calendar und Shapes.
- Parent-Station-Suche.
- Extended GTFS route_type 109 → Rail sowie 402/715.
- GTFS-Zeit >24:00.
- Abfahrtsfenster über Mitternacht.
- EFA-Mikrograd → WGS84-Dezimalgrad.
- History-Deduplizierung eines identischen Fahrzeug-Snapshots.
- Speicherung von Delay/Line/Trip in History.
- synthetischer GTFS-RT TripUpdate-Decode.
- synthetischer GTFS-RT VehiclePosition-Decode und Join auf Static Route/Line.
- API-Key: 401 ohne Header, 200 mit korrektem Header.
- Bahntafel und HA-Sprechtext.
- Shape-Endpunkt.
- UI-Map wird ausgeliefert.

## Zielgeräteprüfung auf dem Pi

Nach Deployment:

```bash
sudo systemctl status wimaedv-vvs-api
curl -fsS http://127.0.0.1:8088/health | python3 -m json.tool
API_KEY='...' BASE='http://127.0.0.1:8088' bash scripts/smoke.sh
```

Für echte Live-Daten zusätzlich prüfen:

- `realtime.vehicles.ok == true`
- `realtime.trip_updates.ok == true`
- `realtime.alerts.ok == true`
- `realtime_counts.vehicles > 0`
- History-Zähler wachsen nur bei geänderten Snapshots.
