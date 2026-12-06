"""Raw MinerU cache regressions; all external services are mocked."""
import json
import tempfile
import unittest
from pathlib import Path
from shutil import copyfile
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZipFile

import fitz

from paperlib.adapters.mineru import MinerU, MinerUError
from paperlib.assets import sha256_file
from paperlib.domain.translate import Translator


PARAGRAPH = "This paragraph is long enough to be translated in either layout engine."


class MinerUCacheTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paper = {"id": "paper", "pdfFile": "source.pdf"}
        self.pdf = self.root / self.paper["pdfFile"]
        self._write_pdf(PARAGRAPH)
        self.mineru = MinerU(self.root)
        self.mineru.settings["apiKey"] = "mock-mineru-key"
        self.mineru._request = Mock(return_value={"batch_id": "batch", "file_urls": ["mock://upload"]})
        self.mineru.upload = Mock(side_effect=self._upload)
        self.mineru.wait = Mock(return_value={"full_zip_url": "mock://download"})
        self.mineru.download = Mock(side_effect=self._download)
        self.llm = Mock()
        self.llm.settings = {"model": "first-translation-model", "translationConcurrency": 1}
        self.llm.reasoning_enabled.return_value = False
        self.llm.chat.return_value = {"text": "这是原始译文。"}
        self.services = SimpleNamespace(
            runtime=SimpleNamespace(data_dir=self.root), mineru=self.mineru, llm=self.llm,
            db=SimpleNamespace(path_for_paper_file=lambda name: str(self.root / name)),
        )
        self.translator = Translator(self.services)
        self.cache = self.root / "translations" / self.paper["id"] / "mineru"
        self.source_pages = {"pdf_info": [{"page_idx": 0, "page_size": [595, 842], "para_blocks": [
            {"type": "text", "bbox": [45, 60, 400, 90], "lines": [
                {"bbox": [45, 60, 400, 90], "spans": [{"type": "text", "content": PARAGRAPH}]}
            ]}
        ]}]}

    def _write_pdf(self, paragraph):
        with fitz.open() as doc:
            doc.new_page().insert_text((45, 75), paragraph, fontsize=10)
            doc.save(self.pdf)

    def _upload(self, _, path):
        source = Path(path)
        self.assertEqual(source.name, self.pdf.name)
        self.assertEqual(source.read_bytes(), self.pdf.read_bytes())

    def _download(self, _, dest):
        with ZipFile(dest, "w") as archive:
            archive.writestr("document/layout.json", json.dumps(self.source_pages))
        return dest

    def _run(self, **kwargs):
        threads = []

        def capture_thread(**options):
            thread = Thread(**options)
            threads.append(thread)
            return thread

        # Preserve production's async boundary: an inline worker runs inside
        # start()'s lock and cannot wait for a real translation worker.
        with patch("paperlib.domain.translate.Thread", side_effect=capture_thread), \
                patch("paperlib.domain.translate._font_dir", return_value=(None, None)):
            result = self.translator.start(self.paper, **kwargs)
            for thread in threads:
                thread.join(5)
                self.assertFalse(thread.is_alive(), "translation job did not terminate")
        return result

    def _entries(self):
        return sorted(self.cache.glob("result-v1-*.zip"))

    def test_full_retranslation_reuses_raw_zip_even_after_translator_restart(self):
        self.assertTrue(self._run()["started"])
        before = self.translator.state(self.paper)
        self.assertEqual(before["state"], "done", before)
        self.assertFalse(before["mineruCacheHit"])
        self.assertEqual(self.llm.chat.call_count, 1)
        self.assertEqual(self._run()["reason"], "cached")
        self.translator = Translator(self.services)
        self.llm.settings["model"] = "different-translator"
        self.llm.reasoning_enabled.return_value = True
        self.llm.chat.return_value = {"text": "这是换模型重新生成的译文。"}

        self.assertTrue(self._run(force=True)["started"])

        after = self.translator.state(self.paper)
        self.assertEqual(after["state"], "done", after)
        self.assertTrue(after["mineruCacheHit"])
        self.assertNotEqual(after["outputRevision"], before["outputRevision"])
        self.assertEqual(after["modelName"], "different-translator")
        self.assertTrue(after["reasoning"])
        self.assertEqual(self.llm.chat.call_count, 2)
        for stage in (self.mineru._request, self.mineru.upload, self.mineru.wait, self.mineru.download):
            self.assertEqual(stage.call_count, 1)
        self.assertEqual(len(self._entries()), 1)
        report = json.loads((self.cache.parent / "report.json").read_text(encoding="utf-8"))
        self.assertTrue(report["mineruCacheHit"])

    def test_same_bytes_renamed_reuse_and_different_bytes_miss(self):
        self._run()
        previous = self.pdf
        self.pdf = previous.with_name("renamed.pdf")
        previous.rename(self.pdf)
        self.paper["pdfFile"] = self.pdf.name
        self._run(force=True)
        self.assertEqual(self.mineru.upload.call_count, 1)
        self._write_pdf(PARAGRAPH + " The document changed.")
        self._run(force=True)
        self.assertEqual(self.mineru.upload.call_count, 2)
        self.assertEqual(len(self._entries()), 2)

    def test_key_matches_effective_wire_options_and_api_version(self):
        original = self.mineru.parse_options()
        self._run()
        self.mineru.settings.update(modelVersion="", language="", apiKey="new-mock-key")
        self._run(force=True)
        self.assertEqual(self.mineru.upload.call_count, 1)
        for settings in (
            {"modelVersion": "vlm"}, {"language": "ch"}, {"isOcr": True}, {"enableTable": False},
        ):
            with self.subTest(settings=settings):
                before = self.mineru.upload.call_count
                self.mineru.settings.update(settings)
                self._run(force=True)
                self.assertEqual(self.mineru.upload.call_count, before + 1)
                _, _, body = self.mineru._request.call_args.args
                effective = self.mineru.parse_options()
                self.assertEqual({key: body[key] for key in original}, effective)
                identity = self.mineru.parse_fingerprint(sha256_file(self.pdf), effective)
                self.assertIn(f"result-v1-{identity}.zip", [path.name for path in self._entries()])
        with patch("paperlib.adapters.mineru.BASE", "https://mineru.invalid/api/v5"):
            self._run(force=True)
        self.assertEqual(self.mineru.upload.call_count, 6)
        self.assertEqual(len(self._entries()), 3)

    def test_explicit_reparse_refreshes_previous_entry(self):
        self._run()
        entry, = self._entries()
        old = entry.read_bytes()
        self.source_pages["mockMarker"] = "new cloud parse"
        self.assertTrue(self._run(reparse=True)["started"])
        self.assertEqual(self.mineru.upload.call_count, 2)
        self.assertEqual(self._entries(), [entry])
        self.assertNotEqual(entry.read_bytes(), old)
        self.assertFalse(self.translator.state(self.paper)["mineruCacheHit"])

    def test_invalid_cache_is_ignored_and_replaced(self):
        self._run()
        entry, = self._entries()
        for corrupt in (b"incomplete download", None):
            with self.subTest(corrupt=corrupt):
                if corrupt:
                    entry.write_bytes(corrupt)
                else:
                    with ZipFile(entry, "w") as archive:
                        archive.writestr("layout.json", '{"pdf_info": "not a list"}')
                old = self.mineru.upload.call_count
                self._run(force=True)
                self.assertEqual(self.mineru.upload.call_count, old + 1)
                self.assertFalse(self.translator.state(self.paper)["mineruCacheHit"])
                with ZipFile(entry) as archive:
                    self.assertEqual(json.loads(archive.read("document/layout.json")), self.source_pages)
        self._run(force=True)
        self.assertTrue(self.translator.state(self.paper)["mineruCacheHit"])

    def test_failed_refresh_preserves_previous_zip_and_translation(self):
        self._run()
        entry, = self._entries()
        old_zip = entry.read_bytes()
        old_output = self.translator.state(self.paper)["outputRevision"]
        self.mineru.download.side_effect = MinerUError("mock offline")
        self._run(reparse=True)
        state = self.translator.state(self.paper)
        self.assertEqual(state["state"], "failed")
        self.assertIn("重新解析失败", state["error"])
        self.assertEqual(state["outputRevision"], old_output)
        self.assertEqual(entry.read_bytes(), old_zip)
        self.assertFalse(list(self.cache.glob(".parse-*")))
        self._run(force=True)
        self.assertTrue(self.translator.state(self.paper)["mineruCacheHit"])

    def test_cancellation_after_download_does_not_publish(self):
        def cancel_after_download(url, dest):
            path = self._download(url, dest)
            self.translator.cancel(self.paper)
            return path

        self.mineru.download.side_effect = cancel_after_download
        self._run()
        self.assertEqual(self.translator.state(self.paper)["state"], "cancelled")
        self.llm.chat.assert_not_called()
        self.assertFalse(self._entries())
        self.assertFalse(list(self.cache.glob(".parse-*")))
        self.mineru.download.side_effect = self._download
        self._run()
        self.assertEqual(self.translator.state(self.paper)["state"], "done")
        self.assertEqual(self.mineru.upload.call_count, 2)
        self.assertEqual(len(self._entries()), 1)

    def test_bytes_changed_during_snapshot_are_not_uploaded_or_cached(self):
        def swap_source(source, staging):
            self._write_pdf(PARAGRAPH + " Changed before upload.")
            return copyfile(source, staging)

        with patch("paperlib.domain.translate.copyfile", side_effect=swap_source):
            self._run()
        self.assertEqual(self.translator.state(self.paper)["state"], "failed")
        self.mineru._request.assert_not_called()
        self.assertFalse(self._entries())

    def test_disabled_mineru_uses_local_and_explicit_reparse_does_not_run(self):
        self._run()
        self.mineru.settings["enabled"] = False
        self._run(force=True)
        state = self.translator.state(self.paper)
        self.assertEqual(state["state"], "done")
        self.assertEqual(state["layoutEngine"], "pymupdf")
        self.assertFalse(state["mineruCacheHit"])
        self._run(reparse=True)
        state = self.translator.state(self.paper)
        self.assertEqual(state["state"], "failed")
        self.assertEqual(self.mineru.upload.call_count, 1)

    def test_invalid_cloud_payload_falls_back_and_is_not_cached(self):
        self.cache.mkdir(parents=True)
        legacy = self.cache / "result.zip"
        legacy.write_bytes(b"old unkeyed result")
        self.source_pages = {"unexpected": "not a parse"}
        self._run()
        state = self.translator.state(self.paper)
        self.assertEqual(state["state"], "done", state)
        self.assertEqual(state["layoutEngine"], "pymupdf")
        self.assertIn("已改用本地版面", state["warning"])
        self.assertFalse(self._entries())
        self.assertEqual(legacy.read_bytes(), b"old unkeyed result")

    def test_v2_fallback_without_page_layout_is_cacheable(self):
        def write_v2(_, dest):
            with ZipFile(dest, "w") as archive:
                archive.writestr("layout.json", "{}")
                archive.writestr("content_list_v2.json", json.dumps([[
                    {"type": "paragraph", "bbox": [76, 71, 672, 107], "content": {
                        "paragraph_content": [{"type": "text", "content": PARAGRAPH}],
                    }}
                ]]))
            return dest

        self.mineru.download.side_effect = write_v2
        self._run()
        self._run(force=True)
        self.assertEqual(self.mineru.download.call_count, 1)
        report = json.loads((self.cache.parent / "report.json").read_text(encoding="utf-8"))
        self.assertTrue(report["mineruCacheHit"])
        self.assertEqual(report["normalization"]["format"], "content_list_v2")


if __name__ == "__main__":
    unittest.main()
