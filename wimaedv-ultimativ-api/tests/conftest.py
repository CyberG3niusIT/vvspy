from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path

import pytest


def _csv(zf: zipfile.ZipFile, name: str, rows: list[dict[str, str]]) -> None:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]))
    writer.writeheader(); writer.writerows(rows)
    zf.writestr(name, buf.getvalue())


@pytest.fixture
def gtfs_zip(tmp_path: Path) -> Path:
    path = tmp_path / "gtfs.zip"
    with zipfile.ZipFile(path, "w") as zf:
        _csv(zf, "agency.txt", [{"agency_id":"VVS","agency_name":"VVS","agency_url":"https://www.vvs.de","agency_timezone":"Europe/Berlin","agency_lang":"de","agency_phone":"+49"}])
        _csv(zf, "feed_info.txt", [{"feed_publisher_name":"VVS","feed_publisher_url":"https://www.vvs.de","feed_lang":"de","feed_start_date":"20260801","feed_end_date":"20260831","feed_version":"test"}])
        _csv(zf, "stops.txt", [{"stop_id":"de:test:1","stop_name":"Test Hauptbahnhof","stop_lat":"48.78","stop_lon":"9.18","location_type":"1","parent_station":"","platform_code":""},{"stop_id":"de:test:1:1","stop_name":"Test Hauptbahnhof","stop_lat":"48.781","stop_lon":"9.181","location_type":"0","parent_station":"de:test:1","platform_code":"1"}])
        _csv(zf, "routes.txt", [{"route_id":"r1","agency_id":"VVS","route_short_name":"S1","route_long_name":"Test Route","route_type":"109","route_color":"00AA00","route_text_color":"FFFFFF"}])
        _csv(zf, "trips.txt", [{"trip_id":"t1","route_id":"r1","service_id":"svc","shape_id":"sh1","trip_headsign":"Herrenberg","direction_id":"0","block_id":""},{"trip_id":"t2","route_id":"r1","service_id":"svc","shape_id":"sh1","trip_headsign":"Nachtziel","direction_id":"0","block_id":""}])
        _csv(zf, "stop_times.txt", [{"trip_id":"t1","arrival_time":"12:00:00","departure_time":"12:00:00","stop_id":"de:test:1:1","stop_sequence":"1","stop_headsign":"","pickup_type":"0","drop_off_type":"0","shape_dist_traveled":"0"},{"trip_id":"t2","arrival_time":"00:10:00","departure_time":"00:10:00","stop_id":"de:test:1:1","stop_sequence":"1","stop_headsign":"","pickup_type":"0","drop_off_type":"0","shape_dist_traveled":"0"}])
        _csv(zf, "calendar.txt", [{"service_id":"svc","monday":"1","tuesday":"1","wednesday":"1","thursday":"1","friday":"1","saturday":"1","sunday":"1","start_date":"20260801","end_date":"20260831"}])
        _csv(zf, "calendar_dates.txt", [{"service_id":"svc","date":"20260824","exception_type":"1"},{"service_id":"svc","date":"20260825","exception_type":"1"}])
        _csv(zf, "shapes.txt", [{"shape_id":"sh1","shape_pt_lat":"48.78","shape_pt_lon":"9.18","shape_pt_sequence":"1","shape_dist_traveled":"0"},{"shape_id":"sh1","shape_pt_lat":"48.79","shape_pt_lon":"9.19","shape_pt_sequence":"2","shape_dist_traveled":"1500"}])
    return path
