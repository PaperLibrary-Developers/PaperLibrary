"""The test-only broken build and rollback proof must fail closed."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).parent / "native_acceptance"))
from native_update_rollback_case import ENDPOINT, MARKER, REPORTED, WRONG, check_result, make_candidate  # noqa: E402


class RollbackFixture(unittest.TestCase):
    def test_only_the_throwaway_package_reports_wrong_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, dest = root / "smoke.zip", root / "candidate.zip"
            original_route = (Path(__file__).resolve().parents[1] / ENDPOINT).read_bytes()
            meta = b'{"product":"PaperLibrary","version":"1.2.3","tag":"v1.2.3"}'
            with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(ENDPOINT, original_route)
                z.writestr("version.json", meta)
                z.writestr("PaperLibrary.exe", b"test fixture")
            before = src.read_bytes()
            make_candidate(src, dest)
            with zipfile.ZipFile(dest) as z:
                self.assertEqual(z.read("version.json"), meta)
                self.assertEqual(z.read("PaperLibrary.exe"), b"test fixture")
                route = z.read(ENDPOINT)
                self.assertEqual(route.replace(WRONG, REPORTED), original_route)
                self.assertIn(WRONG, route)
                self.assertIn(MARKER, z.namelist())
            self.assertEqual(src.read_bytes(), before)
            with self.assertRaises(FileExistsError):
                make_candidate(src, dest)
            with self.assertRaises(RuntimeError):
                make_candidate(src, src)

    def test_requires_candidate_launch_exact_failure_and_restored_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            src = app / ENDPOINT
            src.parent.mkdir(parents=True)
            src.write_bytes(REPORTED)
            (app / "version.json").write_text('{"version":"1.0.0"}', encoding="utf-8")
            snapshot = app / "data" / "backups" / "update-2.0.0"
            snapshot.mkdir(parents=True)
            for parent in (app / "data", snapshot):
                (parent / "library.db").write_bytes(b"database data")
            marker = {"databaseIncluded": True, "items": [
                {"name": "library.db", "sha256": hashlib.sha256(b"database data").hexdigest()}]}
            (snapshot / "data-backup.json").write_text(json.dumps(marker), encoding="utf-8")
            journal = dict(product="PaperLibrary", phase="failed", code="health-version",
                           fromVersion="1.0.0", version="2.0.0", launchedPid=10)
            state = dict(journal, restored=True, recovered=True, healthChecks=2,
                         oldLaunchedPid=11, dataBackupDir=str(snapshot))
            self.assertEqual(check_result(app, state, journal, "1.0.0", "2.0.0"), 11)
            for extra in (dict(code="health-http"), dict(oldLaunchedPid=10), dict(restored=False)):
                with self.subTest(extra=extra), self.assertRaises(RuntimeError):
                    check_result(app, dict(state, **extra), journal, "1.0.0", "2.0.0")
            (app / "data" / "library.db").write_bytes(b"changed")
            with self.assertRaises(RuntimeError):
                check_result(app, state, journal, "1.0.0", "2.0.0")
