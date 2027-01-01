import json
import sqlite3
import shutil
import tempfile
import unittest
from datetime import date, datetime, timezone
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import app
from verify_db import verify_database


ROOT = Path(__file__).resolve().parents[1]


class CalendarAndReadinessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "bus.db"
        shutil.copyfile(ROOT / "bus.db", self.db)
        db_patch = patch.object(app, "DB_PATH", self.db)
        db_patch.start()
        self.addCleanup(db_patch.stop)
        self.client = app.app.test_client()

    def test_confirmed_year_end_bounds(self):
        for value, expected in (
            (date(2026, 12, 28), "weekday"), (date(2026, 12, 29), "weekend"),
            (date(2026, 12, 30), "weekend"), (date(2026, 12, 31), "weekend"),
            (date(2027, 1, 1), "weekend"), (date(2027, 1, 2), "weekend"),
            (date(2027, 1, 3), "weekend"), (date(2027, 1, 4), "weekday"),
            (date(2027, 12, 30), "weekday"), (date(2027, 8, 13), "weekday"),
        ):
            with self.subTest(value=value):
                self.assertEqual(app.get_service_day_type(value), expected)

    def test_jst_midnight_for_all_api_directions(self):
        class Clock(datetime):
            instant = datetime(2026, 12, 28, 14, 59, tzinfo=timezone.utc)

            @classmethod
            def now(cls, tz=None):
                return cls.instant.astimezone(tz)

        for instant, expected_date, expected_day in [
            (datetime(2026, 12, 28, 14, 59, tzinfo=timezone.utc), "2026-12-28", "weekday"),
            (datetime(2026, 12, 28, 15, 0, tzinfo=timezone.utc), "2026-12-29", "weekend"),
            (datetime(2027, 1, 3, 15, 0, tzinfo=timezone.utc), "2027-01-04", "weekday"),
        ]:
            Clock.instant = instant
            with patch.object(app, "datetime", Clock):
                for direction in sorted(app.VALID_DIRECTIONS):
                    for endpoint in ("next_bus", "timetable"):
                        with self.subTest(direction=direction, endpoint=endpoint, instant=instant):
                            response = self.client.get(f"/api/{endpoint}?dir={direction}")
                            self.assertEqual(response.status_code, 200)
                            data = response.get_json()
                            self.assertEqual(data["day_type"], expected_day)
                            if endpoint == "timetable":
                                self.assertEqual(data["date"], expected_date)

    def test_end_of_service_crosses_into_holiday_schedule(self):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 28, 23, 59, tzinfo=tz)

        with patch.object(app, "datetime", Clock):
            for direction in app.VALID_DIRECTIONS:
                response = self.client.get(f"/api/next_bus?dir={direction}")
                self.assertEqual(response.status_code, 200)
                service = response.get_json()["next_service"]
                self.assertEqual((service["date"], service["day_type"]), ("2026-12-29", "weekend"))

    def test_ready_and_liveness_preserve_response_contract(self):
        before = self.db.read_bytes()
        self.assertEqual(self.client.get("/healthz").get_json(), {"status": "ok"})
        response = self.client.get("/readyz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "ok"})
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(self.db.read_bytes(), before)

    def test_database_connection_is_read_only(self):
        with closing(app.get_db_connection()) as conn:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DELETE FROM bus_schedule")

    def test_missing_db_readiness_without_creating_file(self):
        self.db.unlink()
        self.assertEqual(self.client.get("/readyz").status_code, 503)
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertFalse(self.db.exists())

    def test_missing_group_and_corrupt_db(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DELETE FROM bus_schedule WHERE direction='to_uni' AND day_type='weekday'")
        self.assertEqual(self.client.get("/readyz").status_code, 503)
        self.db.write_bytes(b"invalid sqlite file")
        self.assertEqual(self.client.get("/readyz").status_code, 503)

    def test_build_read_only_verification_rejects_mismatch(self):
        before = self.db.read_bytes()
        self.assertEqual(verify_database(self.db, ROOT / "schedule.json"), 214)
        self.assertEqual(before, self.db.read_bytes())
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DELETE FROM bus_schedule WHERE id=1")
        modified = self.db.read_bytes()
        with self.assertRaisesRegex(ValueError, "does not match"):
            verify_database(self.db, ROOT / "schedule.json")
        self.assertEqual(self.db.read_bytes(), modified)
