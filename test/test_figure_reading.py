"""Offline workstation regressions with a real PDF, SQLite and HTTP routing."""
import concurrent.futures
import importlib.util
import os
import unittest
from unittest.mock import patch

import pymupdf
from PIL import Image

from paperlib.domain.figure_reading import with_saved_readings
from test.test_api_smoke import ServerFixture


class FigureReadingTest(unittest.TestCase):
    def setUp(self):
        self.fx = ServerFixture()
        self.addCleanup(self.fx.stop)
        self.store = self.fx.store
        self.paper = {"id": "reading-paper", "title": "A sample", "pdfFile": "sample.pdf"}
        self.store.insert_paper(self.paper)
        pdf = pymupdf.open()
        pdf.new_page().insert_text((40, 80), "Fig. 3. Signal during cooling.")
        pdf.new_page().insert_text((40, 80), "The signal rises in Fig. 3a, reaching 3.14 units.")
        pdf.save(self.store.papers_dir / "sample.pdf")
        pdf.close()
        self.image = self.fx.data_dir / "images" / "crop.png"
        self.image.parent.mkdir(exist_ok=True)
        Image.new("RGB", (20, 20), "white").save(self.image)
        self.row = {"imagePath": "images/crop.png", "figIndex": 3, "caption": "Fig. 3. Signal during cooling."}
        self.replace()
        self.llm = self.fx.services.llm
        self.endpoint = {**self.llm.request_config(), "baseURL": "http://127.0.0.1", "protocol": "openai-chat", "inputTypes": ["text", "image"], "model": "offline-test"}
        for prop, value in [("request_config", self.endpoint), ("readiness", {"ready": True})]:
            mock = patch.object(self.llm, prop, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        mock = patch.object(self.llm, "chat", return_value={"text": "test result", "finish_reason": "stop"})
        self.chat = mock.start()
        self.addCleanup(mock.stop)

    def replace(self):
        self.store.repo.insert_figures(self.paper["id"], [self.row])
        self.id = self.store.repo.list_figures(self.paper["id"])[0]["id"]
        self.url = f'/api/papers/reading-paper/figures/{self.id}/reading'

    def get(self):
        status, p = self.fx.json("GET", self.url)
        self.assertEqual(status, 200, p)
        return p

    def test_preview_then_concurrent_requests_bill_once(self):
        p = self.get()
        self.assertIsNone(p["reading"])
        self.assertEqual([x["page"] for x in p["evidence"]], [2])
        self.assertIn("3.14", p["evidence"][0]["snippet"])
        self.chat.assert_not_called()
        def submit(_):
            return self.fx.json("POST", self.url, {"revision": p["revision"]})
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(submit, range(2)))
        self.assertEqual([r[0] for r in results], [200, 200], results)
        self.assertEqual(self.chat.call_count, 1)
        content = self.chat.call_args.args[0][-1]["content"]
        self.assertIn("3.14", content[0]["text"])
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.replace()
        self.assertEqual(self.get()["reading"]["text"], "test result")
        rows = self.store.repo.list_figures(self.paper["id"])
        self.assertIn("saved_reading", with_saved_readings(self.store, self.paper, rows)[0])
        Image.new("RGB", (22, 22), "blue").save(self.image)
        self.assertIsNone(self.get()["reading"])
        self.assertNotIn("saved_reading", with_saved_readings(self.store, self.paper, rows)[0])
        self.assertEqual(submit(0)[0], 400)
        self.assertEqual(self.chat.call_count, 1)

    def test_failures_and_paper_scope(self):
        p = self.get()
        self.store.insert_paper({"id": "other", "title": "Other"})
        self.assertEqual(self.fx.json("GET", self.url.replace("reading-paper", "other"))[0], 404)
        self.endpoint["inputTypes"] = ["text"]
        self.assertFalse(self.get()["ready"])
        self.assertEqual(self.fx.json("POST", self.url, {"revision": p["revision"]})[0], 400)
        self.chat.assert_not_called()
        self.endpoint["inputTypes"].append("image")
        self.chat.return_value = {"text": "partial", "finish_reason": "length"}
        self.assertEqual(self.fx.json("POST", self.url, {"revision": p["revision"]})[0], 400)
        self.assertIsNone(self.get()["reading"])
        self.image.unlink()
        self.assertEqual(self.fx.json("GET", self.url)[0], 404)

    @unittest.skipUnless(os.environ.get("CHROMIUM_PATH") and importlib.util.find_spec("playwright"),
                         "optional workstation browser test requires Chromium and Playwright")
    def test_browser_generate_switch_tools_reopen_and_jump(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["CHROMIUM_PATH"])
            try:
                page = browser.new_page(viewport={"width": 1360, "height": 900})
                page.goto(self.fx.base + "/#/workstation?ids=reading-paper")
                page.get_by_role("button", name="解读这张图", exact=True).click()
                expect(page.locator(".ws-answer")).to_have_text("test result")
                tools = page.get_by_role("navigation", name="工作站工具", exact=True)
                tools.get_by_role("button", name="深度分析", exact=True).click()
                expect(page.get_by_role("button", name="开始分析", exact=True).last).to_be_visible()
                tools.get_by_role("button", name="图表解读", exact=True).click()
                expect(page.locator(".ws-answer")).to_have_text("test result")
                page.reload()
                expect(page.locator(".ws-answer")).to_have_text("test result")
                page.get_by_role("button", name="PDF 第 2 页", exact=True).click()
                expect(page.get_by_role("textbox", name="当前页码")).to_have_value("2")
                expect(page.locator(".rd-marker")).to_be_visible()
                page.get_by_role("button", name="返回", exact=True).click()
                page.get_by_role("button", name="文献详情", exact=True).click()
                page.locator(".detail-actions").get_by_role("button", name="文献工作站").click()
                expect(page.locator(".ws-answer")).to_have_text("test result")
                self.assertEqual(self.chat.call_count, 1)
            finally:
                browser.close()

    def test_preview_has_no_paid_calls_and_each_column_is_cached_independently(self):
        for pid in ("b", "c"):
            self.store.insert_paper({"id": pid, "title": "Sample " + pid,
                                     "notes": "private-note", "summary": "We report a binding constant of 100."})
        templates = self.fx.json("GET", "/api/compare/templates?workspace=1")[1]["templates"]
        self.assertIn("recognition", {t["id"] for t in templates})
        path = "/api/papers/reading-paper/deep-analysis?workspace=1"
        self.assertFalse(self.fx.json("GET", path)[1]["saved"])
        self.assertIsNone(self.store.repo.get_analysis("reading-paper", "deep"))

        def compare(ids, generate=False, template="recognition"):
            status, payload = self.fx.json("POST", "/api/compare", {
                "paperIds": ids, "workspace": True, "template": template, "generate": generate})
            self.assertEqual(status, 200, payload)
            return [col["mode"] for col in payload["result"]["columns"]]

        self.assertEqual(compare(["reading-paper", "b"]), ["local", "local"])
        self.chat.assert_not_called()
        self.chat.return_value = {"text": '{"affinity":"sample"}'}
        self.assertEqual(compare(["reading-paper", "b"], True), ["generated", "generated"])
        self.assertNotIn("private-note", self.chat.call_args.args[0][1]["content"])
        self.assertEqual(compare(["b", "reading-paper", "c"], True), ["cached", "cached", "generated"])
        self.assertEqual(compare(["c", "b"]), ["cached", "cached"])
        self.assertEqual(compare(["c", "b"], template="general"), ["local", "local"])
        self.assertEqual(self.chat.call_count, 3)
        self.store.set_text("b", "We report a new text with a changed numerical value.")
        self.assertEqual(compare(["c", "b"]), ["cached", "local"])
        self.chat.return_value = {"text": "invalid json"}
        self.assertEqual(compare(["c", "b"], True), ["cached", "failed"])
        self.assertEqual(compare(["c", "b"]), ["cached", "local"])

    def test_workspace_preserves_superscripts_and_reports_unmapped_glyphs(self):
        from paperlib.legacy.figure_anchor import reading_blocks
        page = unittest.mock.Mock()
        page.get_text.return_value = {"blocks": [{"type": 0, "bbox": [0, 0, 10, 10], "lines": [{"spans": [
            {"text": "3.52 × 10", "flags": 0}, {"text": "6", "flags": 1}, {"text": " M", "flags": 0},
            {"text": "−1", "flags": 1}, {"text": " (5.0\x060.1)", "flags": 0}]}]}]}
        self.assertEqual(list(reading_blocks(page))[0][1], "3.52 × 10⁶ M⁻¹ (5.0�0.1)")

    def test_failed_retry_preserves_saved_model_analysis(self):
        previous = {"model": "original", "fields": {"主要结果": "previous finding"}}
        self.store.repo.save_analysis(self.paper["id"], "deep", previous)
        self.chat.side_effect = RuntimeError("offline")
        status, result = self.fx.json("POST", "/api/papers/reading-paper/deep-analysis",
                                      {"force": True, "workspace": True})
        self.assertEqual(status, 200)
        self.assertIn("warning", result)
        self.assertEqual(self.store.repo.get_analysis(self.paper["id"], "deep"), previous)

    def test_figure_number_and_language_boundaries(self):
        from paperlib.legacy.figure_anchor import extract_figure_identity
        for caption, good, bad in [("图3 光谱", "见图3b所示", "图30"),
                                   ("表1 数据", "如表1所示", "如图1所示"),
                                   ("Fig. 3. Signal", "Fig. 3b", "Fig. 3.1")]:
            pattern = extract_figure_identity(caption)["pattern"]
            self.assertRegex(good, pattern)
            self.assertNotRegex(bad, pattern)
        self.assertFalse(extract_figure_identity("", "raster"))

    def test_native_image_payloads(self):
        msg = [{"role": "user", "content": [{"type": "text", "text": "read"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]}]
        for proto in ("openai-chat", "openai-responses", "gemini", "anthropic-messages"):
            with self.subTest(proto=proto):
                payload = self.llm._payload({}, msg, False, {**self.endpoint, "protocol": proto})
                if proto == "gemini":
                    self.assertEqual(payload["contents"][0]["parts"][1]["inlineData"]["data"], "QUJD")
                elif proto == "anthropic-messages":
                    self.assertEqual(payload["messages"][0]["content"][1]["source"]["data"], "QUJD")
                elif proto == "openai-responses":
                    self.assertEqual(payload["input"][0]["content"][1]["type"], "input_image")
                else:
                    self.assertEqual(payload["messages"], msg)
