from __future__ import annotations

import os
import sqlite3
import struct
import time
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode
from zipfile import ZipFile

from paperlib.adapters.endnote import read_library
from test.test_api_smoke import ServerFixture


PDF = b"%PDF-1.4\nexample attachment\n%%EOF\n"


def write_library(path, identity, pdf_path):
    path.with_suffix(".Data").mkdir()
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE refs (id INTEGER PRIMARY KEY, trash_state INTEGER DEFAULT 0, title TEXT,
                author TEXT, year TEXT, secondary_title TEXT, volume TEXT, number TEXT, pages TEXT,
                publisher TEXT, electronic_resource_number TEXT, url TEXT, keywords TEXT,
                abstract TEXT, research_notes TEXT);
            CREATE TABLE file_res (refs_id INTEGER, file_path TEXT, file_pos INTEGER);
            CREATE TABLE groups (group_id INTEGER, spec BLOB, members BLOB);
            CREATE TABLE misc (code INTEGER, subcode INTEGER, value BLOB);
        """)
        db.execute("INSERT INTO misc VALUES (14,0,?)", (identity.encode(),))
        db.execute("INSERT INTO misc VALUES (17,1,?)", (
            b'<groupset><ids><id>set</id><name>Research</name></ids><members>'
            b'<member>cat</member><member>fund</member></members></groupset>',))
        db.execute("INSERT INTO refs (id,title,year,electronic_resource_number,research_notes) VALUES (1,?,?,?,?)",
                   ("EndNote Catalyst", "2025", "10.1000/cat", "Source research note"))
        db.execute("INSERT INTO refs (id,title,year,electronic_resource_number) VALUES (2,?,?,?)",
                   ("EndNote DOI without PDF", "2025", "10.1000/no-pdf"))
        db.execute("INSERT INTO file_res VALUES (1,?,0)", (pdf_path,))
        db.executemany("INSERT INTO groups VALUES (?,?,?)", [
            (1, b'<group><ids><id>cat</id><name>Catalysis</name></ids></group>', members(1, 2)),
            (2, b'<group><ids><id>fund</id><name>Funding</name></ids></group>', members(1)),
        ])


def members(*ids):
    return b"\0\0\0\2" + struct.pack(f"<{len(ids) + 1}I", len(ids), *ids)


class EndNoteIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.fx = ServerFixture()
        self.addCleanup(self.fx.stop)
        self.root = self.fx.data_dir / "endnote-fixtures"
        self.root.mkdir()
        self.lib = self.root / "Lab.enl"
        write_library(self.lib, "unique-fixture", "1/catalyst.pdf")
        self.pdf = self.lib.with_suffix(".Data") / "PDF" / "1" / "catalyst.pdf"
        self.pdf.parent.mkdir(parents=True)
        self.pdf.write_bytes(PDF)

    def connect(self, path):
        return self.call("POST", "/api/endnote", {"path": str(path)})["id"]

    def call(self, method, url, payload=None):
        status, response = self.fx.json(method, url, payload)
        self.assertLess(status, 300, response)
        return response

    def items(self, collection, **args):
        return self.call("GET", "/api/papers?" + urlencode(dict(collection=collection, **args)))["items"]

    def source_action(self, source_id, action, **extra):
        return self.call("POST", f"/api/endnote/{source_id}", dict(action=action, **extra))

    def test_shared_original_project_notes_and_local_copy(self):
        source_hash = self.lib.read_bytes()
        source = self.connect(self.lib)
        catalyst, no_pdf = sorted(self.items(source + ":cat"), key=lambda paper: paper["title"])
        pid = catalyst["id"]
        self.assertEqual(pid, self.items(source + ":fund")[0]["id"])
        self.assertFalse(no_pdf["hasPdf"])
        self.assertEqual(catalyst["pdfFile"], "")
        self.assertEqual(self.fx.call("GET", f"/api/papers/{pid}/pdf")[2], PDF)
        self.assertEqual(self.fx.store.original_pdf_path(self.fx.store.find_paper(pid)), str(self.pdf))
        self.assertFalse(list(self.fx.store.papers_dir.rglob("*.pdf")))

        local = self.call("POST", "/api/papers", {"title": "Nexus local record"})["paper"]
        project = self.call("POST", "/api/projects", {"name": "Catalysis mixture"})["id"]
        self.call("POST", f"/api/projects/{project}", {"action": "add", "ids": [pid, local["id"]]})
        self.call("PUT", f"/api/papers/{pid}", {"notes": "Nexus reading note"})
        self.assertEqual({p["id"] for p in self.items(project)}, {pid, local["id"]})
        self.assertEqual(self.items(project, q="reading note")[0]["id"], pid)
        result = self.call("GET", f"/api/papers/{pid}")["paper"]
        self.assertEqual(result["endnote"]["notes"], "Source research note")
        self.assertEqual(result["notes"], "Nexus reading note")

        for group in ("cat", "fund"):
            self.source_action(source, "copy", group=group, enabled=True)
        self.fx.services.endnote.run_pending()
        copies = list(self.fx.store.papers_dir.rglob("*.pdf"))
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0].read_bytes(), PDF)
        self.assertEqual(self.lib.read_bytes(), source_hash)
        self.source_action(source, "disconnect")
        self.pdf.rename(self.pdf.with_name("temporarily-unavailable.pdf"))
        self.assertEqual(self.fx.call("GET", f"/api/papers/{pid}/pdf")[2], PDF)
        self.assertEqual(len(self.items(project)), 2)

    def test_disconnected_library_preserves_sync_state_and_relocates(self):
        source = self.connect(self.lib)
        pid = self.items(source + ":fund")[0]["id"]
        self.source_action(source, "disconnect")
        with closing(sqlite3.connect(self.lib)) as db, db:
            db.execute("UPDATE refs SET title='Revised while disconnected' WHERE id=1")
        self.assertEqual(self.items(source + ":fund")[0]["title"], "EndNote Catalyst")
        self.source_action(source, "reconnect")
        self.assertEqual(self.items(source + ":fund")[0]["title"], "Revised while disconnected")

        other = self.root / "Other.enl"
        write_library(other, "another-fixture", str(self.pdf))
        other_id = self.connect(other)
        other_paper = self.items(other_id + ":fund")[0]
        self.assertNotEqual(other_paper["id"], pid)
        self.assertTrue(other_paper["hasPdf"])
        status, _ = self.fx.json("POST", f"/api/endnote/{source}", {"action": "relocate", "path": str(other)})
        self.assertEqual(status, 400)

        new = self.root / "Moved.enl"
        self.lib.rename(new)
        self.lib.with_suffix(".Data").rename(new.with_suffix(".Data"))
        self.source_action(source, "relocate", path=str(new))
        self.assertEqual(self.items(source + ":fund")[0]["id"], pid)
        self.assertTrue(self.items(source + ":fund")[0]["hasPdf"])
        self.call("DELETE", f"/api/papers/{pid}")
        self.source_action(source, "sync")
        self.assertFalse(self.items(source + ":fund"))
        self.assertTrue((new.with_suffix(".Data") / "PDF/1/catalyst.pdf").exists())

    def test_sync_uses_committed_changes_and_retains_group_if_snapshot_invalid(self):
        source = self.connect(self.lib)
        with closing(sqlite3.connect(self.lib)) as db, db:
            db.execute("UPDATE groups SET members=? WHERE group_id=2", (members(1, 2),))
            db.execute("UPDATE refs SET research_notes='New imported notes' WHERE id=2")
            db.execute("INSERT INTO file_res VALUES (2, '1/catalyst.pdf',0)")
        self.source_action(source, "sync")
        self.assertEqual(len(self.items(source + ":fund")), 2)
        self.assertTrue(all(paper["hasPdf"] for paper in self.items(source + ":fund")))
        with closing(sqlite3.connect(self.lib)) as db, db:
            db.execute("UPDATE groups SET members=? WHERE group_id=2", (b"invalid",))
        response = self.source_action(source, "sync")
        self.assertTrue(response["sources"][0]["error"])
        self.assertEqual(len(self.items(source + ":fund")), 2)

    def test_background_worker_discovers_new_pdf_and_keeps_copy_after_restart(self):
        source = self.connect(self.lib)
        self.source_action(source, "copy", group="fund", enabled=True)
        self.fx.services.endnote.interval = 0.05
        self.fx.services.endnote.start()
        self.addCleanup(self.fx.services.endnote.stop)
        with closing(sqlite3.connect(self.lib)) as db, db:
            db.execute("INSERT INTO refs (id,title) VALUES (3, 'New PDF')")
            db.execute("UPDATE groups SET members=? WHERE group_id=2", (members(1, 3),))
            db.execute("INSERT INTO file_res VALUES (3, '2/new.pdf', 0)")
        new_pdf = self.lib.with_suffix(".Data") / "PDF/2/new.pdf"
        new_pdf.parent.mkdir()
        new_pdf.write_bytes(PDF + b"% second fixture")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            matching = [paper for paper in self.items(source + ":fund") if paper["title"] == "New PDF"]
            if matching and matching[0]["pdfFile"]:
                break
            time.sleep(0.05)
        else:
            self.fail("background sync did not publish the new PDF and copy")
        pid = matching[0]["id"]
        self.fx.services.endnote.stop()
        from paperlib.domain.endnote import EndNote

        reloaded = EndNote(self.fx.services)
        self.assertIn(pid, reloaded.collection_ids(source + ":fund"))
        self.assertTrue(reloaded.list()["sources"][0]["connected"])
        self.assertEqual(self.fx.store.original_pdf_path(self.fx.store.find_paper(pid)), str(new_pdf))

    def test_installed_endnote_sample(self):
        sample = Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Documents/EndNote/Examples/Sample_Library_2025.enlx"
        if not sample.is_file():
            self.skipTest("EndNote 2025 sample is not installed")
        example = self.root / "Sample.enl"
        with ZipFile(sample) as archive:
            archive.extractall(example.with_suffix(".Data"))
        example.write_bytes((example.with_suffix(".Data") / "sdb/sdb.eni").read_bytes())
        data = read_library(example)
        groups = {group["name"]: set(group["records"]) for gs in data["sets"] for group in gs["groups"]}
        self.assertEqual(len(groups), 16)
        self.assertEqual(len(groups["Corvids"] & groups["Parrots"]), 6)
        self.assertEqual(sum(Path(path).is_file() for rec in data["records"].values() for path in rec["paths"]), 2)
