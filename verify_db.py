"""Read-only build gate for the committed timetable; never regenerate IDs."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from pathlib import Path

from init_db import DB_PATH, SCHEDULE_PATH, VALID_DIRECTIONS, VALID_DAY_TYPES, validate_schedule


EVIDENCE = Path(__file__).resolve().parent / "monitor" / "arrival_time_evidence_20261231.json"


def verify_database(db_path=DB_PATH, schedule_path=SCHEDULE_PATH):
    expected = validate_schedule(json.loads(Path(schedule_path).read_text(encoding="utf-8-sig")))
    groups = {(row[0], row[1]) for row in expected}
    if groups != {(d, day) for d in VALID_DIRECTIONS for day in VALID_DAY_TYPES}:
        raise ValueError("schedule must have data for every direction and day type")
    with closing(sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        rows = conn.execute(
            "SELECT id,direction,day_type,time,line,stop,arrival_time FROM bus_schedule ORDER BY id"
        ).fetchall()
    if Counter(expected) != Counter(row[1:] for row in rows):
        raise ValueError("committed database does not match schedule.json")
    # The schedule contains no IDs. A rebuild in array order can pass the
    # multiset check while changing IDs and simultaneous-departure ordering.
    digest = json.loads(EVIDENCE.read_text(encoding="utf-8"))["candidate_db_rows_digest"]
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if sha256(payload).hexdigest() != digest:
        raise ValueError("database including IDs does not match the reviewed release evidence")
    return len(expected)


if __name__ == "__main__":
    print(f"Verified {verify_database()} bus records; database unchanged.")
