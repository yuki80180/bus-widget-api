"""Run the route-search monitor investigation pipeline.

This is a read/compare workflow only: fetch saved research HTML, extract and
normalize records, compare with schedule.json, and print review candidates. It
does not update schedule.json, bus.db, or the production API.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MONITOR_DIR = Path(__file__).resolve().parent
DIFF_PATH = MONITOR_DIR / "debug" / "route_search_compare.json"

try:
    from .convert_route_search_extracted import ROUTE_MAP, confirmed_arrival
    from .extract_route_search_debug import extract_file, INPUT_PATTERN, parse_filename
    from .research_route_search import SEARCH_CASES
except ImportError:
    from convert_route_search_extracted import ROUTE_MAP, confirmed_arrival
    from extract_route_search_debug import extract_file, INPUT_PATTERN, parse_filename
    from research_route_search import SEARCH_CASES


def validate_fresh_capture(debug_dir: Path) -> None:
    """Fail closed rather than reporting removals from partial or stale pages."""
    summary = json.loads((debug_dir / "00_route_search_summary.json").read_text(encoding="utf-8"))
    cases = summary["cases"]
    expected_keys = {case.key for case in SEARCH_CASES}
    if len(cases) != len(expected_keys) or {case["key"] for case in cases} != expected_keys:
        raise ValueError("missing or duplicate route search cases")
    observed = set()
    for case in cases:
        next_start, total = 1, None
        route = ROUTE_MAP[case["key"]]["route"]
        seen_trips = set()
        if case.get("pagination_stop_reason") == "page_fetch_failed":
            raise ValueError(f'{case["key"]}: page fetch failed')
        if not case["pages"]:
            raise ValueError(f'{case["key"]}: no result pages')
        for index, page in enumerate(case["pages"], 1):
            record = page.get("result_range") or {}
            start, end, current_total = (record.get(k) for k in ("start", "end", "total"))
            path = Path(page["response_file"]).resolve()
            if (page.get("page_index") != index or not page.get("advanced")
                    or any(type(v) is not int for v in (start, end, current_total))
                    or start != next_start or not start <= end <= current_total
                    or (total is not None and current_total != total)
                    or path.parent != debug_dir.resolve() or path in observed
                    or parse_filename(path) != (case["key"], index)):
                raise ValueError(f'{case["key"]}: invalid or incomplete page range')
            rows = extract_file(path)
            if len(rows) != end - start + 1:
                raise ValueError(f'{case["key"]}: parser count does not match official range')
            for row in rows:
                pole = row.get("arrive_pole" if route == "to_uni" else "depart_pole")
                trip = (row.get("depart_time"), row.get("line"), pole)
                if (not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", trip[0] or "")
                        or not trip[1] or not confirmed_arrival(row, route) or trip in seen_trips):
                    raise ValueError(f'{case["key"]}: invalid or duplicate official trip on page {index}')
                seen_trips.add(trip)
            total, next_start = current_total, end + 1
            observed.add(path)
        if total is None or next_start != total + 1:
            raise ValueError(f'{case["key"]}: incomplete official result set')
    if observed != {p.resolve() for p in debug_dir.glob(INPUT_PATTERN)}:
        raise ValueError("unlisted/stale route search response pages")


def script_path(name: str) -> str:
    return str(Path("monitor") / name)


def run_step(command: list[str]) -> int:
    display_command = " ".join(command)
    print(f"\n$ {display_command}", flush=True)
    completed = subprocess.run(command, cwd=PROJECT_ROOT)
    return completed.returncode


def run_pipeline(*, skip_fetch: bool) -> int:
    steps: list[list[str]] = []

    if not skip_fetch:
        code = run_step([sys.executable, script_path("research_route_search.py")])
        if code:
            return code
        try:
            validate_fresh_capture(MONITOR_DIR / "debug")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"ERROR: incomplete official timetable capture: {exc}", file=sys.stderr)
            return 1

    steps.extend(
        [
            [sys.executable, script_path("extract_route_search_debug.py")],
            [sys.executable, script_path("convert_route_search_extracted.py")],
            [sys.executable, script_path("compare_route_search_normalized.py")],
            [sys.executable, script_path("print_route_search_candidates.py")],
        ]
    )

    for command in steps:
        return_code = run_step(command)
        if return_code != 0:
            return return_code

    return 0


def load_diff_summary(path: Path) -> dict[str, object]:
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def count_summary_value(summary: dict[str, object], key: str) -> int:
    value = summary.get(key, 0)
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


def print_summary(diff: dict[str, object]) -> tuple[int, ...]:
    summary = diff.get("summary", {})
    if not isinstance(summary, dict):
        summary = {}

    added_count = count_summary_value(summary, "added_count")
    removed_count = count_summary_value(summary, "removed_count")
    line_only_count = count_summary_value(summary, "line_only_count")
    time_change_candidate_count = count_summary_value(summary, "time_change_candidate_count")
    arrival_count = count_summary_value(summary, "arrival_time_change_count")

    print("\n== Route search summary ==")
    if not (added_count or removed_count or line_only_count or time_change_candidate_count or arrival_count):
        print("差分なし")
        return added_count, removed_count, line_only_count, time_change_candidate_count, arrival_count

    print(f"added: {added_count}")
    print(f"removed: {removed_count}")
    print(f"line_only: {line_only_count}")
    print(f"time_change_candidates: {time_change_candidate_count}")
    print(f"arrival_time_changes: {arrival_count}")

    return added_count, removed_count, line_only_count, time_change_candidate_count, arrival_count


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run route-search fetch/extract/compare checks without updating schedule data."
    )
    parser.add_argument(
        "--skip-fetch",
        action="store_true",
        help="Skip research_route_search.py and use already saved HTML files.",
    )
    parser.add_argument(
        "--fail-on-diff",
        action="store_true",
        help="Exit with code 2 when any route-search difference or review candidate is present.",
    )
    args = parser.parse_args()

    return_code = run_pipeline(skip_fetch=args.skip_fetch)
    if return_code != 0:
        return return_code

    diff = load_diff_summary(DIFF_PATH)
    counts = print_summary(diff)

    if args.fail_on_diff and any(counts):
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
