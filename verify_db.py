"""Read-only build gate for the committed timetable; never regenerate IDs."""
from collections import Counter
from contextlib import closing
import sqlite3
from pathlib import Path

from init_db import DB_PATH, SCHEDULE_PATH, VALID_DIRECTIONS, VALID_DAY_TYPES, validate_schedule
import json


def verify_database(db_path=DB_PATH, schedule_path=SCHEDULE_PATH):
    expected = validate_schedule(json.loads(Path(schedule_path).read_text(encoding="utf-8-sig")))
    groups = {(row[0], row[1]) for row in expected}
    if groups != {(d, day) for d in VALID_DIRECTIONS for day in VALID_DAY_TYPES}:
        raise ValueError("schedule must have data for every direction and day type")
    with closing(sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        actual = conn.execute(
            "SELECT direction,day_type,time,line,stop,arrival_time FROM bus_schedule"
        ).fetchall()
    if Counter(expected) != Counter(actual):
        raise ValueError("committed database does not match schedule.json")
    return len(expected)


if __name__ == "__main__":
    print(f"Verified {verify_database()} bus records; database unchanged.")
