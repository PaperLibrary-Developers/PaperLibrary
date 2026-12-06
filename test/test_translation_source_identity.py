"""The saved original's hash is evidence; its filename and today's bytes alone are not."""
import tempfile
import unittest
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

from paperlib.assets import sha256_file
from paperlib.domain.translate import Translator
from paperlib.util import write_json_atomic


class TranslationSourceIdentityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "original.pdf"
        self.source.write_bytes(b"version A")
        self.source_hash = sha256_file(self.source)
        self.paper = {"id": "p", "pdfFile": self.source.name}
        self.tr = Translator(SimpleNamespace(runtime=SimpleNamespace(data_dir=tmp.name), db=SimpleNamespace(
            path_for_paper_file=lambda _: self.source)))
        self.target = self.tr.pdf_path(self.paper)
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"published bytes")
        self.rev = sha256_file(self.target)
        self.tr._write_state("p", state="done", outputSource=self.source.name, outputRevision=self.rev)
        self.snapshot = self.tr._review_dir("p") / f"{self.rev}.json"

    def test_backfill_uses_paired_snapshot_not_todays_bytes_even_if_stale(self):
        self.source.write_bytes(b"version B")
        write_json_atomic(self.snapshot, {"schema": 1, "sourceHash": self.source_hash})
        self.assertEqual(self.tr.output(self.paper), (self.target, "stale"))
        self.assertEqual(self.tr._read_state("p")["outputSourceHash"], self.source_hash)
        self.snapshot.unlink()
        self.source.write_bytes(b"version A")
        self.assertEqual(Translator(self.tr.services).output(self.paper), (self.target, "current"))

    def test_legacy_missing_malformed_or_mismatched_evidence_is_not_blessed(self):
        for snapshot in (None, {"schema": 1, "sourceHash": 123}, {"schema": 2, "sourceHash": self.source_hash}):
            if snapshot is not None:
                write_json_atomic(self.snapshot, snapshot)
            self.assertEqual(self.tr.output(self.paper), (self.target, "unverified"))
            self.assertNotIn("outputSourceHash", self.tr._read_state("p"))
        write_json_atomic(self.snapshot, {"schema": 1, "sourceHash": self.source_hash})
        self.target.write_bytes(b"mismatched translated PDF")
        self.assertEqual(self.tr.output(self.paper), (self.target, "unverified"))
        self.assertNotIn("outputSourceHash", self.tr._read_state("p"))

    def test_stable_poll_and_cached_start_use_different_verification_budgets(self):
        self.tr._write_state("p", outputSourceHash=self.source_hash)
        with patch("paperlib.domain.translate.sha256_file", wraps=sha256_file) as calls:
            for _ in range(5):
                self.assertEqual(self.tr.state(self.paper)["outputStatus"], "current")
            self.assertEqual(calls.call_count, 1)
            self.assertEqual(self.tr.start(self.paper)["reason"], "cached")
            self.assertEqual(calls.call_count, 2)
        self.source.unlink()
        self.assertEqual(self.tr.output(self.paper), (self.target, "unverified"))
        self.assertFalse(self.tr.state(self.paper)["exists"])
        self.assertEqual(self.target.read_bytes(), b"published bytes")

    def test_status_verification_does_not_hold_another_jobs_state_lock(self):
        self.tr._write_state("p", outputSourceHash=self.source_hash)
        entered, release, written = Event(), Event(), Event()

        def slow_hash(path):
            entered.set()
            release.wait(4)
            return sha256_file(path)

        def checkpoint():
            self.tr._write_state("unrelated", progress=10)
            written.set()

        with patch("paperlib.domain.translate.sha256_file", side_effect=slow_hash):
            poll = Thread(target=self.tr.state, args=(self.paper,))
            writer = Thread(target=checkpoint)
            poll.start()
            try:
                self.assertTrue(entered.wait(2))
                writer.start()
                self.assertTrue(written.wait(1), "another job was blocked hashing this PDF")
            finally:
                release.set()
                poll.join(4)
                if writer.ident:
                    writer.join(4)

    def test_source_changed_while_hashing_is_not_cached_as_current(self):
        self.tr._write_state("p", outputSourceHash=self.source_hash)

        def interrupted_read(_):
            self.source.write_bytes(b"a new original of a different size")
            return self.source_hash

        with patch("paperlib.domain.translate.sha256_file", side_effect=interrupted_read):
            self.assertEqual(self.tr.output(self.paper), (self.target, "unverified"))
        self.assertEqual(self.tr.output(self.paper), (self.target, "stale"))
