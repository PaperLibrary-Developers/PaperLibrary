from __future__ import annotations

import os
import shutil
import sqlite3
import struct
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from zipfile import ZipFile

from paperlib.adapters.endnote import read_library
from paperlib.assets import sha256_file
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

    def test_export_and_recognize_a_round_tripped_nexus_reference(self):
        original = self.call("POST", "/api/papers", {
            "title": "中文题录 & catalyst", "authors": ["张, 三", "Smith, A."],
            "year": 2026, "venue": "Demo Journal", "doi": "10.1000/roundtrip", "folder": "阅读",
            "notes": "Private reading note", "summary": "First line\n%0 Book",
        })["paper"]
        pid = original["id"]
        exported = self.call("POST", "/api/export/endnote", {"ids": [pid, "removed", pid]})
        self.assertEqual((exported["count"], exported["missing"]), (1, 1))
        self.assertTrue(exported["filename"].endswith(".enw"))
        self.assertEqual(exported["content"].splitlines(), [
            "%0 Journal Article", "%T 中文题录 & catalyst", "%A 张, 三", "%A Smith, A.", "%D 2026",
            "%J Demo Journal", "%R 10.1000/roundtrip", "%X First line %0 Book", f"%F PaperLibrary Nexus:{pid}",
        ])
        self.assertEqual(self.fx.json("POST", "/api/export/endnote", {"ids": []})[0], 400)
        self.assertEqual(self.fx.json("POST", "/api/export/endnote", {"ids": ["removed"]})[0], 404)

        second_library = self.root / "Other.enl"
        write_library(second_library, "second-roundtrip-library", "")
        for lib in (self.lib, second_library):
            with closing(sqlite3.connect(lib)) as db, db:
                db.execute("ALTER TABLE refs ADD COLUMN label TEXT")
                db.execute("UPDATE refs SET label=?, title='Edited in EndNote' WHERE id=1", (f"PaperLibrary Nexus:{pid}",))
                db.execute("INSERT INTO refs (id, title, label) VALUES (3, 'Imported again', ?)",
                           (f"PaperLibrary Nexus:{pid}",))
                db.execute("UPDATE groups SET members=? WHERE group_id=2", (members(1, 3),))
            source = self.connect(lib)
            self.assertEqual([paper["id"] for paper in self.items(source + ":fund")], [pid])
            self.source_action(source, "sync")
            self.assertEqual([paper["id"] for paper in self.items(source + ":fund")], [pid])
        card = self.call("GET", f"/api/papers/{pid}")["paper"]
        self.assertEqual((card["title"], card["folder"], card["notes"]),
                         (original["title"], "阅读", "Private reading note"))
        self.assertNotIn("endnote", card)

    def test_old_endnote_export_does_not_show_a_second_card_after_sync(self):
        original_source = self.connect(self.lib)
        original = next(paper for paper in self.items(original_source + ":all") if paper["hasPdf"])
        pid = original["id"]
        export = self.call("POST", "/api/export/endnote", {"ids": [pid]})
        self.assertIn(f"%F PaperLibrary Nexus:{pid}", export["content"])
        target = self.root / "Roundtrip.enl"
        write_library(target, "roundtrip", "01/copy.pdf")
        attachment = target.with_suffix(".Data") / "PDF" / "01" / "copy.pdf"
        attachment.parent.mkdir(parents=True)
        attachment.write_bytes(PDF)
        with closing(sqlite3.connect(target)) as db, db:
            db.execute("ALTER TABLE refs ADD COLUMN label TEXT")
            db.execute("UPDATE refs SET label=? WHERE id=1", (f"PaperLibrary Nexus:{pid}",))
            db.executemany("INSERT INTO refs(id,title,year,electronic_resource_number,research_notes) VALUES (?,?,?,?,?)", (
                (3, original["title"], "2025", original["doi"], ""),
                (4, original["title"], "2025", original["doi"], "Keep my distinct research note"),
            ))
            db.execute("UPDATE groups SET members=? WHERE group_id=2", (members(3),))
        with patch.object(self.fx.services.endnote, "_legacy_export_ids", return_value={}):
            target_id = self.connect(target)
        copies = self.items(target_id + ":fund")
        self.assertEqual(len(copies), 1)
        copy_id = copies[0]["id"]
        self.assertNotEqual(copy_id, pid)
        before = target.read_bytes()

        result = self.source_action(target_id, "sync")
        source = next(source for source in result["sources"] if source["id"] == target_id)
        self.assertEqual((source["total"], source["count"], source["duplicates"]), (4, 3, 1))
        self.assertEqual([paper["id"] for paper in self.items(target_id + ":fund")], [pid])
        listing = self.call("GET", "/api/papers")
        self.assertNotIn(copy_id, {paper["id"] for paper in listing["items"]})
        self.assertEqual(self.call("GET", "/api/folders")["rootCount"], listing["total"])
        self.assertEqual(self.call("GET", f"/api/papers/{copy_id}")["paper"]["id"], copy_id)
        cards = [self.call("GET", f"/api/papers/{p['id']}")["paper"] for p in self.items(target_id + ":all")]
        self.assertIn("Keep my distinct research note", [p.get("endnote", {}).get("notes") for p in cards])
        self.pdf.rename(self.pdf.with_suffix(".moved"))
        self.assertEqual(self.fx.call("GET", f"/api/papers/{pid}/pdf")[2], PDF)
        self.assertEqual(target.read_bytes(), before)

    @unittest.skipUnless(os.name == "nt", "Windows EndNote library creation")
    def test_create_library_publishes_verified_attachments_and_reuses_cards(self):
        pdf = self.fx.store.papers_dir / "原文 & 空格.pdf"
        pdf.write_bytes(PDF)
        papers = [self.call("POST", "/api/papers", {"title": title, "notes": "保留笔记"})["paper"]
                  for title in ("有原文", "只有题录", "附件丢失")]
        pids = [paper["id"] for paper in papers]
        self.fx.store.patch_paper(pids[0], {"pdfFile": pdf.name})
        self.fx.store.patch_paper(pids[2], {"pdfFile": "missing.pdf"})
        home = self.root / "新建库"
        home.mkdir()
        target = home / "带附件的库.enl"

        def emulate_endnote(path, xml, expected):
            self.assertEqual(expected, 3)
            records = ET.parse(xml).findall("./records/record")
            self.assertEqual([node.findtext("urls/pdf-urls/url") for node in records],
                             ["internal-pdf://nexus-import-0/" + pdf.name, None, None])
            write_library(path, "fresh-identity", "01/copy.pdf")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM refs")
                db.execute("ALTER TABLE refs ADD COLUMN label TEXT")
                db.executemany("INSERT INTO refs(id,title,label) VALUES (?,?,?)", (
                    (i, record.findtext("titles/title"), record.findtext("label"))
                    for i, record in enumerate(records, 1)))

        with patch("paperlib.domain.endnote.create_native_library", side_effect=emulate_endnote) as create:
            result = self.call("POST", "/api/endnote/create", {"path": str(target), "ids": [*pids, pids[0], "old"]})
            self.assertEqual(result["count"], 3)
            self.assertEqual(result["attachments"], 1)
            self.assertEqual(result["missing"], 1)
            self.assertEqual(result["missingPdfs"], ["附件丢失"])
            self.assertEqual({paper["id"] for paper in self.items(result["id"] + ":all")}, set(pids))
            for pid in pids:
                self.assertEqual(self.call("GET", f"/api/papers/{pid}")["paper"]["notes"], "保留笔记")
            self.assertEqual((target.with_suffix(".Data") / "PDF" / "01" / "copy.pdf").read_bytes(), PDF)
            self.assertEqual(pdf.read_bytes(), PDF)
            self.assertEqual(self.fx.json("POST", "/api/endnote/create", {"path": str(target), "ids": pids})[0], 400)
            self.assertEqual(create.call_count, 1)
        self.assertEqual(set(home.iterdir()), {target, target.with_suffix(".Data")})

    def test_same_name_replaced_pdf_never_serves_or_reuses_previous_translation(self):
        import pymupdf

        def pdf_bytes(version):
            with pymupdf.open() as doc:
                doc.new_page().insert_text((50, 70), f"Version {version} of the source paragraph for translation.")
                return doc.tobytes(no_new_id=True)

        original, replacement = pdf_bytes("A"), pdf_bytes("B")
        self.assertEqual(len(original), len(replacement))
        self.pdf.write_bytes(original)
        source = self.connect(self.lib)
        paper = next(p for p in self.items(source + ":all") if p["hasPdf"])
        pid = paper["id"]
        path = f"/api/papers/{pid}/translation"
        url = path + ".pdf"
        services = self.fx.services

        def finished(expected):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                state = self.call("GET", path)["translation"]
                if state["state"] == expected and pid not in services.translator._running:
                    return state
                time.sleep(0.02)
            self.fail(f"Expected {expected}, got {state}")

        with patch.object(services.mineru, "ready", return_value=False), \
                patch.object(services.llm, "chat", return_value={"text": "第一版的译文。"}) as chat:
            self.assertTrue(self.call("POST", path, {})["started"])
            self.assertEqual(finished("done")["outputStatus"], "current")
            with patch("paperlib.domain.translate.sha256_file", wraps=sha256_file) as hash_file:
                status, _, previous = self.fx.call("GET", url)
                self.assertEqual(status, 200)
                for offset in (1, 10, 20):
                    status, _, part = self.fx.call("GET", url, headers={"Range": f"bytes={offset}-{offset + 3}"})
                    self.assertEqual((status, part), (206, previous[offset:offset + 4]))
                self.assertEqual([Path(c.args[0]) for c in hash_file.call_args_list], [self.pdf])
            self.assertEqual(self.call("POST", path, {})["reason"], "cached")
            self.assertEqual(chat.call_count, 1)
            # EndNote overwrites in place, preserving filename, file length and mtime.
            stamp = self.pdf.stat()
            self.pdf.write_bytes(replacement)
            os.utime(self.pdf, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(self.fx.call("GET", url)[0], 409)  # no status/start first
            state = self.call("GET", path)["translation"]
            self.assertEqual((state["outputStatus"], state["exists"], state["url"], state["state"]),
                             ("stale", False, "", "idle"))
            self.assertEqual(self.fx.call("GET", state["previousUrl"])[2], previous)
            with patch("paperlib.domain.translate.render_translated", side_effect=OSError("test: render failed")):
                self.assertTrue(self.call("POST", path, {})["started"])  # not cached, no force required
                failed = finished("failed")
                self.assertEqual(failed["outputStatus"], "stale")
                self.assertEqual(self.fx.call("GET", failed["previousUrl"])[2], previous)
                self.assertEqual(self.fx.call("GET", url)[0], 409)
            chat.return_value = {"text": "第二版的译文。"}
            self.assertTrue(self.call("POST", path, {})["started"])
            self.assertEqual(finished("done")["outputStatus"], "current")
            status, _, updated = self.fx.call("GET", url)
            self.assertEqual(status, 200)
            self.assertNotEqual(updated, previous)
            with pymupdf.open(stream=updated) as doc:
                self.assertIn("第二版的译文。", doc[0].get_text())
            self.assertEqual(self.fx.call("GET", state["previousUrl"])[0], 409)
            self.assertEqual(self.call("POST", path, {})["reason"], "cached")

    def test_shared_original_and_existing_legacy_copy(self):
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

        self.call("PUT", f"/api/papers/{pid}", {"notes": "Nexus reading note"})
        self.assertEqual(self.items(source + ":cat", q="reading note")[0]["id"], pid)
        result = self.call("GET", f"/api/papers/{pid}")["paper"]
        self.assertEqual(result["endnote"]["notes"], "Source research note")
        self.assertEqual(result["notes"], "Nexus reading note")

        self.assertEqual(self.fx.json("POST", f"/api/endnote/{source}",
                                      {"action": "copy", "group": "fund", "enabled": True})[0], 400)
        legacy_copy = self.fx.store.papers_dir / "EndNote 副本" / "legacy.pdf"
        legacy_copy.parent.mkdir(parents=True, exist_ok=True)
        legacy_copy.write_bytes(PDF)
        self.fx.store.patch_paper(pid, {"pdfFile": legacy_copy.relative_to(self.fx.store.papers_dir).as_posix()})
        self.assertEqual(self.lib.read_bytes(), source_hash)
        self.source_action(source, "disconnect")
        self.pdf.rename(self.pdf.with_name("temporarily-unavailable.pdf"))
        self.assertEqual(self.fx.call("GET", f"/api/papers/{pid}/pdf")[2], PDF)
        self.assertEqual(len(self.items(source + ":cat")), 2)

    def test_connect_folder_deduplicates_paths_and_library_identities(self):
        original_id = self.connect(self.lib)
        self.source_action(original_id, "disconnect")
        scan = self.root / "扫描"
        scan.mkdir()
        duplicate = scan / "Backup.enl"
        write_library(duplicate, "unique-fixture", "")
        first = scan / "新来源.ENL"
        second = scan / "Other.enl"
        write_library(first, "first", "")
        write_library(second, "second", "")
        nested = scan / "subdir"
        nested.mkdir()
        write_library(nested / "Nested.enl", "nested", "")
        (scan / "not-a-library.txt").write_text("ignore", encoding="utf-8")
        broken = scan / "Broken.enl"
        broken.write_bytes(b"inaccessible library")

        response = self.call("POST", "/api/endnote", {"path": f'"{scan}"'})
        self.assertEqual(len(response["added"]), 2)
        self.assertEqual(response["duplicates"], [str(duplicate)])
        self.assertEqual([item["path"] for item in response["failed"]], [str(broken)])
        self.assertEqual([source["connected"] for source in response["sources"]], [False, True, True])
        self.assertEqual({Path(source["path"]) for source in response["sources"]}, {self.lib, first, second})
        self.assertEqual(len({self.items(source + ":fund")[0]["id"] for source in response["added"]}), 2)

        replay = self.call("POST", "/api/endnote", {"paths": [str(first), str(self.lib), str(first), str(duplicate)]})
        self.assertEqual(replay["added"], [])
        self.assertEqual(replay["duplicates"], [str(first), str(self.lib), str(first), str(duplicate)])
        self.assertEqual(replay["failed"], [])
        empty = self.root / "empty"
        empty.mkdir()
        self.assertEqual(self.call("POST", "/api/endnote", {"path": str(empty)})["added"], [])
        self.assertEqual(self.fx.json("POST", "/api/endnote", {"path": "relative.enl"})[0], 400)
        self.assertEqual(self.fx.json("POST", "/api/endnote", {"path": str(broken)})[0], 400)

    def test_connect_batch_applies_each_valid_library_only_once(self):
        another = self.root / "第二个.enl"
        write_library(another, "second", "")
        paths = [str(self.lib), str(another), str(self.lib), "relative.enl"]
        response = self.call("POST", "/api/endnote", {"paths": paths})
        self.assertEqual(len(response["added"]), 2)
        self.assertEqual(response["duplicates"], [str(self.lib)])
        self.assertEqual([item["path"] for item in response["failed"]], ["relative.enl"])
        self.assertEqual({source["name"] for source in response["sources"]}, {"Lab", "第二个"})

    def test_active_sidecar_syncs_new_group_and_all_records_while_enl_stays_stale(self):
        with closing(sqlite3.connect(self.lib)) as db, db:
            db.executemany("INSERT INTO refs (id, title) VALUES (?,?)", ((i, f"Reference {i}") for i in range(3, 15)))
        sidecar = self.lib.with_suffix(".Data") / "sdb/sdb.eni"
        sidecar.parent.mkdir()
        shutil.copyfile(self.lib, sidecar)
        source = self.connect(self.lib)
        self.assertEqual(len(self.items(source + ":all")), 14)
        previous_id = self.items(source + ":fund")[0]["id"]

        self.fx.services.endnote.interval = 0.05
        self.fx.services.endnote.start()
        self.addCleanup(self.fx.services.endnote.stop)
        with closing(sqlite3.connect(sidecar)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.executemany("INSERT INTO refs (id, title) VALUES (?,?)", ((i, f"Reference {i}") for i in range(15, 45)))
            writer.execute("INSERT INTO groups VALUES (3,?,?)", (
                '<group><ids><id>preprints</id><name>预印本</name></ids></group>'.encode(), members(*range(1, 45))))
            writer.execute("INSERT INTO groups VALUES (4,?,?)", (
                b'<group><ids><id>pubmed</id><name>PubMed</name></ids><rules><rule>TYPE;6</rule></rules></group>', members()))
            writer.execute("UPDATE misc SET value=? WHERE code=17", (
                b'<groupset><ids><id>set</id><name>Research</name></ids><members><member>cat</member>'
                b'<member>fund</member><member>preprints</member></members></groupset>',))
            writer.commit()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                sources = self.call("GET", "/api/endnote")["sources"]
                if sources[0]["count"] == 44:
                    break
                time.sleep(0.05)
            else:
                self.fail("active EndNote sidecar did not update")
            self.assertEqual({g["name"]: g["count"] for g in sources[0]["sets"][0]["groups"]}["预印本"], 44)
            self.assertNotIn("PubMed", {g["name"] for gs in sources[0]["sets"] for g in gs["groups"]})
            self.assertEqual(len(self.items(source + ":preprints")), 44)
            self.assertIn(previous_id, {paper["id"] for paper in self.items(source + ":preprints")})
        with closing(sqlite3.connect(self.lib)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM refs").fetchone()[0], 14)

    def test_project_routes_are_retired(self):
        self.assertEqual(self.fx.json("POST", "/api/projects", {"name": "Retired"})[0], 404)
        self.assertNotIn("projects", self.call("GET", "/api/endnote"))

    def test_hidden_counts_are_visible_and_restoring_preserves_group_identity(self):
        source = self.connect(self.lib)
        pid = self.items(source + ":fund")[0]["id"]
        self.call("DELETE", f"/api/papers/{pid}")
        state = self.source_action(source, "sync")["sources"][0]
        self.assertEqual((state["count"], state["total"], state["hidden"]), (1, 2, 1))
        fund = state["sets"][0]["groups"][1]
        self.assertEqual((fund["count"], fund["total"]), (0, 1))
        self.assertEqual(self.items(source + ":fund"), [])

        state = self.source_action(source, "restore")["sources"][0]
        self.assertEqual((state["count"], state["total"], state["hidden"]), (2, 2, 0))
        self.assertEqual(self.items(source + ":fund")[0]["id"], pid)
        self.assertEqual(self.items(source + ":cat", q="catalyst")[0]["id"], pid)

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

    def test_background_worker_discovers_pdf_without_copying_legacy_group(self):
        source = self.connect(self.lib)
        endnote = self.fx.services.endnote
        endnote._save_source(dict(endnote.get_source(source), copyGroups=["fund"]))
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
            if matching and matching[0]["hasPdf"]:
                break
            time.sleep(0.05)
        else:
            self.fail("background sync did not publish the new PDF")
        pid = matching[0]["id"]
        self.fx.services.endnote.stop()
        self.assertFalse(matching[0]["pdfFile"])
        self.assertFalse(list(self.fx.store.papers_dir.rglob("*.pdf")))
        from paperlib.domain.endnote import EndNote

        reloaded = EndNote(self.fx.services)
        self.assertIn(pid, reloaded.collection_ids(source + ":fund"))
        self.assertTrue(reloaded.list()["sources"][0]["connected"])
        self.assertEqual(self.fx.store.original_pdf_path(self.fx.store.find_paper(pid)), str(new_pdf))

    def test_metadata_sync_continues_while_pdf_indexing_is_busy(self):
        source = self.connect(self.lib)
        services = self.fx.services
        indexing = threading.Event()
        release_index = threading.Event()

        def extract(_paper):
            indexing.set()
            release_index.wait(5)

        services.extract_paper_fulltext = extract
        services.endnote.interval = 0.05
        services.endnote.start()
        self.addCleanup(services.endnote.stop)
        self.addCleanup(release_index.set)
        self.assertTrue(indexing.wait(5))
        previous = services.endnote.list()["sources"][0]["revision"]
        with closing(sqlite3.connect(self.lib)) as db, db:
            db.execute("UPDATE refs SET title='Retitled in EndNote' WHERE id=1")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            current = services.endnote.list()["sources"][0]
            if current["revision"] > previous:
                break
            time.sleep(0.05)
        else:
            self.fail("metadata polling was held up by PDF indexing")
        self.assertEqual(current["count"], 2)
        self.assertEqual(self.items(source + ":fund")[0]["title"], "Retitled in EndNote")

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
        self.assertEqual(len(groups), 12)
        self.assertEqual(len(groups["Corvids"] & groups["Parrots"]), 6)
        self.assertEqual(sum(Path(path).is_file() for rec in data["records"].values() for path in rec["paths"]), 2)
