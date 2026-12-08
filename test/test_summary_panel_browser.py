"""Offline browser acceptance: actual detail route, local HTTP/SSE, disposable SQLite, synthetic model.

Run with: CHROMIUM_PATH=/path/to/chrome python -m unittest test.test_summary_panel_browser -v
Set PAPERLIB_BROWSER_TESTS=1 to use an installed Chromium/Chrome on PATH instead.
Opt-in: the normal suite does not need Playwright for Python or a browser installation.
The native print dialog is intercepted; Chromium renders the actual print document as PDF.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from test.test_api_smoke import ServerFixture

BROWSER = os.environ.get("CHROMIUM_PATH")
if not BROWSER and os.environ.get("PAPERLIB_BROWSER_TESTS") == "1":
    BROWSER = shutil.which("chromium") or shutil.which("google-chrome")
FINAL = "正式结论：样例。 CANONICAL_RESULT"
ECHO = "===== 补充材料：SI =====\nSI_RAW_SENTINEL"
QUESTION, ANSWER = "PRIVATE_QUESTION_123", "PRIVATE_ANSWER_456"
PREVIOUS = "已保存的旧总结"
MODEL = "test-canonical-model"


@unittest.skipUnless(BROWSER and importlib.util.find_spec("playwright"), "requires Playwright and Chromium")
class SummaryPanelBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch(executable_path=BROWSER, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        import pymupdf

        self.fx = fx = ServerFixture()
        self.addCleanup(fx.stop)
        library = fx.services.library
        self.paper = library.create({"title": "Synthetic saved fixture", "aiSummary": PREVIOUS,
            "summaryZh": "摘要面板内容", "aiSummaryModel": "previous-model",
            "chat": [{"role": "user", "content": QUESTION}, {"role": "assistant", "content": ANSWER}]})["id"]
        self.empty = library.create({"title": "Synthetic empty fixture"})["id"]
        fx.services.llm.settings["model"] = MODEL
        original_settings = fx.services.llm.public_settings
        self.enterContext(patch.object(fx.services.llm, "public_settings",
            side_effect=lambda: {**original_settings(), "model": MODEL,
                                 "activeModel": {"provider": "internal", "model": "not-the-model-name"}}))
        self.enterContext(patch.object(fx.services.llm, "readiness", return_value={"ready": True}))
        with pymupdf.open() as pdf:
            pdf.new_page()
            blank = pdf.tobytes()
        status, _, _ = fx.call("POST", f"/api/papers/{self.paper}/attachments",
            raw=(blank, {"Content-Type": "application/pdf", "X-Filename": "blank-si.pdf"}))
        self.assertEqual(status, 201)
        fx.services.fulltext.save(self.paper, "X" * 20)

        self.ctx = self.browser.new_context()
        self.addCleanup(self.ctx.close)
        self.ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=fx.base)
        self.page = p = self.ctx.new_page()
        p.set_default_timeout(5000)
        p.add_init_script("""window.print = () => {
          (window.printDocs ??= []).push(document.querySelector('#export-doc').innerText);
        }""")
        # No external routes, real accounts, keys or model services used.
        self.ctx.route("**/*", lambda r: r.continue_() if
                       urlsplit(r.request.url).netloc == urlsplit(fx.base).netloc else r.abort())
        self.requests = []
        p.on("request", lambda req: self.requests.append(urlsplit(req.url).path))
        self.status = p.locator(".sum-chip-live")
        self.body = p.locator("#read-view-summary .ai-scroll")
        self.copy = p.get_by_role("button", name="复制 Markdown", exact=True)
        self.export = p.get_by_role("button", name="导出总结 PDF", exact=True)

    def open(self, paper):
        self.page.goto(self.fx.base + "/#/paper/" + paper)
        self.page.locator("#read-actions-summary").wait_for()

    def model(self, raw, gate=None, error=None):
        def stream(callback, _opts):
            callback(raw)
            if gate and not gate.wait(10):
                raise AssertionError("timed out waiting for the browser")
            if error:
                raise ValueError(error)
            return {"text": raw}
        return patch.object(self.fx.services.llm, "stream", side_effect=stream)

    def generate(self):
        self.page.locator("#read-actions-summary .split-main").click()

    def printed_pdf_text(self):
        import pymupdf
        with pymupdf.open(stream=self.page.pdf(), filetype="pdf") as pdf:
            text = "\n".join(page.get_text() for page in pdf)
        self.page.evaluate("dispatchEvent(new Event('afterprint'))")
        return text

    def stored(self):
        status, payload = self.fx.json("GET", "/api/papers/" + self.paper)
        self.assertEqual(status, 200)
        return payload["paper"]["aiSummary"]

    def test_canonical_actions_coverage_and_scoped_exports(self):
        from playwright.sync_api import expect
        self.open(self.paper)
        # attachments also needs settings. Summary must reuse it, not add a second request.
        self.assertEqual(self.requests.count("/api/ai/settings"), 1)
        gate = threading.Event()
        with self.model(FINAL + "\n" + ECHO, gate):
            try:
                self.generate()
                expect(self.body).to_contain_text("SI_RAW_SENTINEL")
                self.assertEqual(self.stored(), PREVIOUS)
                self.assertTrue(self.page.locator(".sum-acts").is_hidden())
                self.assertTrue(self.page.locator(".sum-acts button").first.is_disabled())
                self.assertTrue(self.page.locator(".sum-acts button").last.is_disabled())
            finally:
                gate.set()
            expect(self.status).to_contain_text("已生成并保存")
        self.assertEqual(self.stored(), FINAL)
        expect(self.body).to_have_text(FINAL)
        expect(self.page.get_by_text("本次输入：", exact=False)).to_contain_text("正文 20 字；未读入 SI 文字；⚠ 1 个 SI 未提取到文字")
        expect(self.page.get_by_title("未读入：blank-si.pdf")).to_be_visible()
        self.copy.click()
        self.assertEqual(self.page.evaluate("navigator.clipboard.readText()"), FINAL)

        chat_path = f"/api/papers/{self.paper}/chat"
        before = self.requests.count(chat_path)
        self.export.click()
        printed = self.page.evaluate("printDocs.at(-1)")
        for absent in (QUESTION, ANSWER, "与这篇文献的对话", "SI_RAW_SENTINEL", "摘要面板内容"):
            self.assertNotIn(absent, printed)
        self.assertIn(FINAL, printed)
        pdf_text = self.printed_pdf_text()
        self.assertIn("CANONICAL_RESULT", pdf_text)
        for absent in (QUESTION, ANSWER, "SI_RAW_SENTINEL"):
            self.assertNotIn(absent, pdf_text)
        self.assertEqual(self.requests.count(chat_path), before)
        self.page.get_by_role("button", name="更多操作", exact=True).click()
        self.page.get_by_role("button", name="⤓ 导出 AI 总结与对话（PDF）").click()
        self.page.wait_for_function("window.printDocs?.length === 2")
        printed = self.page.evaluate("printDocs.at(-1)")
        for present in (QUESTION, ANSWER, FINAL, "摘要面板内容"):
            self.assertIn(present, printed)
        self.assertNotIn("SI_RAW_SENTINEL", printed)
        pdf_text = self.printed_pdf_text()
        for present in (QUESTION, ANSWER, "CANONICAL_RESULT"):
            self.assertIn(present, pdf_text)
        self.assertNotIn("SI_RAW_SENTINEL", pdf_text)
        self.assertEqual(self.requests.count(chat_path), before + 1)
        self.page.reload()
        expect(self.body).to_have_text(FINAL)
        self.assertEqual(self.page.get_by_text("本次输入：", exact=False).count(), 0)

    def test_echo_only_error_and_eof_preserve_saved_result(self):
        from playwright.sync_api import expect
        self.open(self.paper)
        for raw, error, status in [(ECHO, None, "本次未保存，保留原总结"),
                                   (ECHO, "fixture error", "生成失败：fixture error")]:
            with self.model(raw, error=error):
                self.generate()
                expect(self.status).to_have_text(status)
            expect(self.body).to_have_text(PREVIOUS)
            self.assertEqual(self.stored(), PREVIOUS)
        self.page.route("**/api/ai/summarize", lambda r: r.fulfill(
            content_type="text/event-stream", body='data: {"type":"delta","text":"UNCLEAN"}\n\n'))
        self.generate()
        expect(self.status).to_contain_text("未收到保存确认")
        expect(self.body).to_have_text(PREVIOUS)
        self.copy.click()
        self.assertEqual(self.page.evaluate("navigator.clipboard.readText()"), PREVIOUS)
        self.page.reload()
        expect(self.body).to_have_text(PREVIOUS)

    def test_switch_ignores_late_stream_and_empty_model_uses_nested_settings(self):
        from playwright.sync_api import expect
        self.open(self.paper)
        gate = threading.Event()
        with self.model(FINAL + "\n" + ECHO, gate):
            try:
                self.generate()
                expect(self.body).to_contain_text("SI_RAW_SENTINEL")
                self.page.evaluate("(id) => location.hash = '/paper/' + id", self.empty)
                expect(self.body).to_contain_text("当前模型：" + MODEL)
                self.assertNotIn("not-the-model-name", self.body.inner_text())
                self.assertTrue(self.export.is_hidden())
            finally:
                gate.set()
            self.page.wait_for_function("""() => performance.getEntriesByType('resource')
                .some(e => e.name.endsWith('/api/ai/summarize') && e.responseEnd > 0)""")
        expect(self.body).not_to_contain_text(FINAL)
        self.assertTrue(self.status.is_hidden())
        self.assertEqual(self.requests.count("/api/ai/settings"), 2)
        with self.model(ECHO):
            self.generate()
            expect(self.status).to_have_text("本次未保存总结")
            expect(self.body).to_contain_text("还没有生成结构化中文总结")
            expect(self.page.get_by_text("本次输入：未读入正文", exact=True)).to_be_visible()
            self.assertTrue(self.export.is_hidden())

    def test_unconfirmed_terminal_never_commits_even_with_conflicting_text(self):
        from playwright.sync_api import expect
        import json

        self.open(self.paper)
        for done in [{"saved": False, "text": "UNSAVED"}, {"saved": True, "text": "  "},
                     {"text": "MISSING_SAVE_FLAG"}]:
            with self.subTest(done=done):
                def terminal(route):
                    frames = [{"type": "delta", "text": "RAW"}, {"type": "done", **done}]
                    route.fulfill(content_type="text/event-stream",
                                  body="".join("data: " + json.dumps(f) + "\n\n" for f in frames))
                self.page.route("**/api/ai/summarize", terminal)
                self.generate()
                expect(self.page.locator("#read-actions-summary .split-main")).to_be_enabled()
                expect(self.status).to_have_text("本次未保存，保留原总结")
                expect(self.body).to_have_text(PREVIOUS)
                self.page.unroute("**/api/ai/summarize", terminal)

    def test_late_settings_cannot_update_departed_card(self):
        from playwright.sync_api import expect

        held = []
        self.page.route("**/api/ai/settings", lambda r: held.append(r) if not held else r.continue_())
        self.open(self.empty)
        expect(self.body).to_contain_text("还没有生成结构化中文总结")
        self.page.evaluate("window.oldModelChip = document.querySelector('.sum-empty-model')")
        self.page.evaluate("(id) => location.hash = '/paper/' + id", self.paper)
        expect(self.body).to_have_text(PREVIOUS)
        with self.page.expect_event("requestfinished",
                predicate=lambda r: r == held[0].request):
            held[0].fulfill(json={"ok": True, "settings": {"model": "STALE_MODEL"}})
        self.assertEqual(self.page.evaluate("oldModelChip.textContent"), "")
        self.assertNotIn("STALE_MODEL", self.page.locator("#read-view-summary").inner_text())
