"""Offline tests. No external HTTP, real Discord requests or production DB writes."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from email.message import Message
from email.utils import format_datetime
from http.client import IncompleteRead
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import socket
import ssl
import unittest
from unittest.mock import MagicMock, Mock, call, patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

from monitor import fetch_schedule as schedule
from monitor import official_http
from monitor import research_route_search as route
from monitor import run_automated_monitor as auto
from monitor import run_check

ROOT = Path(__file__).resolve().parents[1]
REQUEST = Request("https://example.invalid/timetable/pathway.php")


def response(text="正常な時刻表"):
    mock = MagicMock()
    headers = Message()
    headers["Content-Type"] = "text/html; charset=utf-8"
    mock.__enter__.return_value.headers = headers
    mock.__enter__.return_value.read.return_value = text.encode()
    mock.__enter__.return_value.getcode.return_value = 204
    return mock


def http_error(status, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return HTTPError(REQUEST.full_url, status, "simulated", headers, BytesIO(b"test"))


class OfficialHttpTests(unittest.TestCase):
    def setUp(self):
        self.open = Mock()
        self.addCleanup(patch.stopall)
        self.sleep = patch.object(official_http.time, "sleep").start()
        self.logs = StringIO()

    def read(self, *outcomes):
        self.open.open.side_effect = outcomes
        with redirect_stderr(self.logs):
            return official_http.read_official_text(self.open, REQUEST)

    def test_success_no_retry(self):
        self.assertEqual(self.read(response()), "正常な時刻表")
        self.open.open.assert_called_once_with(REQUEST, timeout=30)
        self.sleep.assert_not_called()

    def test_timeout_recovers_after_two_retries(self):
        self.assertEqual(self.read(URLError(TimeoutError()), TimeoutError(), response()), "正常な時刻表")
        self.assertEqual(self.open.open.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(15)])
        self.assertIn("TimeoutError", self.logs.getvalue())

    def test_persistent_timeout_stops_after_three_attempts(self):
        with self.assertRaises(TimeoutError):
            self.read(TimeoutError(), TimeoutError(), TimeoutError())
        self.assertEqual(self.open.open.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(15)])

    def test_503_with_retry_after(self):
        self.assertEqual(self.read(http_error(503, "20"), response()), "正常な時刻表")
        self.sleep.assert_called_once_with(20)

    def test_429_long_delay_stops_without_ignoring_server(self):
        with self.assertRaises(HTTPError):
            self.read(http_error(429, "120"))
        self.open.open.assert_called_once()
        self.sleep.assert_not_called()

    def test_429_short_delay_respects_minimum_backoff(self):
        self.assertEqual(self.read(http_error(429, "1"), response()), "正常な時刻表")
        self.sleep.assert_called_once_with(5)

    def test_http_date_retry_after(self):
        future = datetime.now(timezone.utc) + timedelta(seconds=30)
        parsed = official_http.retry_after_seconds(format_datetime(future, usegmt=True))
        self.assertGreaterEqual(parsed, 28)
        self.assertLessEqual(parsed, 30)
        self.assertIsNone(official_http.retry_after_seconds("invalid"))

    def test_http_403_and_404_not_retried(self):
        for status in (403, 404):
            with self.subTest(status=status):
                self.open.reset_mock()
                with self.assertRaises(HTTPError):
                    self.read(http_error(status))
                self.open.open.assert_called_once()
        self.sleep.assert_not_called()

    def test_invalid_certificate_and_permanent_dns_not_retried(self):
        for cause in (ssl.SSLCertVerificationError("simulated"), socket.gaierror(socket.EAI_NONAME, "simulated")):
            with self.subTest(cause=type(cause)):
                self.open.reset_mock()
                with self.assertRaises(URLError):
                    self.read(URLError(cause))
                self.open.open.assert_called_once()
        self.sleep.assert_not_called()

    def test_transient_dns_retried(self):
        self.assertEqual(self.read(URLError(socket.gaierror(socket.EAI_AGAIN, "temporary")), response()), "正常な時刻表")
        self.sleep.assert_called_once_with(5)

    def test_incomplete_body_retried(self):
        truncated = response()
        truncated.__enter__.return_value.read.side_effect = IncompleteRead(b"partial", 5)
        self.assertEqual(self.read(truncated, response()), "正常な時刻表")
        self.sleep.assert_called_once_with(5)

    def test_both_clients_use_same_retry_and_keep_post_payload(self):
        for cls in (schedule.HokutetsuClient, route.RouteSearchClient):
            with self.subTest(client=cls):
                c = cls(base_url="https://example.invalid/timetable")
                c.opener = Mock()
                c.opener.open.side_effect = [TimeoutError(), response()]
                with redirect_stderr(self.logs):
                    self.assertEqual(c.post_text("search.php", {"query": "A B"}), "正常な時刻表")
                first, second = [x.args[0] for x in c.opener.open.call_args_list]
                self.assertIs(first, second)
                self.assertEqual(first.get_method(), "POST")
                self.assertEqual(first.data, b"query=A+B")
                self.assertEqual(first.full_url, "https://example.invalid/timetable/search.php")


class NormalCaptureGuardsTests(unittest.TestCase):
    @staticmethod
    def fetch(html):
        client = Mock()
        client.post_text.return_value = html
        return schedule.fetch_timetable(client, diaseq="123,123", teicd="123",
            pole="A", weekday="0", checkdata=["101"], labels={"101": "(33) 寺地"}, tjhseq="1")

    def test_error_html_without_table_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "Missing timetable table"):
            self.fetch("<html><title>Service temporarily unavailable</title></html>")

    def test_valid_row_accepted(self):
        html = '<table id="busstop"><tr class="busstop-time"><th>8</th><td><a value="101,0">15</a></td></tr></table>'
        self.assertEqual(self.fetch(html), [{"time":"08:15","line":"(33) 寺地","stop":"A"}])

    def test_partial_table_or_empty_pole_cannot_report_removals(self):
        for html in ('<table id="busstop"></table>',
                     '<table id="busstop"><tr class="busstop-time"><th>8</th><td><a value="101,0">15</a></td></tr>'):
            with self.subTest(html=html), self.assertRaises(RuntimeError):
                self.fetch(html)

    def test_malformed_selected_row_rejected(self):
        html = '<table id="busstop"><tr class="busstop-time"><th>8</th><td><a value="101,0"></a></td></tr></table>'
        with self.assertRaisesRegex(RuntimeError, "Invalid timetable row"):
            self.fetch(html)

    def test_known_kit_weekend_option_absent_uses_only_official_codes(self):
        source = schedule.Source("C", ("101", "103", "104", "105"))
        labels = {"103": "(33) 南部車庫", "104": "(33) 山島台四丁目", "105": "(33) 緑が丘"}
        with redirect_stderr(StringIO()) as logs:
            self.assertEqual(schedule.select_official_checkdata("to_uni", source, "2", labels), ("103","104","105"))
        self.assertIn("101", logs.getvalue())

    def test_missing_update_target_option_is_not_treated_as_removal(self):
        with self.assertRaisesRegex(RuntimeError, "manual review required"):
            schedule.select_official_checkdata("to_station", schedule.Source("B", ("201","202")), "2", {"201":"a"})

    def test_all_options_absent_fails_even_investigation_only(self):
        with self.assertRaisesRegex(RuntimeError, "manual review required"):
            schedule.select_official_checkdata("to_uni", schedule.Source("C", ("101",)), "2", {"103":"a"})

    def test_bad_destination_options_rejected(self):
        client = Mock()
        for bad in ("<html>Error</html>", "123\nnot-a-code,ABC", "123\n101,", "123\n101,abc\n101,def"):
            with self.subTest(bad=bad):
                client.post_text.return_value = bad
                with self.assertRaises(RuntimeError):
                    schedule.fetch_destination_options(client, diaseq_number="123", teicd="1", pole="C", weekday="2")

    def test_empty_entire_route_day_rejected(self):
        with patch.object(schedule, "discover_diaseq", return_value="123,123"), \
                patch.object(schedule, "resolve_stop", return_value="1"), \
                patch.object(schedule, "fetch_destination_options", return_value=("1", {k:"fixture" for k in ("101","102","103","104","105","201","202","203")})), \
                patch.object(schedule, "fetch_timetable", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "manual review required"):
                schedule.fetch_schedule()


class CompareFailureTests(unittest.TestCase):
    def test_compare_exit_one_never_consumes_saved_candidates(self):
        ok = Mock(returncode=0, stdout="", stderr="")
        failed = Mock(returncode=1, stdout="", stderr="failed comparison")
        with patch.object(run_check.subprocess, "run", side_effect=[ok, failed]) as run, \
                patch.object(run_check, "load_update_candidates") as load, \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(run_check.main(), 2)
        self.assertEqual(run.call_count, 2)
        load.assert_not_called()


class AutomatedMonitorFailureTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "last_diff_hash.txt"
        self.state.write_text("previous\n")
        self.redirect_out = StringIO()
        self.redirect_err = StringIO()
        self.original_files = {name: (ROOT / name).read_bytes() for name in ("bus.db", "schedule.json")}
        self.run = patch.object(auto, "run_monitors").start()
        self.load = patch.object(auto, "load_json").start()
        self.status = patch.object(auto, "build_status").start()
        self.read = patch.object(auto, "read_previous_fingerprint", side_effect=lambda: auto.STATE_PATH.read_text().strip()).start()
        self.state_patch = patch.object(auto, "STATE_PATH", self.state).start()
        original_save = auto.save_fingerprint
        self.save = patch.object(auto, "save_fingerprint", side_effect=lambda x: original_save(x, self.state)).start()
        self.send = patch.object(auto, "send_discord_notification").start()
        self.addCleanup(patch.stopall)
        self.status.return_value = {
            "fingerprint": "current", "has_diff": True,
            "normal_counts":{"added_count":1,"removed_count":0},
            "route_counts":{key:0 for key in auto.ROUTE_SUMMARY_KEYS},
        }

    def run_main(self):
        with redirect_stdout(self.redirect_out), redirect_stderr(self.redirect_err):
            result = auto.main()
        for name, previous in self.original_files.items():
            self.assertEqual((ROOT / name).read_bytes(), previous)
        return result

    def assert_failed_state_unchanged(self):
        self.save.assert_not_called()
        self.assertEqual(self.state.read_text(), "previous\n")

    def test_fetch_failure_alert_once_without_loading_stale_data(self):
        self.run.side_effect = auto.MonitorError("Run schedule monitor failed with exit code 2")
        self.assertEqual(self.run_main(), 1)
        self.load.assert_not_called()
        self.status.assert_not_called()
        self.send.assert_called_once()
        message = self.send.call_args.args[0]
        self.assertIn("監視エラー", message)
        self.assertIn("判定できていません", message)
        self.assertNotIn("【バス時刻表変更候補】", message)
        self.assert_failed_state_unchanged()

    def test_branch_dry_run_compares_without_production_state_or_webhook(self):
        with redirect_stdout(self.redirect_out):
            self.assertEqual(auto.main(dry_run=True), 0)
        self.status.assert_called_once()
        self.send.assert_not_called()
        self.read.assert_not_called()
        self.assert_failed_state_unchanged()

    def test_branch_dry_run_still_fails_on_unavailable_data(self):
        self.run.side_effect = auto.MonitorError("timeout")
        with redirect_stderr(self.redirect_err):
            self.assertEqual(auto.main(dry_run=True), 1)
        self.load.assert_not_called()
        self.send.assert_not_called()
        self.read.assert_not_called()
        self.assert_failed_state_unchanged()

    def test_bad_result_alerts_once_and_never_uses_diff(self):
        self.load.side_effect = auto.MonitorError("invalid JSON")
        self.assertEqual(self.run_main(), 1)
        self.send.assert_called_once()
        self.assertIn("取得結果の検証・差分計算", self.send.call_args.args[0])
        self.assert_failed_state_unchanged()

    def test_failed_error_notification_still_nonzero(self):
        self.run.side_effect = auto.MonitorError("fetch failed")
        self.send.side_effect = auto.MonitorError("webhook unavailable")
        self.assertEqual(self.run_main(), 1)
        self.send.assert_called_once()
        self.assertIn("not sent", self.redirect_err.getvalue())
        self.assert_failed_state_unchanged()

    def test_changed_diff_sends_original_type_and_saves(self):
        self.assertEqual(self.run_main(), 0)
        self.send.assert_called_once()
        self.assertIn("【バス時刻表変更候補】", self.send.call_args.args[0])
        self.assertEqual(self.state.read_text(), "current\n")

    def test_unchanged_diff_sends_nothing(self):
        self.status.return_value["fingerprint"] = "previous"
        self.assertEqual(self.run_main(), 0)
        self.send.assert_not_called()
        self.assertEqual(self.state.read_text(), "previous\n")

    def test_no_diff_sends_nothing(self):
        self.status.return_value["has_diff"] = False
        self.assertEqual(self.run_main(), 0)
        self.send.assert_not_called()
        self.assertEqual(self.state.read_text(), "current\n")

    def test_diff_notification_failure_does_not_attempt_another_notification(self):
        self.send.side_effect = auto.MonitorError("webhook unavailable")
        self.assertEqual(self.run_main(), 1)
        self.send.assert_called_once()
        self.assert_failed_state_unchanged()


class DiscordTransportTests(unittest.TestCase):
    def test_http_error_does_not_leak_response_or_webhook(self):
        secret = "fake-secret-for-test"
        url = "https://example.invalid/" + secret
        with patch.dict(auto.os.environ, {"DISCORD_WEBHOOK_URL": url}), patch.object(
            auto, "urlopen", side_effect=HTTPError(url, 403, "denied", Message(), BytesIO(secret.encode()))
        ) as mock:
            with self.assertRaises(auto.MonitorError) as cm:
                auto.send_discord_notification("test")
        self.assertNotIn(secret, str(cm.exception))
        self.assertIn("403", str(cm.exception))
        mock.assert_called_once()

    def test_timeout_attempted_once_no_retry(self):
        with patch.dict(auto.os.environ, {"DISCORD_WEBHOOK_URL": "https://example.invalid/test"}), patch.object(
            auto, "urlopen", side_effect=TimeoutError("fake-secret")
        ) as mock, self.assertRaises(auto.MonitorError) as cm:
            auto.send_discord_notification("test")
        self.assertNotIn("fake-secret", str(cm.exception))
        mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
