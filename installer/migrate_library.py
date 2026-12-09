"""Copy a closed portable library into a fresh installation without modifying its source."""
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import tempfile
from contextlib import closing

EXCLUDE = {"updates", "webview2", "logs", "tmp-import", "server.runtime.json",
           "library.db", "library.db-wal", "library.db-shm", "library.db-journal"}


def linked(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                              & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def database_parts(source):
    """Stamp the closed DB and its recovery logs; SQLite may rebuild -shm locally."""
    found = {}
    for name in ("library.db", "library.db-wal", "library.db-journal"):
        path = source / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            if name == "library.db":
                raise
            continue
        if not stat.S_ISREG(info.st_mode) or linked(path):
            raise ValueError("Expected an ordinary SQLite file: " + name)
        found[name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return found


def migrate(source, dest):
    source, dest = Path(source).resolve(strict=True), Path(dest).resolve()
    if dest.exists() or dest.is_relative_to(source) or source.is_relative_to(dest):
        raise ValueError("An existing or overlapping library cannot be overwritten")

    def ignore(folder, names):
        excluded = [n for n in names if Path(folder) == source and n.lower() in EXCLUDE]
        for name in names:
            if name not in excluded and linked(Path(folder) / name):
                raise ValueError("Linked files need manual migration: " + name)
        return excluded

    # Same volume, publish only after the complete copy and database check succeed.
    with tempfile.TemporaryDirectory(prefix=".library-import-", dir=dest.parent) as tmp:
        copied = Path(tmp) / "data"
        parts = database_parts(source)
        shutil.copytree(source, copied, ignore=ignore)
        # Do not open the source with SQLite: even mode=ro can create -wal and
        # -shm in a closed WAL library. Recover a private, writable copy instead.
        for name in parts:
            shutil.copyfile(source / name, copied / name)
        if database_parts(source) != parts:
            raise ValueError("The source library changed; close PaperLibrary and retry")
        with closing(sqlite3.connect(copied / "library.db")) as dst:
            if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Database integrity check failed")
            if not dst.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='papers'").fetchone():
                raise ValueError("Not a PaperLibrary database")
        os.rename(copied, dest)


if __name__ == "__main__":
    try:
        migrate(sys.argv[1], sys.argv[2])
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
