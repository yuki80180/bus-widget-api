"""Release preflight tests. Operate on disposable DB copies and mocked sockets."""
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import socket
import sqlite3
import ssl
import tempfile
import unittest
from unittest.mock import patch

import init_db
from monitor import diagnose_official as probe
from verify_db import verify_database


class ReleaseDatabaseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "bus.db"
        shutil.copyfile(init_db.DB_PATH, self.db)
        self.original = self.db.read_bytes()

    def cli(self, *args):
        with patch.object(init_db, "DB_PATH", self.db), patch("sys.argv", ["init_db.py", *args]), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            init_db.main()

    def test_legacy_build_command_is_read_only_on_repeated_builds(self):
        for _ in range(2):
            self.cli()
            self.assertEqual(self.db.read_bytes(), self.original)

    def test_missing_release_db_is_never_generated(self):
        self.db.unlink()
        with self.assertRaises(sqlite3.OperationalError):
            self.cli()
        self.assertFalse(self.db.exists())

    def test_id_only_change_is_rejected_without_repair(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE bus_schedule SET id=999 WHERE id=218")
        changed = self.db.read_bytes()
        with self.assertRaisesRegex(ValueError, "including IDs"):
            self.cli()
        self.assertEqual(self.db.read_bytes(), changed)

    def test_rebuild_requires_a_separate_new_file(self):
        copy = self.db.with_name("test.db")
        self.cli("--build-copy", str(copy))
        with self.assertRaisesRegex(ValueError, "including IDs"):
            verify_database(copy)
        with self.assertRaises(FileExistsError):
            self.cli("--build-copy", str(copy))
        with self.assertRaises(SystemExit):
            self.cli("--build-copy", str(self.db))
        self.assertEqual(self.db.read_bytes(), self.original)


class ConnectivityTests(unittest.TestCase):
    def setUp(self):
        self.dns = self.start("socket.getaddrinfo")
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443))]
        self.raw = self.start("socket.socket").return_value.__enter__.return_value
        self.context = self.start("ssl.create_default_context").return_value
        self.http = self.start("monitor.diagnose_official.HTTPSConnection").return_value
        self.response = self.http.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.read.return_value = b'<input name="diaseq">'

    def start(self, name):
        p = patch(name)
        self.addCleanup(p.stop)
        return p.start()

    def check(self, code, stage):
        with redirect_stdout(StringIO()) as logs:
            self.assertEqual(probe.diagnose(), code)
        self.assertIn("stage=" + stage, logs.getvalue().splitlines()[-1])
        self.assertNotIn("sensitive", logs.getvalue())

    def test_dns_error_stops_before_connection(self):
        self.dns.side_effect = socket.gaierror("sensitive")
        self.check(1, "dns")
        self.raw.connect.assert_not_called()

    def test_only_tcp_timeout_selects_comparison(self):
        self.raw.connect.side_effect = TimeoutError("sensitive")
        self.check(2, "tcp")
        self.raw.connect.assert_called_once()
        self.context.wrap_socket.assert_not_called()

    def test_untrusted_tls_is_never_bypassed(self):
        self.context.wrap_socket.side_effect = ssl.SSLCertVerificationError("sensitive")
        self.check(1, "tls")
        self.http.request.assert_not_called()

    def test_http_timeout_is_not_a_tcp_timeout(self):
        self.http.getresponse.side_effect = TimeoutError("sensitive")
        self.check(1, "https")

    def test_denial_stops_without_retry_or_alternative(self):
        self.response.status = 403
        self.check(1, "https")
        self.http.request.assert_called_once()
        self.response.read.assert_not_called()

    def test_incomplete_form_fails(self):
        self.response.read.return_value = b"unavailable"
        self.check(1, "https")

    def test_single_verified_get(self):
        self.check(0, "https")
        self.context.wrap_socket.assert_called_once_with(self.raw, server_hostname=probe.HOST)
        self.http.request.assert_called_once()
        self.assertEqual(self.http.request.call_args.args, ("GET", "/timetable/pathway.php"))
