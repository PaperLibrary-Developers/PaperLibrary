import sqlite3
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
