"""Local HTTP regressions for named reading workspaces."""
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from paperlib.api.desks import KEY
from test.test_api_smoke import ServerFixture


PATH = "/api/workstation/projects"


class ProjectTest(unittest.TestCase):
    def setUp(self):
        self.fx = ServerFixture()
        self.addCleanup(self.fx.stop)
        self.db = self.fx.store
        self.db.insert_paper({"id": "p", "title": "Paper"})
        self.snapshot = dict(ids=["p"], active="p", tab="deep", template="general",
                             views={}, selected={}, positions={}, layouts={}, compare={})

    def save(self, **changes):
        return self.fx.json("POST", PATH, {"action": "save", "name": "sample",
                                           "snapshot": self.snapshot, **changes})

    def test_read_valid_entries_without_write_lock_or_destructive_repair(self):
        valid = self.save()[1]["projects"][0]
        mixed = [None, {}, dict(valid, snapshot=dict(self.snapshot, tab="bad")),
                 dict(valid, snapshot=dict(self.snapshot, compare={"general": {}})),
                 dict(valid, revision=None), valid, dict(valid, id="x", extra=float("nan"))]
        for raw, expected in [("", []), ("{", []), ("null", []), ("{}", []),
                              (json.dumps(mixed), [valid])]:
            with self.subTest(raw=raw):
                self.db.repo.meta_set(KEY, raw)
                with patch.object(self.db, "paper_writes", side_effect=AssertionError):
                    status, payload = self.fx.json("GET", PATH)
                    self.assertEqual(status, 200)
                    self.assertEqual(payload["projects"], expected)
                self.assertEqual(self.save(name="new")[0], 409)
                self.assertEqual(self.db.repo.meta_get(KEY), raw)

    def test_same_revision_has_one_winner(self):
        project = self.save()[1]["projects"][0]

        def update(name):
            return self.save(name=name, id=project["id"], revision=project["revision"])[0]

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(update, ["a", "b"])), [200, 409])
        self.assertEqual(len(self.fx.json("GET", PATH)[1]["projects"]), 1)

    def test_limits(self):
        for data, media, expected in [(b"{", "application/json", 400),
                                      (b"{}", "text/plain", 415),
                                      (b"{}", "application/json", 400)]:
            raw = (data, {"Content-Type": media})
            self.assertEqual(self.fx.call("POST", PATH, raw=raw)[0], expected)
        # Send only headers for early rejection, without racing a socket close on Windows.
        raw = (b"", {"Content-Type": "application/json", "Content-Length": str(1024 * 1024 + 1)})
        self.assertEqual(self.fx.call("POST", PATH, raw=raw)[0], 413)
        self.assertEqual(self.save(snapshot=dict(self.snapshot, template="t" * 81))[0], 400)
        valid = self.save(snapshot=dict(self.snapshot, template="t" * 80))[1]["projects"][0]
        records = [dict(valid, id=str(i), name=str(i)) for i in range(100)]
        self.db.repo.meta_set(KEY, json.dumps(records))
        self.assertEqual(self.save()[0], 409)
        status, payload = self.save(id="0", revision=valid["revision"])
        self.assertEqual(status, 200)
        updated = payload["projects"][0]
        status, payload = self.fx.json("POST", PATH, dict(action="delete", id="0",
                                                         revision=updated["revision"]))
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["projects"]), 99)
