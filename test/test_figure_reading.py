"""Offline workstation regressions with a real PDF, SQLite and HTTP routing."""
import concurrent.futures
import importlib.util
import os
import threading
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

    def test_followup_idempotence_context_and_cost(self):
        self.assertIsNone(self.get()["estimate"]["peakCny"])
        self.endpoint.update(baseURL="https://api.deepseek.com/v1", model="deepseek-v4-pro")
        self.assertFalse(self.get()["ready"])
        self.endpoint.update(model="deepseek-flash")
        preview = self.get()
        self.assertGreater(preview["estimate"]["peakCny"], .03)
        base = {k: preview[k] for k in ("revision", "target")}
        def send(**opts):
            return self.fx.json("POST", self.url, {**base, **opts})
        self.assertEqual(send(question="why?", turn=0)[0], 400)
        self.assertEqual(send(target="changed")[0], 400)
        self.chat.assert_not_called()
        self.chat.return_value = {"text": "first reading", "usage": {"prompt_tokens": 1500,
                                  "prompt_cache_hit_tokens": 500, "completion_tokens": 100}}
        reading = send()[1]["reading"]
        self.assertEqual(reading["usage"]["peakCny"], .00282)
        self.assertEqual(self.chat.call_args.args[1]["maxTokens"], preview["estimate"]["maxOutput"])
        for n in range(6):
            self.chat.return_value = {"text": f"answer-{n}"}
            def submit(_):
                return send(question=f"question-{n}", turn=n)
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                a, b = pool.map(submit, range(2))
            self.assertEqual(a, b)
            self.assertEqual(a[0], 200)
            self.assertEqual(self.chat.call_count, n + 2)
        prompt = self.chat.call_args.args[0][1]["content"][0]["text"]
        self.assertIn("first reading", prompt)
        self.assertIn("answer-4", prompt)
        self.assertNotIn("answer-0", prompt)
        self.assertEqual(send(question="stale", turn=0)[0], 400)
        self.assertEqual(send(question=" ", turn=6)[0], 400)
        self.assertEqual(send(question="x" * 601, turn=6)[0], 400)
        self.assertEqual(self.chat.call_count, 7)
        self.chat.return_value = {"text": "half", "finish_reason": "length"}
        self.assertEqual(send(question="next", turn=6)[0], 400)
        saved = self.get()["reading"]
        self.assertEqual(len(saved["turns"]), 6)
        self.assertEqual(saved["text"], "first reading")
        self.assertEqual(with_saved_readings(self.store, self.paper, [self.store.repo.get_figure(
            "reading-paper", self.id)])[0]["saved_reading"], "first reading")

    def test_manual_crop_is_local_preserved_and_scoped_to_pdf(self):
        url = "/api/papers/reading-paper/figures"
        def crop(**opts):
            return self.fx.json("POST", url + "/crop", {"page": 2, "rect": [.03, .04, .65, .13],
                                                        "caption": "Fig. 3. Signal", **opts})
        for opts in ({"page": 3}, {"page": True}, {"rect": [0, 0, 0, 0]}, {"rect": [0, 0, 1, 2]},
                     {"rect": [1, 1, 0, 0]}, {"caption": "x" * 1001}):
            self.assertEqual(crop(**opts)[0], 400)
        status, reply = crop()
        self.assertEqual(status, 200, reply)
        f = reply["figure"]
        self.assertTrue(f["hasImage"])
        with Image.open(self.fx.data_dir / f["imagePath"]) as img:
            self.assertGreater(img.width, img.height)
            self.assertLess(img.convert("L").getextrema()[0], 100)
        self.assertEqual(self.get()["reading"], None)
        self.assertEqual(len(self.store.repo.list_figures("reading-paper")), 2)
        def extract():
            self.assertEqual(self.fx.json("POST", url + "/extract", {"force": True})[0], 200)
            rows = self.fx.json("GET", url + "?workspace=1")[1]["figures"]
            return [r for r in rows if r["figureType"] == "manual"]
        items = extract()
        self.assertEqual([r["imagePath"] for r in items], [f["imagePath"]])
        self.assertEqual(items[0]["location"]["page"], 2)
        with pymupdf.open() as doc:
            doc.new_page()
            doc.save(self.store.papers_dir / "sample.pdf")
        self.assertEqual(extract(), [])
        self.chat.assert_not_called()

    def test_manual_panel_only_uses_matching_mentions(self):
        from paperlib.legacy.figure_anchor import find_figure_mentions_in_paper
        path = str(self.store.papers_dir / "sample.pdf")
        self.assertEqual(find_figure_mentions_in_paper(path, "Fig. 3a")[0]["page"], 2)
        self.assertFalse(find_figure_mentions_in_paper(path, "Fig. 3c"))

    def test_crop_edits_retain_id_and_protect_private_notes(self):
        url = "/api/papers/reading-paper/figures"
        def post(**data):
            return self.fx.json("POST", url + "/crop", data)
        def item():
            rows = self.fx.json("GET", url + "?workspace=1")[1]["figures"]
            return next(r for r in rows if r["figureType"] == "manual")
        self.assertEqual(post(id=self.id, action="delete")[0], 400)
        self.assertEqual(post(page=2, rect=[0, 0, .8, .35], number="Fig. 3", note="private")[0], 200)
        first = item()
        fid = first["id"]
        self.url = f"{url}/{fid}/reading"
        self.assertEqual(self.fx.json("POST", self.url, {"revision": self.get()["revision"]})[0], 200)
        self.assertNotIn("private", self.chat.call_args.args[0][1]["content"][0]["text"])
        version = first["location"]["version"]
        self.assertEqual(post(id=fid, number="Fig. 3", version=version, name="test", note="note")[0], 200)
        self.assertEqual(post(id=fid, version=version, action="delete")[0], 409)
        self.assertEqual(item()["readingStatus"], "saved")
        self.assertEqual(self.fx.json("POST", url + "/extract", {"force": True})[0], 200)
        self.assertEqual(item()["id"], fid)
        self.assertEqual(item()["location"]["note"], "note")
        self.assertEqual(post(id=fid, version=item()["location"]["version"],
                              page=1, rect=[.01, .02, .9, .2], caption="New")[0], 200)
        self.assertIsNone(self.get()["reading"])
        self.assertEqual(self.get()["previous"]["text"], "test result")
        self.assertEqual(post(id=fid, version=item()["location"]["version"], action="delete")[0], 200)
        self.assertEqual(self.fx.json("GET", self.url)[0], 404)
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
                page.get_by_role("button", name="引用 1", exact=True).click()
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

    @unittest.skipUnless(os.environ.get("CHROMIUM_PATH") and importlib.util.find_spec("playwright"),
                         "optional workstation browser test requires Chromium and Playwright")
    def test_browser_crop_batch_and_followup(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["CHROMIUM_PATH"])
            try:
                page = browser.new_page(viewport={"width": 1360, "height": 900})
                page.set_default_timeout(6500)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                def click(name):
                    page.get_by_role("button", name=name, exact=True).click()
                page.goto(self.fx.base + "/#/workstation?ids=reading-paper")
                click("查看原文")
                expect(page.locator(".page[data-page-number='1'] canvas").first).to_be_visible()
                click("框选存图")
                box = page.locator(".page[data-page-number='1']").first.bounding_box()
                page.mouse.move(box["x"] + 25, box["y"] + 45)
                page.mouse.down()
                page.mouse.move(box["x"] + 240, box["y"] + 135)
                page.mouse.up()
                page.get_by_label("选区图注").fill("Fig. 4. Example.")
                click("保存到图表")
                expect(page.locator(".rd-thumb[aria-pressed=true]")).to_contain_text("Fig. 4")
                click("批量解读")
                click("全选")
                click("核对用量")
                expect(page.get_by_text("开始解读 2 张")).to_be_visible()
                self.chat.assert_not_called()
                # Allow one in-flight request to finish, then resume only the remaining image.
                started, release = threading.Event(), threading.Event()
                def delayed(*args, **kwargs):
                    started.set()
                    release.wait(10)
                    return {"text": "test result"}
                self.chat.side_effect = delayed
                try:
                    click("开始解读 2 张")
                    self.assertTrue(started.wait(5))
                    click("停止后续解读")
                    with page.expect_response(lambda r: r.url.endswith("/reading") and r.request.method == "POST"):
                        release.set()
                finally:
                    release.set()
                self.chat.side_effect = None
                click("批量解读")
                click("全选")
                click("核对用量")
                expect(page.get_by_text("开始解读 1 张")).to_be_visible()
                self.assertEqual(self.chat.call_count, 1)
                click("开始解读 1 张")
                click("完成")
                self.assertEqual(self.chat.call_count, 2)
                click("批量解读")
                click("全选")
                click("核对用量")
                expect(page.get_by_text("已保存 · 跳过")).to_have_count(2)
                click("关闭")
                self.chat.return_value = {"text": "second result"}
                page.get_by_label("追问这张图").fill("why?")
                click("发送追问")
                expect(page.locator(".rd-answer").last).to_have_text("second result")
                page.reload()
                expect(page.locator(".rd-answer")).to_have_count(2)
                self.assertEqual(self.chat.call_count, 3)
                self.assertFalse(errors)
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

    def test_generate_only_visible_columns(self):
        self.store.insert_paper({"id": "hidden", "title": "hidden-title"})
        self.chat.return_value = {"text": '{"method":"synthetic"}'}
        code, payload = self.fx.json("POST", "/api/compare", {"workspace": True, "generate": True,
            "paperIds": ["reading-paper", "hidden"], "generateIds": ["reading-paper"]})
        self.assertEqual(code, 200)
        self.assertEqual([c["mode"] for c in payload["result"]["columns"]], ["generated", "local"])
        self.assertEqual(self.chat.call_count, 1)

    def test_named_workspaces_validate_and_do_not_delete_papers(self):
        path = "/api/workstation/projects"
        def post(**data):
            return self.fx.json("POST", path, data)
        snapshot = dict(ids=["reading-paper"], active="reading-paper", tab="figures", template="general",
                        views={}, selected={}, positions={}, layouts={}, compare={})
        self.assertEqual(post(action="save", name="test", snapshot={})[0], 400)
        code, data = post(action="save", name="sample", snapshot=snapshot)
        self.assertEqual(code, 200)
        p = data["projects"][0]
        self.assertEqual(self.fx.json("GET", path)[1]["projects"], [p])
        self.assertEqual(post(action="rename", id=p["id"], revision="older", name="new")[0], 409)
        updated = post(action="rename", id=p["id"], revision=p["revision"], name="new")[1]["projects"][0]
        self.assertEqual(updated["snapshot"], snapshot)
        self.assertEqual(post(action="delete", id=p["id"], revision=updated["revision"])[1]["projects"], [])
        self.assertTrue(self.store.find_paper("reading-paper"))
        self.chat.assert_not_called()

    def test_summary_of_visible_cells_is_opt_in_and_cached(self):
        self.store.insert_paper({"id": "b", "title": "Second", "notes": "personal",
                                 "summary": "We report a change in the signal."})
        body = {"workspace": True, "paperIds": ["b", "reading-paper"], "synthesis": True,
                "template": "general", "fields": ["question"]}
        def run(**params):
            return self.fx.json("POST", "/api/compare", {**body, **params})
        self.assertIsNone(run()[1]["report"])
        self.assertEqual(run(fields=[])[0], 400)
        self.chat.assert_not_called()
        self.assertEqual(run(generate=True)[1]["report"]["text"], "test result")
        prompt = self.chat.call_args.args[0][1]["content"]
        self.assertNotIn("personal", prompt)
        self.assertNotIn("主要结论", prompt)
        self.assertIsNotNone(run(generate=True)[1]["report"])
        self.assertEqual(self.chat.call_count, 1)
        self.assertIsNone(run(fields=["findings"])[1]["report"])

    def test_workspace_preserves_superscripts_and_reports_unmapped_glyphs(self):
        from paperlib.legacy.figure_anchor import reading_blocks
        page = unittest.mock.Mock()
        page.get_text.return_value = {"blocks": [{"type": 0, "bbox": [0, 0, 10, 10], "lines": [{"spans": [
            {"text": "3.52 × 10", "flags": 0}, {"text": "6", "flags": 1}, {"text": " M", "flags": 0},
            {"text": "−1", "flags": 1}, {"text": " (5.0\x060.1)", "flags": 0}]}]}]}
        self.assertEqual(list(reading_blocks(page))[0][1], "3.52 × 10⁶ M⁻¹ (5.0�0.1)")

    def test_deep_can_read_pdf_before_fulltext_is_indexed(self):
        self.assertFalse(self.store.get_text(self.paper["id"]))
        self.chat.return_value = {"text": '{"one_liner":"The signal rises."}'}
        status, _ = self.fx.json("POST", "/api/papers/reading-paper/deep-analysis", {"workspace": True})
        self.assertEqual(status, 200)
        self.assertIn("reaching 3.14 units", self.chat.call_args.args[0][1]["content"])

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
