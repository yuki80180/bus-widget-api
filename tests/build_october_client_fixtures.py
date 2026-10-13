"""Capture real local API fixtures for October Web/Scriptable regression.

Run after the normal local database build: python init_db.py.
This helper reads the database in SQLite read-only mode and writes only ignored
API fixture JSON. It does not require historical generated audit artifacts.
"""
from datetime import datetime, timedelta
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.dont_write_bytecode = True
import app
from test_october_timetable import ADDED, BUS_FIELDS, Clock, EXPECTED_COUNTS
from monitor.generate_update_proposals import validate_output_path, write_report


def build_fixtures():
    sha = lambda name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
    before = {name: sha(name) for name in ("schedule.json", "bus.db")}
    real_connect = sqlite3.connect

    def readonly_connect(database, *args, **kwargs):
        if (isinstance(database, (str, Path)) and not str(database).startswith("file:")
                and Path(database).resolve() == app.DB_PATH.resolve()):
            database = app.DB_PATH.as_uri() + "?mode=ro&immutable=1"
            kwargs["uri"] = True
        return real_connect(database, *args, **kwargs)

    cases = []
    client = app.app.test_client()

    def capture(label, endpoint, direction, instant):
        Clock.instant = instant
        with patch.object(app, "datetime", Clock):
            response = client.get(f"{endpoint}?dir={direction}")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert Clock.requested_timezone == app.JST
        payload = response.get_json()
        assert payload["direction"] == direction
        for bus in payload.get("buses", []):
            assert set(bus) == BUS_FIELDS | ({"minutes_until"} if endpoint.endswith("next_bus") else set())
            assert bus["arrival_time"] is not None
        cases.append({"label": label, "instant_jst": instant.isoformat(), "endpoint": endpoint,
                      "direction": direction, "http_status": response.status_code, "payload": payload})
        return payload

    with patch.object(sqlite3, "connect", readonly_connect):
        for number, (direction, time, arrival, line, stop) in enumerate(ADDED, start=1):
            hour, minute = map(int, time.split(":"))
            instant = datetime(2026, 10, 13, hour, minute, tzinfo=app.JST) - timedelta(minutes=1)
            payload = capture(f"added-{number:02}", "/api/next_bus", direction, instant)
            bus = payload["buses"][0]
            assert (bus["time"], bus["arrival_time"], bus["line"], bus["stop"], bus["minutes_until"]) == (time, arrival, line, stop, 1)
            capture(f"added-timetable-{number:02}", "/api/timetable", direction, instant)
        for label, day, day_type in (("weekday", 13, "weekday"), ("saturday", 17, "weekend"),
                                     ("sunday", 18, "weekend"), ("holiday", 12, "weekend")):
            for direction in sorted(app.VALID_DIRECTIONS):
                instant = datetime(2026, 10, day, 7, 0, tzinfo=app.JST)
                table = capture(f"{label}-timetable-{direction}", "/api/timetable", direction, instant)
                assert table["day_type"] == day_type
                assert len(table["buses"]) == EXPECTED_COUNTS[direction, day_type]
                capture(f"{label}-next-{direction}", "/api/next_bus", direction, instant)
        for label, day, tomorrow, next_day_type in (("end-weekday-to-weekend", 16, 17, "weekend"),
                                                   ("end-weekend-to-weekday", 18, 19, "weekday"),
                                                   ("end-before-holiday", 11, 12, "weekend"),
                                                   ("end-after-holiday", 12, 13, "weekday")):
            for direction in sorted(app.VALID_DIRECTIONS):
                instant = datetime(2026, 10, day, 23, 59, tzinfo=app.JST)
                payload = capture(f"{label}-{direction}", "/api/next_bus", direction, instant)
                service = payload["next_service"]
                assert payload["status"] == "end"
                assert (service["date"], service["day_type"], service["days_ahead"]) == (f"2026-10-{tomorrow:02}", next_day_type, 1)
                assert service["bus"]["arrival_time"] is not None
                table = capture(f"{label}-timetable-{direction}", "/api/timetable", direction, instant)
                assert all(bus["time"] <= table["current_time"] for bus in table["buses"])
    assert before == {name: sha(name) for name in before}
    return {"base_url": "http://127.0.0.1:5013", "database_sha256": before["bus.db"],
            "schedule_sha256": before["schedule.json"],
            "source": "unchanged Flask app.test_client + controlled JST clock; updated local bus.db read-only", "cases": cases}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "monitor/generated/october-update-20261013/api-fixtures.json")
    args = parser.parse_args()
    output = validate_output_path(args.output, [Path(__file__)])
    fixtures = build_fixtures()
    write_report(output, fixtures, [Path(__file__)])
    print(json.dumps({"passed": True, "api_cases": len(fixtures["cases"]), "fixtures": str(output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
