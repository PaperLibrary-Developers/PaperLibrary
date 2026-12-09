import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from installer.migrate_library import migrate


class LibraryImport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.src = root / "旧版 文献库" / "data"
        self.src.mkdir(parents=True)
        self.dest = root / "installed" / "data"
        self.dest.parent.mkdir()
        with closing(sqlite3.connect(self.src / "library.db")) as db:
            db.execute("CREATE TABLE papers(title)")
            db.execute("INSERT INTO papers VALUES ('论文')")
            db.commit()
        (self.src / "article").mkdir()
        (self.src / "article/paper.pdf").write_bytes(b"original")
        (self.src / "updates").mkdir()

    def test_copy_and_retain_original(self):
        migrate(self.src, self.dest)
        with closing(sqlite3.connect(self.dest / "library.db")) as db:
            self.assertEqual(db.execute("SELECT title FROM papers").fetchone(), ("论文",))
        self.assertEqual((self.dest / "article/paper.pdf").read_bytes(), b"original")
        self.assertTrue((self.src / "article/paper.pdf").exists())
        self.assertFalse((self.dest / "updates").exists())

    def test_closed_wal_source_remains_byte_for_byte_unchanged(self):
        with closing(sqlite3.connect(self.src / "library.db")) as db:
            db.execute("PRAGMA journal_mode=WAL")
        before = {p.name: p.read_bytes() for p in self.src.glob("library.db*")}
        self.assertEqual(before.keys(), {"library.db"})
        migrate(self.src, self.dest)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.src.glob("library.db*")})

    def test_recovers_committed_wal_without_modifying_unclean_source(self):
        # Simulate loss of power: leave a real committed transaction in the WAL.
        subprocess.run([sys.executable, "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA wal_autocheckpoint=0")
db.execute("INSERT INTO papers VALUES ('wal-only')")
db.commit()
os._exit(0)
""", str(self.src / "library.db")], check=True)
        before = {p.name: p.read_bytes() for p in self.src.glob("library.db*")}
        self.assertTrue(before["library.db-wal"])
        migrate(self.src, self.dest)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.src.glob("library.db*")})
        with closing(sqlite3.connect(self.dest / "library.db")) as db:
            self.assertEqual(db.execute("SELECT title FROM papers ORDER BY rowid").fetchall(),
                             [("论文",), ("wal-only",)])

    def test_changed_db_during_copy_aborts_and_allows_retry(self):
        original = shutil.copytree

        def while_copying(*args, **kwargs):
            result = original(*args, **kwargs)
            if args[0] == self.src:
                with closing(sqlite3.connect(self.src / "library.db")) as db:
                    db.execute("INSERT INTO papers VALUES (?)", ("x" * 16384,))
                    db.commit()
            return result

        with patch("installer.migrate_library.shutil.copytree", side_effect=while_copying):
            with self.assertRaisesRegex(ValueError, "changed"):
                migrate(self.src, self.dest)
        self.assertEqual(list(self.dest.parent.iterdir()), [])
        migrate(self.src, self.dest)
        with closing(sqlite3.connect(self.dest / "library.db")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM papers").fetchone(), (2,))

    def test_wrong_or_empty_database_does_not_publish(self):
        (self.src / "library.db").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "Not a PaperLibrary database"):
            migrate(self.src, self.dest)
        self.assertEqual(list(self.dest.parent.iterdir()), [])
        self.assertEqual((self.src / "library.db").read_bytes(), b"")

    def test_failed_copy_does_not_leave_partial_library(self):
        with patch("installer.migrate_library.shutil.copytree", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                migrate(self.src, self.dest)
        self.assertEqual(list(self.dest.parent.iterdir()), [])

    def test_reject_overlap_and_existing_destination(self):
        self.dest.mkdir()
        for dest in (self.dest, self.src / "data", self.src):
            with self.assertRaises(ValueError):
                migrate(self.src, dest)
