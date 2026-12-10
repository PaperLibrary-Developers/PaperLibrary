"""Copy a closed portable library into a fresh installation without modifying its source."""
import json
import os
import re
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


def prepare_relocation(old, new, uninstaller, version):
    """Validate the registered install and copy its library before Inno removes any program files."""
    def local_path(value):
        path = Path(value)
        if (not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts
                or (os.name == "nt" and (not re.fullmatch(r"[a-zA-Z]:", path.drive)
                                         or any(":" in part or part.endswith((" ", "."))
                                                for part in path.parts[1:])))):
            raise ValueError("Expected an absolute path on a local drive")
        for entry in (path, *path.parents):
            try:
                if linked(entry):
                    raise ValueError("A linked path cannot be relocated")
            except FileNotFoundError:
                pass
        return path.resolve()

    old, new = local_path(old), local_path(new)
    if new.is_relative_to(old) or old.is_relative_to(new):
        raise ValueError("Installation locations overlap")
    if new.exists() and (not new.is_dir() or any(new.iterdir())):
        raise ValueError("Relocation requires an empty destination")
    uninstaller = local_path(uninstaller)
    if (uninstaller.parent != old / "maintenance"
            or not re.fullmatch(r"unins\d{3}\.exe", uninstaller.name, re.I)):
        raise ValueError("Unexpected uninstaller")
    for file in (uninstaller, uninstaller.with_suffix(".dat"), old / "program/PaperLibrary.exe",
                 old / "program/version.json"):
        if not local_path(file).is_file():
            raise ValueError("Incomplete old installation")
    metadata = json.loads((old / "program/version.json").read_text(encoding="utf-8-sig"))
    def semver(text):
        if not isinstance(text, str) or not re.fullmatch(r"\d+\.\d+\.\d+", text):
            raise ValueError("Invalid product version")
        return tuple(map(int, text.split(".")))
    if (not isinstance(metadata, dict) or metadata.get("product") != "PaperLibrary"
            or semver(metadata.get("version")) > semver(version)):
        raise ValueError("Cannot relocate an unknown or newer product")
    source = local_path(old / "program/data")
    # Exercise destination creation and write access even on an install that has no library yet.
    dest_program = new / "program"
    dest_program.mkdir(parents=True)
    try:
        with tempfile.TemporaryFile(dir=dest_program) as probe:
            probe.write(b"ok")
        if source.exists() and any(source.iterdir()):
            migrate(source, dest_program / "data")
    except Exception:
        # Never recursively delete user-selected paths, even if the copy failed.
        try:
            dest_program.rmdir()
        except OSError:
            pass
        raise


if __name__ == "__main__":
    try:
        if len(sys.argv) == 6 and sys.argv[1] == "--relocate":
            prepare_relocation(*sys.argv[2:])
        elif len(sys.argv) == 3:
            migrate(sys.argv[1], sys.argv[2])
        else:
            raise ValueError("Invalid arguments")
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
