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
