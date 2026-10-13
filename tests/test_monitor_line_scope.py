"""Offline regression coverage for the confirmed weekday KIT B line 49 scope."""

import copy
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from monitor import compare_route_search_normalized as normalized
from monitor import compare_schedule as normal
from monitor import run_automated_monitor as automated
from monitor import run_route_search_check as runner


ROOT = Path(__file__).resolve().parents[1]


def bus(time="07:25", arrival="08:15", line="(49) 泉野・金沢駅行", stop="B"):
    return {"time": time, "arrival_time": arrival, "line": line, "stop": stop}


def schedule(rows, route="to_station", day="weekday"):
    return {route: {day: rows}}


def route_comparison(old, new, route="to_station", day="weekday"):
    detail = normalized.compare_day(
        normalized.filter_excluded_records(old, route, day),
        normalized.filter_excluded_records(new, route, day),
    )
    return {
        "routes": {route: {day: detail}},
        "summary": {key: detail[key] for key in automated.ROUTE_SUMMARY_KEYS},
    }


class MonitorLineScopeTests(unittest.TestCase):
    def test_confirmed_scope_reuses_line_normalization_and_does_not_pin_times(self):
        for label in ("49", "(49) 泉野・金沢駅行", "（49） 泉野", " ( 49 ) 泉野 "):
            for departure, arrival in (("07:25", "08:15"), ("07:35", "08:24")):
                with self.subTest(label=label, departure=departure):
                    row = bus(departure, arrival, label)
                    self.assertTrue(normalized.is_monitored_station_line49("to_station", "weekday", row))
                    self.assertFalse(normal.is_excluded_bus("to_station", row, day_type="weekday"))

    def test_confirmed_addition_reaches_normal_diff_and_update_candidates(self):
        diff = normal.compare(schedule([]), schedule([bus()]))
        self.assertTrue(diff["changed"])
        self.assertEqual(diff["routes"]["to_station"]["weekday"]["added"], [bus()])
        candidates = normal.build_update_candidates(diff)
        self.assertEqual(candidates["summary"], {"added_count": 1, "removed_count": 0})
        self.assertEqual(candidates["routes"]["to_station"]["weekday"]["added"], [bus()])

    def test_confirmed_removal_reaches_normal_diff_and_update_candidates(self):
        diff = normal.compare(schedule([bus()]), schedule([]))
        candidates = normal.build_update_candidates(diff)
        self.assertEqual(candidates["summary"], {"added_count": 0, "removed_count": 1})
        self.assertEqual(candidates["routes"]["to_station"]["weekday"]["removed"], [bus()])

    def test_confirmed_addition_and_removal_reach_normalized_comparison(self):
        for old, new, key in (([], [bus()], "added"), ([bus()], [], "removed")):
            with self.subTest(key=key):
                comparison = route_comparison(old, new)
                self.assertEqual(comparison["summary"][key + "_count"], 1)
                self.assertEqual(comparison["routes"]["to_station"]["weekday"][key], [bus()])

    def test_unchanged_confirmed_trip_has_no_diff_and_is_counted(self):
        self.assertIsNone(normal.compare_target_day("to_station", [bus()], [bus()], day_type="weekday"))
        detail = route_comparison([bus()], [bus()])["routes"]["to_station"]["weekday"]
        self.assertEqual((detail["existing_count"], detail["route_search_count"]), (1, 1))
        for key in automated.ROUTE_SUMMARY_KEYS:
            self.assertEqual(detail[key], 0)

    def test_number_and_description_forms_match_without_line_only_diff(self):
        detail = route_comparison([bus()], [bus(line="49")])["routes"]["to_station"]["weekday"]
        self.assertEqual(detail["line_only"], [])
        self.assertEqual(detail["arrival_time_changes"], [])

    def test_line_only_change_on_confirmed_scope_is_visible(self):
        other = bus(line="(39) 泉野")
        normal_detail = normal.compare_target_day("to_station", [bus()], [other], day_type="weekday")
        self.assertEqual(len(normal_detail["line_differences"]), 1)
        self.assertEqual(normal_detail["added"], [])
        self.assertEqual(normal_detail["removed"], [])
        normalized_detail = route_comparison([bus()], [other])["routes"]["to_station"]["weekday"]
        self.assertEqual(normalized_detail["line_only_count"], 1)

    def test_arrival_change_is_visible_and_missing_source_does_not_erase_it(self):
        comparison = route_comparison([bus()], [bus(arrival="08:20")])
        detail = comparison["routes"]["to_station"]["weekday"]
        self.assertEqual(detail["arrival_time_change_count"], 1)
        self.assertEqual(detail["arrival_time_changes"][0]["route_search_item"]["arrival_time"], "08:20")
        self.assertEqual(detail["added_count"] + detail["removed_count"], 0)
        absent = route_comparison([bus()], [bus(arrival=None)])
        self.assertEqual(absent["summary"]["arrival_time_change_count"], 0)

    def test_departure_move_detects_both_sides_and_time_change_candidate(self):
        moved = bus(time="07:35", arrival="08:25")
        diff = normal.compare(schedule([bus()]), schedule([moved]))
        self.assertEqual(normal.build_update_candidates(diff)["summary"], {"added_count": 1, "removed_count": 1})
        detail = route_comparison([bus()], [moved])["routes"]["to_station"]["weekday"]
        self.assertEqual((detail["added_count"], detail["removed_count"], detail["time_change_candidate_count"]), (1, 1, 1))
        pair = detail["time_change_candidates"][0]
        self.assertEqual((pair["old_time"], pair["new_time"]), ("07:25", "07:35"))

    def test_same_time_different_pole_and_line_both_remain(self):
        peer = bus(line="(33) 寺地", stop="D", arrival="08:01")
        diff = normal.compare(schedule([]), schedule([bus(), peer]))
        added = normal.build_update_candidates(diff)["routes"]["to_station"]["weekday"]["added"]
        self.assertCountEqual(added, [bus(), peer])
        detail = route_comparison([], [bus(), peer])["routes"]["to_station"]["weekday"]
        self.assertEqual(detail["route_search_count"], 2)
        self.assertCountEqual(detail["added"], [bus(), peer])

    def test_same_time_same_pole_peer_line_difference_is_not_hidden_by_included_49(self):
        old_peer = bus(line="(33) 寺地")
        new_peer = bus(line="(34) 久安")
        detail = normal.compare_target_day("to_station", [bus(), old_peer], [bus(), new_peer], day_type="weekday")
        self.assertEqual(len(detail["line_differences"]), 1)
        detail = route_comparison([bus(), old_peer], [bus(), new_peer])["routes"]["to_station"]["weekday"]
        self.assertEqual(detail["line_only_count"], 1)

    def test_normal_legacy_exclusions_still_apply_outside_confirmed_scope(self):
        cases = (
            ("weekday", bus(line="(49/39) 泉野・金沢駅行")),
            ("weekday", bus(line="49/39")),
            ("weekday", bus(stop="D")),
            ("weekend", bus()),
            (None, bus()),
            ("unknown", bus()),
        )
        for day, row in cases:
            with self.subTest(day=day, row=row):
                self.assertTrue(normal.is_excluded_bus("to_station", row, day_type=day))
                self.assertIsNone(normal.compare_target_day("to_station", [], [row], day_type=day))
                self.assertIsNone(normal.compare_target_day("to_station", [row], [], day_type=day))

    def test_normal_mixed_line_group_keeps_legacy_line_only_suppression(self):
        mixed = bus(line="(49/39) 泉野・金沢駅行")
        other = bus(line="(39) 泉野")
        self.assertIsNone(normal.compare_target_day("to_station", [mixed], [other], day_type="weekday"))

    def test_normalized_scope_exterior_retains_its_original_policy(self):
        cases = (
            ("to_station", "weekday", bus(stop="D"), False),
            ("to_station", "weekday", bus(line="(49/39) 泉野"), True),
            ("to_station", "weekend", bus(), True),
            ("to_station", "unknown", bus(), True),
            ("to_uni", "weekday", bus(stop="A"), True),
            ("to_nakahashi", "weekday", bus(), True),
            ("to_station", "weekday", bus(line="(149) 泉野"), True),
        )
        for route, day, row, included in cases:
            with self.subTest(route=route, day=day, row=row):
                filtered = normalized.filter_excluded_records([row], route, day)
                self.assertEqual(filtered, [row] if included else [])

    def test_non_49_and_other_directions_keep_normal_behavior(self):
        for route in ("to_station", "to_nakahashi"):
            for day in ("weekday", "weekend"):
                for row in (bus(line="(149) 泉野"), bus(line="(39) 泉野")):
                    with self.subTest(route=route, day=day, line=row["line"]):
                        self.assertFalse(normal.is_excluded_bus(route, row, day_type=day))
                        diff = normal.compare(schedule([], route, day), schedule([row], route, day))
                        self.assertEqual(normal.build_update_candidates(diff)["summary"]["added_count"], 1)
        uni = normal.compare(schedule([], "to_uni"), schedule([bus(stop="A")], "to_uni"))
        self.assertFalse(uni["changed"])
        self.assertEqual(uni["routes"], {})
        self.assertIn("to_uni", uni["investigation_only"])
        self.assertFalse(normal.is_excluded_bus("to_nakahashi", bus(), day_type="weekday"))

    def test_legacy_direct_call_without_day_type_remains_conservative(self):
        self.assertTrue(normal.is_excluded_bus("to_station", bus()))
        self.assertEqual(normal.filter_excluded_buses("to_station", [bus()]), [])
        self.assertIsNone(normal.compare_target_day("to_station", [], [bus()]))

    def test_candidate_filter_propagates_day_type_and_preserves_scope_exterior(self):
        diff = {"routes": {"to_station": {
            "weekday": {"added": [bus(), bus(stop="D"), bus(line="49/39")], "removed": []},
            "weekend": {"added": [bus()], "removed": []},
        }}}
        candidates = normal.build_update_candidates(diff)
        self.assertEqual(candidates["summary"]["added_count"], 1)
        self.assertEqual(candidates["routes"]["to_station"], {"weekday": {"added": [bus()], "removed": []}})

    def test_build_comparison_filters_both_sides_using_confirmed_scope(self):
        source = {"grouped": schedule([bus(line="49")])}
        with patch.object(normalized, "load_json", side_effect=[schedule([bus()]), source]):
            comparison = normalized.build_comparison(Path("saved-schedule.json"), Path("saved-source.json"))
        detail = comparison["routes"]["to_station"]["weekday"]
        self.assertEqual((detail["existing_count"], detail["route_search_count"]), (1, 1))
        self.assertEqual(sum(comparison["summary"].values()), 0)

    def test_confirmed_diffs_change_fingerprint_and_fail_on_diff_without_io(self):
        empty_normal = {"routes": {}, "summary": {"added_count": 0, "removed_count": 0}}
        unchanged = route_comparison([bus()], [bus()])
        initial = automated.build_status(empty_normal, unchanged)
        self.assertFalse(initial["has_diff"])
        for old, new in (([], [bus()]), ([bus()], []), ([bus()], [bus(arrival="08:20")])):
            with self.subTest(old=old, new=new):
                comparison = route_comparison(old, new)
                status = automated.build_status(empty_normal, comparison)
                self.assertTrue(status["has_diff"])
                self.assertNotEqual(status["fingerprint"], initial["fingerprint"])
                with patch.object(sys, "argv", ["runner", "--skip-fetch", "--fail-on-diff"]), \
                        patch.object(runner, "run_pipeline", return_value=0), \
                        patch.object(runner, "load_diff_summary", return_value=comparison), \
                        patch("builtins.print"):
                    self.assertEqual(runner.main(), 2)
        with patch.object(sys, "argv", ["runner", "--skip-fetch", "--fail-on-diff"]), \
                patch.object(runner, "run_pipeline", return_value=0), \
                patch.object(runner, "load_diff_summary", return_value=unchanged), \
                patch("builtins.print"):
            self.assertEqual(runner.main(), 0)

    def test_policy_and_input_data_are_not_mutated(self):
        policy = copy.deepcopy((normal.EXCLUDED_LINE_NUMBERS_BY_ROUTE, normalized.EXCLUDED_NORMALIZED_LINES))
        rows = [bus(), bus(line="49/39"), bus(stop="D")]
        before = copy.deepcopy(rows)
        normal.filter_excluded_buses("to_station", rows, day_type="weekday")
        normalized.filter_excluded_records(rows, "to_station", "weekday")
        self.assertEqual(rows, before)
        self.assertEqual((normal.EXCLUDED_LINE_NUMBERS_BY_ROUTE, normalized.EXCLUDED_NORMALIZED_LINES), policy)

    def test_direct_script_imports_remain_usable(self):
        for filename in ("compare_schedule.py", "compare_route_search_normalized.py"):
            with self.subTest(filename=filename):
                result = subprocess.run(
                    [sys.executable, "-B", str(ROOT / "monitor" / filename), "--help"],
                    cwd=ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage:", result.stdout)


if __name__ == "__main__":
    unittest.main()
