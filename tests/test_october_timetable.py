"""Regression checks for the reviewed October timetable and its public API."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import app
import init_db
from monitor import audit_arrival_times as audit

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_COUNTS = {("to_uni", "weekday"): 54, ("to_uni", "weekend"): 35,
                   ("to_station", "weekday"): 51, ("to_station", "weekend"): 32,
                   ("to_nakahashi", "weekday"): 24, ("to_nakahashi", "weekend"): 18}
ADDED = [("to_station", "07:25", "08:15", "(49) 泉野・金沢駅行", "B"),
         ("to_uni", "16:53", "17:31", "(49) 相木町・千代野ニュータウン行", "A"),
         ("to_uni", "19:46", "20:13", "(33) 寺地・南部車庫行", "C"),
         ("to_uni", "20:21", "20:47", "(33) 寺地・山島台四丁目行", "C"),
         ("to_uni", "20:41", "21:11", "(39) 泉野", "A"),
         ("to_uni", "21:31", "21:56", "(33) 寺地・南部車庫行", "C"),
         ("to_uni", "22:11", "22:36", "(33) 寺地・南部車庫行", "C")]
REMOVED = [("to_uni", "12:51", "(33) 寺地", "A"),
           ("to_uni", "16:26", "(39) 泉野", "A"),
           ("to_uni", "17:26", "(39) 泉野", "A"),
           ("to_uni", "19:36", "(33) 寺地・四十万行", "C"),
           ("to_uni", "20:11", "(33) 寺地・四十万行", "C"),
           ("to_uni", "20:41", "(33) 寺地・四十万行", "C"),
           ("to_uni", "21:26", "(33) 寺地・四十万行", "C")]
BUS_FIELDS = {"time", "arrival_time", "line", "line_number", "stop", "stop_name"}


class Clock(datetime):
    instant = datetime(2026, 10, 13, 0, 0, tzinfo=app.JST)
    requested_timezone = None

    @classmethod
    def now(cls, tz=None):
        cls.requested_timezone = tz
        return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)


class OctoberTimetableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schedule = json.loads((ROOT / "schedule.json").read_text(encoding="utf-8-sig"))
        cls.records = init_db.validate_schedule(cls.schedule)

    def setUp(self):
        self.client = app.app.test_client()

    def get_at(self, endpoint, direction, instant):
        Clock.instant = instant
        with patch.object(app, "datetime", Clock):
            response = self.client.get(f"{endpoint}?dir={direction}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(Clock.requested_timezone, app.JST)
        return response.get_json()

    def test_all_buses_match_official_evidence_and_database(self):
        evidence = json.loads((ROOT / "monitor/arrival_time_evidence.json").read_text(encoding="utf-8"))
        report = audit.audit(self.schedule, ROOT / "bus.db", evidence)
        self.assertEqual(report["errors"], [])
        self.assertEqual((report["total"], report["arrival_time_present"], report["arrival_time_null"]), (214, 214, 0))
        with closing(sqlite3.connect((ROOT / "bus.db").as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute("SELECT direction,day_type,time,line,stop,arrival_time FROM bus_schedule ORDER BY id").fetchall()
            # IDs follow production identities, independently of JSON array positions.
            self.assertCountEqual(rows, self.records)
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(conn.execute("SELECT seq FROM sqlite_sequence WHERE name='bus_schedule'").fetchone(), (218,))
            self.assertIn(("idx_bus_schedule_lookup",), conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'").fetchall())
            self.assertTrue(any(index[2] for index in conn.execute("PRAGMA index_list(bus_schedule)")))

    def test_seven_added_and_seven_removed_are_exact(self):
        departures = {(r, d, b["time"], b["line"], b["stop"]) for r, days in self.schedule.items() for d, buses in days.items() for b in buses}
        for direction, time, arrival, line, stop in ADDED:
            buses = [b for b in self.schedule[direction]["weekday"] if (b["time"], b["line"], b["stop"]) == (time, line, stop)]
            self.assertEqual(buses, [{"time": time, "arrival_time": arrival, "line": line, "stop": stop}])
        for direction, time, line, stop in REMOVED:
            self.assertNotIn((direction, "weekday", time, line, stop), departures)

    def test_real_updated_timetable_weekday_saturday_sunday_and_holiday(self):
        for date, expected_day in ((13, "weekday"), (17, "weekend"), (18, "weekend"), (12, "weekend")):
            for direction in app.VALID_DIRECTIONS:
                with self.subTest(date=date, direction=direction):
                    data = self.get_at("/api/timetable", direction, datetime(2026, 10, date, 7, 0, tzinfo=app.JST))
                    self.assertEqual((data["date"], data["day_type"], data["current_time"]), (f"2026-10-{date:02}", expected_day, "07:00"))
                    self.assertEqual(len(data["buses"]), EXPECTED_COUNTS[direction, expected_day])
                    self.assertTrue(all(set(b) == BUS_FIELDS for b in data["buses"]))
                    self.assertEqual([{k: b[k] for k in ("time", "arrival_time", "line", "stop")} for b in data["buses"]],
                                     sorted(self.schedule[direction][expected_day], key=lambda b: b["time"]))

    def test_added_buses_are_next_bus_with_arrival_and_countdown(self):
        for direction, time, arrival, line, stop in ADDED:
            hour, minute = map(int, time.split(":"))
            instant = datetime(2026, 10, 13, hour, minute, tzinfo=app.JST) - timedelta(minutes=1)
            data = self.get_at("/api/next_bus", direction, instant)
            self.assertEqual(data["status"], "success")
            self.assertEqual((data["buses"][0]["time"], data["buses"][0]["arrival_time"], data["buses"][0]["line"], data["buses"][0]["stop"]), (time, arrival, line, stop))
            self.assertEqual(data["buses"][0]["minutes_until"], 1)
            self.assertTrue(all(set(b) == BUS_FIELDS | {"minutes_until"} for b in data["buses"]))

    def test_jst_midnight_switch_uses_japanese_date(self):
        for instant, expected_date, expected_day in ((datetime(2026, 10, 12, 14, 59, tzinfo=timezone.utc), "2026-10-12", "weekend"),
                                                    (datetime(2026, 10, 12, 15, 0, tzinfo=timezone.utc), "2026-10-13", "weekday")):
            data = self.get_at("/api/timetable", "to_station", instant)
            self.assertEqual((data["date"], data["day_type"]), (expected_date, expected_day))

    def test_end_of_service_uses_next_day_buses_for_every_direction(self):
        for current, tomorrow, day in ((16, 17, "weekend"), (18, 19, "weekday"), (11, 12, "weekend"), (12, 13, "weekday")):
            for direction in app.VALID_DIRECTIONS:
                data = self.get_at("/api/next_bus", direction, datetime(2026, 10, current, 23, 59, tzinfo=app.JST))
                self.assertEqual(data["status"], "end")
                service = data["next_service"]
                self.assertEqual((service["date"], service["day_type"], service["days_ahead"]), (f"2026-10-{tomorrow:02}", day, 1))
                first = min(self.schedule[direction][day], key=lambda b: b["time"])
                self.assertEqual({k: service["bus"][k] for k in ("time", "arrival_time", "line", "stop")}, first)
                self.assertEqual(set(service["bus"]), BUS_FIELDS)

    def test_simultaneous_departures_preserve_both_buses_and_stable_order(self):
        data = self.get_at("/api/next_bus", "to_station", datetime(2026, 10, 13, 12, 5, tzinfo=app.JST))
        self.assertEqual([(b["time"], b["arrival_time"], b["line"], b["stop"]) for b in data["buses"][:2]],
                         [("12:06", "12:42", "(33) 寺地", "D"), ("12:06", "12:41", "(39) 泉野", "B")])

    def test_regular_rebuild_is_repeatable_and_enforces_existing_constraints(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bus.db"
            snapshots = []
            with patch.object(init_db, "DB_PATH", path):
                for _ in range(2):
                    init_db.initialize_database(self.records)
                    with closing(sqlite3.connect(path)) as conn:
                        snapshots.append(conn.execute("SELECT * FROM bus_schedule ORDER BY id").fetchall())
                        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                        self.assertEqual(conn.execute("SELECT COUNT(*) FROM bus_schedule WHERE direction='to_station' AND day_type='weekday' AND time='12:06'").fetchone(), (2,))
                        indexes = conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
                        self.assertIn(("idx_bus_schedule_lookup",), indexes)
                        with self.assertRaises(sqlite3.IntegrityError):
                            conn.execute("INSERT INTO bus_schedule(direction,day_type,time,line,stop,arrival_time) VALUES(?,?,?,?,?,?)", self.records[0])
                        with self.assertRaises(sqlite3.IntegrityError):
                            conn.execute("INSERT INTO bus_schedule(direction,day_type,time,line,stop) VALUES(NULL,'weekday','12:00','test','B')")
                        conn.rollback()
            self.assertEqual(snapshots[0], snapshots[1])
            self.assertEqual([row[0] for row in snapshots[0]], list(range(1, 215)))
