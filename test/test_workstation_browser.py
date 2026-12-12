"""Real browser coverage for the workstation shell and reading tools (no network model)."""
import os
import importlib.util
import unittest
import threading
from unittest.mock import patch
from paperlib.assets import sha256_file

import pymupdf
from PIL import Image
from test.test_api_smoke import ServerFixture


@unittest.skipUnless(os.environ.get("CHROMIUM_PATH") and importlib.util.find_spec("playwright"), "needs Chromium")
class DeskBrowser(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright, expect
        self.expect = expect
        self.fx = ServerFixture()
        self.addCleanup(self.fx.stop)
        db = self.fx.store
        for index, pid in enumerate(["alpha", "beta", "gamma"]):
            db.insert_paper({"id": pid, "title": "Sensor " + pid, "pdfFile": pid + ".pdf"})
            with pymupdf.open() as doc:
                for n in range(1, 8):
                    page = doc.new_page()
                    page.insert_text((45, 90), f"We report the challenging signal at {index + n} nm in Fig. {n}.")
                doc.save(db.papers_dir / (pid + ".pdf"))
            file = self.fx.data_dir / "images" / (pid + ".png")
            file.parent.mkdir(exist_ok=True)
            Image.new("RGB", (640, 410), "gray").save(file)
            db.repo.insert_figures(pid, [{"figIndex": n, "caption": f"Fig. {n}. Sensor {pid}",
                                         "imagePath": "images/" + file.name} for n in (1, 2)])
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(executable_path=os.environ["CHROMIUM_PATH"])
        self.addCleanup(browser.close)
        self.p = browser.new_page(viewport={"width": 1440, "height": 900})
        self.p.set_default_timeout(4500)
        self.errors = []
        self.p.on("pageerror", lambda e: self.errors.append(str(e)))
        self.p.goto(self.fx.base + "/#/workstation?ids=alpha,beta,gamma")
        self.p.locator(".rd-canvas img").wait_for()
        if self.p.locator(".notice-close").is_visible():
            self.p.locator(".notice-close").click()

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def click(self, name):
        self.p.get_by_role("button", name=name, exact=True).click()

    def test_library_roundtrip_and_selected_papers(self):
        p = self.p
        self.click("工作站首页")
        p.locator(".rd-library-link").click()
        p.locator(".fld-home-card--uncat").click()
        checks = p.locator("[data-paper-check]")
        self.expect(checks).to_have_count(3)
        nav = p.locator(".nav").inner_text()
        self.assertLess(nav.index("我的收藏"), nav.index("文献工作站"))
        self.assertLess(nav.index("文献工作站"), nav.index("搜索"))
        checks.nth(1).check()
        checks.first.check()
        expected = [checks.nth(i).get_attribute("data-paper-check") for i in (1, 0)]
        p.locator(".bulk-actions").get_by_role("button", name="文献工作站").click()
        self.expect(p.locator(".rd-pick")).to_have_count(2)
        for i, pid in enumerate(expected):
            self.expect(p.locator(".rd-pick").nth(i)).to_contain_text(pid)
        self.click("文献详情")
        self.expect(p.locator(".detail-actions button.primary").filter(has_text="文献工作站")).to_be_visible()

    def test_detail_actions_and_folder_roundtrip(self):
        p = self.p
        self.click("文献详情")
        actions = p.locator(".detail-actions")
        labels = ["引用", "文献工作站"]
        if "Windows" in p.evaluate("navigator.userAgent"):
            labels.append("新建 EndNote 库")
        labels.extend(["导出 EndNote 题录", "查看 PDF", "图表"])
        self.expect(actions.locator("button.btn")).to_have_text(labels)

        header = p.locator(".detail-head .meta-folder")
        info = p.locator(".meta-rows .meta-folder")
        picker = p.locator(".fld-modal")
        notes = p.get_by_role("textbox", name="读书笔记")
        notes.fill("未保存的笔记")
        self.expect(header).to_contain_text("未分类")
        header.click()
        for name in ("材料", "光谱"):
            picker.get_by_placeholder("新文件夹名").fill(name)
            picker.get_by_role("button", name="＋ 新建").click()
            self.expect(picker.locator(".fld-pick-path")).to_contain_text(name)
        picker.get_by_role("button", name="确定").click()
        for chip in (header, info):
            self.expect(chip).to_contain_text("材料 / 光谱")
        self.expect(p.locator(".meta-rows").first).to_contain_text("材料/光谱/alpha.pdf")
        self.expect(notes).to_have_value("未保存的笔记")
        self.assertTrue((self.fx.store.papers_dir / "材料/光谱/alpha.pdf").is_file())
        p.reload()
        self.expect(header).to_contain_text("材料 / 光谱")
        info.click()
        self.expect(picker.locator(".fld-pick-path")).to_have_text("材料 / 光谱")
        picker.locator(".fld-row--root").click()
        picker.get_by_role("button", name="确定").click()
        self.expect(header).to_contain_text("未分类")
        self.assertTrue((self.fx.store.papers_dir / "alpha.pdf").is_file())
        actions.get_by_role("button", name="文献工作站").click()
        self.expect(p.locator(".rd-pick strong")).to_have_text(["Sensor alpha"])

    def test_view_original_prioritizes_figure_over_last_pdf_position(self):
        db = self.fx.store
        db.repo.insert_figures("alpha", [
            {"figIndex": n, "caption": f"Fig. {n}. Signal", "imagePath": "images/alpha.png",
             "pdfLocation": {"page": n + 1, "y": .4, "rect": [.1, .4, .6, .5]}}
            for n in (1, 2)])
        self.p.reload()
        for page in ("2", "3"):
            self.click("查看原文")
            self.expect(self.p.get_by_role("textbox", name="当前页码")).to_have_value(page)
            self.expect(self.p.locator(f".page[data-page-number='{page}'] .rd-marker")).to_be_visible()
            self.click("返回")
            self.click("下一张")

    def test_tabs_and_resize(self):
        p = self.p
        self.click("下一张")
        self.click("放大")
        tabs = p.locator(".rd-pick")
        tabs.nth(1).click()
        self.expect(p.locator(".rd-thumb[aria-pressed=true]")).to_contain_text("beta")
        tabs.first.click()
        self.expect(p.locator(".rd-percent")).to_have_text("125%")
        self.expect(p.locator(".rd-thumb[aria-pressed=true]")).to_contain_text("Fig. 2")
        grip = p.locator(".rd-left")
        grip.hover()
        p.mouse.down()
        p.mouse.move(grip.bounding_box()["x"] + 60, 420)
        p.mouse.up()
        self.assertGreater(p.locator(".rd-sidebar").bounding_box()["width"], 245)
        self.click("深度分析")
        self.expect(p.locator(".rd-sidebar")).to_have_css("width", "220px")
        self.click("图表解读")
        self.assertGreater(p.locator(".rd-sidebar").bounding_box()["width"], 245)
        grip.dblclick()
        self.expect(p.locator(".rd-sidebar")).to_have_css("width", "220px")
        tabs.first.drag_to(tabs.last)
        self.expect(tabs.last).to_contain_text("alpha")
        tabs.first.click(button="middle")
        self.expect(tabs).to_have_count(2)
        p.reload()
        self.expect(p.locator(".rd-percent")).to_have_text("125%")
        self.click("专注模式")
        self.expect(p.locator(".rd-sidebar")).to_be_hidden()
        p.keyboard.press("Escape")
        self.expect(p.locator(".rd-sidebar")).to_be_visible()

    def test_crop_menu_and_undo(self):
        p = self.p
        self.fx.json("POST", "/api/papers/alpha/figures/crop", {
            "name": "curve", "page": 1, "rect": [.1, .05, .85, .3]})
        p.reload()
        self.click("curve")
        self.click("当前图片操作")
        self.click("编辑图片信息")
        p.get_by_label("图片名称").fill("signal")
        p.get_by_label("原文图号").fill("Fig. 1")
        self.click("保存修改")
        self.expect(p.locator(".rd-thumb[aria-pressed=true]")).to_contain_text("signal")
        self.click("图片操作 signal")
        self.click("删除图片")
        self.click("确认删除")
        self.expect(p.locator(".rd-thumb")).to_have_count(2)
        self.click("撤销删除")
        self.expect(p.locator(".rd-thumb[aria-pressed=true]")).to_contain_text("signal")
        p.locator(".rd-find select").select_option(label="手动")
        self.expect(p.locator(".rd-thumb")).to_have_count(1)
        self.click("紧凑")
        self.expect(p.locator(".rd-thumb img")).to_be_hidden()

    def test_report_evidence_and_pdf_kept_together(self):
        p = self.p
        self.click("深度分析")
        self.expect(p.locator(".rd-inspect")).to_contain_text("原句提及的图表")
        p.locator(".rd-report .rd-link").first.click()
        self.expect(p.locator(".rd-marker")).to_be_visible()
        pdf = p.locator(".rd-pdf").bounding_box()
        report = p.locator(".rd-report").bounding_box()
        self.assertLess(pdf["x"] + pdf["width"], report["x"])
        p.locator(".rd-proof-grip").press("ArrowLeft")
        self.assertLess(p.locator(".rd-pdf").bounding_box()["width"], pdf["width"])
        self.click("返回")
        self.expect(p.locator(".rd-sidebar")).to_be_visible()
        p.locator(".rd-chapter-btn").nth(2).click()
        self.expect(p.locator(".rd-inspect .rd-byline")).to_contain_text("结果与证据")
        self.click("图表 2")
        p.locator(".rd-related button:visible").first.click()
        self.expect(p.locator(".rd-canvas")).to_be_visible()
        self.click("深度分析")
        self.expect(p.locator(".rd-inspect .rd-byline")).to_contain_text("结果与证据")

    def test_comparison_filters_pin_and_width(self):
        p = self.p
        self.click("横向对比")
        p.locator(".rd-table").wait_for()
        self.expect(p.locator(".rd-sidebar")).to_be_hidden()
        p.get_by_label("对比模板").select_option("recognition")
        self.expect(p.locator(".rd-table tbody tr")).to_have_count(7)
        self.click("仅看差异")
        self.expect(p.locator(".rd-table tbody tr")).to_have_count(0)
        self.click("仅看差异")
        p.get_by_role("button", name="设为基准").nth(1).click()
        self.expect(p.locator(".rd-col-title").first).to_contain_text("beta")
        p.locator(".rd-fields summary").click()
        p.locator(".rd-fields input").first.uncheck()
        p.locator(".rd-fields summary").click()
        p.locator(".rd-columns summary").click()
        p.locator(".rd-columns input").last.uncheck()
        p.locator(".rd-columns summary").click()
        p.locator(".rd-table .rd-handle").first.press("ArrowRight")
        p.reload()
        self.expect(p.locator(".rd-table tbody tr")).to_have_count(6)
        self.expect(p.locator(".rd-col-title")).to_have_count(2)
        self.expect(p.locator(".rd-col-title").first).to_contain_text("beta")
        self.click("综合分析")
        self.expect(p.locator(".rd-synthesis")).to_contain_text("Sensor alpha")
        self.expect(p.locator(".rd-synthesis")).not_to_contain_text("Sensor gamma")

    def test_restore_saved_project_without_browser_storage(self):
        p = self.p
        self.click("下一张")
        self.click("放大")
        self.click("横向对比")
        p.get_by_label("对比模板").select_option("recognition")
        self.expect(p.locator(".rd-table tbody tr")).to_have_count(7)
        p.locator(".rd-fields summary").click()
        p.locator(".rd-fields input").first.uncheck()
        p.locator(".rd-fields summary").click()
        self.click("保存工作区")
        p.get_by_label("工作区名称").fill("研读计划")
        self.click("保存")
        self.expect(p.locator(".rd-dialog")).to_have_count(0)
        self.click("工作站首页")
        self.expect(p.locator(".rd-open-project")).to_have_text("研读计划")
        p.evaluate("localStorage.clear()")
        p.reload()
        self.click("研读计划")
        self.expect(p.locator(".rd-table tbody tr")).to_have_count(6)
        self.click("图表解读")
        self.expect(p.locator(".rd-percent")).to_have_text("125%")
        self.expect(p.locator(".rd-thumb[aria-pressed=true]")).to_contain_text("Fig. 2")
        self.click("工作站首页")
        self.click("重命名 研读计划")
        p.get_by_label("工作区名称").fill("新名称")
        self.click("确认重命名")
        self.click("移除 新名称")
        self.click("确认移除")
        self.expect(p.locator(".rd-open-project")).to_have_count(0)
        self.expect(p.locator(".rd-selector .rd-result")).to_have_count(3)

    def test_resume_pdf_and_keyboard_save(self):
        p = self.p
        self.click("查看原文")
        p.locator(".rd-pdf-host canvas").first.wait_for()
        p.locator(".rd-pick").nth(1).click()
        self.expect(p.locator(".rd-pdf")).to_have_count(0)
        p.locator(".rd-pick").first.click()
        p.locator(".rd-pdf-host canvas").first.wait_for()
        p.keyboard.press("Control+s")
        p.get_by_label("工作区名称").fill("读到这里")
        self.click("保存")
        self.expect(p.locator(".rd-dialog")).to_have_count(0)
        self.click("返回")
        self.click("工作站首页")
        self.click("读到这里")
        self.expect(p.locator(".rd-pdf-host canvas").first).to_be_visible()
        self.click("返回")
        p.keyboard.press("Control+k")
        self.expect(p.get_by_role("dialog", name="添加文献")).to_have_count(1)

    def test_recrop_and_narrow_reader(self):
        p=self.p
        click=self.click
        expect=self.expect
        def draw():
            layer=p.locator(".lv-pdf-region-layer")
            layer.wait_for()
            page=p.locator(".page[data-page-number='1'] canvas").first
            page.wait_for()
            rect=page.bounding_box()
            p.mouse.move(rect['x']+30,rect['y']+38)
            p.mouse.down()
            p.mouse.move(rect['x']+270,rect['y']+152,steps=10)
            p.mouse.up()
            p.get_by_label("选区图注").wait_for()
        click("添加图片")
        draw()
        p.get_by_label("图片名称").fill("选择范围一")
        p.get_by_label("原文图号").fill("Fig. 1")
        click("保存到图表")
        expect(p.locator(".rd-thumb[aria-pressed=true]")).to_contain_text("选择范围一")
        click("当前图片操作")
        click("重新裁剪")
        p.locator(".rd-marker").wait_for()
        draw()
        p.get_by_label("图片名称").fill("替换后范围")
        click("替换当前图片")
        expect(p.locator(".rd-thumb[aria-pressed=true]")).to_contain_text("替换后范围")
        expect(p.locator(".rd-thumb")).to_have_count(3)
        click("当前图片操作")
        click("重新裁剪")
        draw()
        p.get_by_label("图片名称").fill("另存后的范围")
        click("另存为新图片")
        expect(p.locator(".rd-thumb")).to_have_count(4)
        expect(p.locator(".rd-thumb[aria-pressed=true]")).to_contain_text("另存后的范围")
        click("深度分析")
        p.locator(".rd-report .rd-link").first.click()
        p.locator(".rd-marker").wait_for()
        p.set_viewport_size({'width':720,'height':860})
        expect(p.locator(".rd-pdf")).to_be_visible()
        expect(p.locator(".rd-report")).to_be_visible()
        click("返回")
        click("图表解读")
        click("展开或收起目录")
        expect(p.locator(".rd-sidebar")).to_be_visible()
        click("替换后范围")
        expect(p.locator(".rd-sidebar")).to_be_hidden()

    def install_translation(self):
        paper = self.fx.store.find_paper("alpha")
        tr = self.fx.services.translator
        path = tr.pdf_path(paper)
        path.parent.mkdir(parents=True, exist_ok=True)
        with pymupdf.open() as doc:
            for n in range(7):
                doc.new_page().insert_text((50, 70), f"Translation page {n+1}")
            doc.save(path)
        tr._write_state("alpha", state="done", outputSource=paper["pdfFile"],
                        outputRevision=sha256_file(path), outputSourceHash=sha256_file(self.fx.store.original_pdf_path(paper)))

    def test_figure_directory_navigates_current_pdf_with_broken_images(self):
        p = self.p
        self.install_translation()
        self.fx.store.repo.insert_figures("alpha", [
            {"figIndex": 1, "caption": "Fig. 1. Response", "imagePath": "images/alpha.png",
             "pdfLocation": {"page": 2, "rect": [.1, .32, .7, .56], "image": True}},
            {"figIndex": 2, "caption": "Fig. 2. Spectrum", "imagePath": "images/missing.png",
             "pdfLocation": {"page": 6, "rect": [.1, .48, .8, .7], "image": True}},
            {"figIndex": 3, "caption": "Fig. 3. Unknown location"}])
        p.route("**/api/figures/*/image", lambda r: r.fulfill(status=404))
        p.reload()
        page = p.get_by_role("textbox", name="当前页码")
        reader = p.locator(".rd-pdf .lv-pdf-viewer")
        zoom = reader.locator(".lv-pdf-zoom")
        selected = p.locator(".rd-thumb[aria-pressed=true]")
        self.click("在 PDF 中查看")
        self.expect(page).to_have_value("2")
        for language in ("原文", "翻译"):
            if language == "翻译":
                self.expect(p.locator(".rd-pdf .pdf-lang-btn").last).to_have_attribute("aria-disabled", "false")
                self.click("翻译")
                self.expect(reader.locator(".textLayer").filter(has_text="Translation page 2")).to_be_visible()
            instance = reader.element_handle()
            reader.get_by_title("放大（最大 300%）").click()
            scale = zoom.text_content()
            for number, target in [(2, 6), (1, 2)]:
                self.click(f"Fig. {number}")
                self.expect(selected).to_contain_text(f"Fig. {number}")
                self.expect(page).to_have_value(str(target))
                self.expect(reader.locator(f".page[data-page-number='{target}'] .rd-marker")).to_be_in_viewport()
                self.expect(reader.locator(".rd-marker")).to_have_count(1)
                self.expect(p.locator(".pdf-lang-btn[aria-pressed=true]")).to_have_text(language)
                self.expect(zoom).to_have_text(scale)
                self.assertTrue(instance.evaluate("el => el.isConnected"))
        page.fill("5")
        page.press("Enter")
        self.expect(reader.locator(".page[data-page-number='5'] canvas").first).to_be_in_viewport()
        self.click("Fig. 1")
        self.expect(page).to_have_value("2")
        with p.expect_response("**/api/papers/alpha?figure=*"):
            self.click("Fig. 3")
        self.expect(reader.locator(".rd-marker")).to_have_count(0)
        self.expect(page).to_have_value("2")
        self.assertTrue(instance.evaluate("el => el.isConnected"))
        self.click("Fig. 2")
        self.expect(page).to_have_value("6")
        self.click("返回")
        self.expect(p.locator(".rd-imagebar strong")).to_have_text("Fig. 2")
        self.expect(p.locator(".rd-caption")).to_contain_text("Spectrum")
        self.expect(p.locator(".rd-canvas")).to_contain_text("在 PDF 中查看")
        self.expect(p.locator(".rd-zoom")).to_have_count(0)
        p.keyboard.press("ArrowLeft")
        self.expect(selected).to_contain_text("Fig. 1")

    def test_figure_selection_while_translation_is_loading(self):
        p = self.p
        self.install_translation()
        self.fx.store.repo.insert_figures("alpha", [
            {"figIndex": n, "caption": f"Fig. {n}. Signal", "imagePath": "images/alpha.png",
             "pdfLocation": {"page": n * 2, "rect": [.1, .3, .7, .5], "image": True}}
            for n in (1, 2, 3)])
        p.reload()
        self.click("查看原文")
        page = p.get_by_role("textbox", name="当前页码")
        self.expect(page).to_have_value("2")
        pending = []
        url = "**/api/papers/alpha/translation.pdf*"
        self.expect(p.locator(".rd-pdf .pdf-lang-btn").last).to_have_attribute("aria-disabled", "false")
        p.route(url, lambda route: pending.append(route), times=1)
        with p.expect_request(url):
            self.click("翻译")
        self.click("Fig. 3")
        self.click("Fig. 2")
        pending.pop().continue_()
        self.expect(page).to_have_value("4")
        self.expect(p.locator(".page[data-page-number='4'] .rd-marker")).to_be_in_viewport()
        self.expect(p.locator(".rd-pdf .textLayer").filter(has_text="Translation page 4")).to_be_visible()

    def test_translation_switch_detail_and_return(self):
        p = self.p
        requests = []
        def track(req):
            if req.url.endswith("/translation/region") and req.post_data_json == {"action": "status"}:
                return  # Detail page loads an existing region draft.
            requests.append((req.method, req.url))
        p.on("request", track)
        self.click("查看原文")
        trans = p.locator(".rd-pdf .pdf-lang-btn").last
        self.expect(trans).to_have_attribute("aria-disabled", "true")
        trans.press("Enter")
        self.expect(p.get_by_text("暂无可用译文", exact=False)).to_be_visible()
        self.click("前往详情")
        self.expect(p.locator(".detail-title")).to_have_text("Sensor alpha")
        # Install an identified, current PDF as if translation had finished in detail.
        self.install_translation()
        self.click("← 返回工作站")
        self.expect(p.locator(".rd-pick")).to_have_count(3)
        self.expect(trans).to_have_attribute("aria-disabled", "false")
        self.expect(p.locator(".rd-pdf-host canvas").first).to_be_visible()
        page = p.get_by_role("textbox", name="当前页码")
        page.fill("3")
        page.press("Enter")
        self.expect(p.locator(".page[data-page-number='3'] canvas").first).to_be_visible()
        trans.click()
        self.expect(p.locator(".rd-pdf-host .textLayer").filter(has_text="Translation page 3")).to_be_visible()
        self.expect(page).to_have_value("3")
        self.expect(p.get_by_role("button", name="框选存图")).to_be_hidden()
        self.click("前往详情")
        self.click("← 返回工作站")
        self.expect(trans).to_have_attribute("aria-pressed", "true")
        self.expect(page).to_have_value("3")
        self.click("原文")
        self.expect(p.locator(".page[data-page-number='3'] canvas").first).to_be_visible()
        self.expect(p.get_by_role("button", name="框选存图")).to_be_enabled()
        self.click("返回")
        self.click("深度分析")
        self.click("查看原文")
        self.expect(trans).to_have_attribute("aria-disabled", "false")
        trans.click()
        self.expect(trans).to_have_attribute("aria-pressed", "true")
        self.click("横向对比")
        p.locator(".rd-table td .rd-link").filter(has_text="相关原文").nth(1).click()
        self.expect(trans).to_have_attribute("aria-disabled", "true")
        self.click("前往详情")
        self.expect(p.locator(".detail-title")).to_have_text("Sensor beta")
        self.click("← 返回工作站")
        self.expect(p.locator(".rd-table")).to_be_visible()
        writes = [(method, url) for method, url in requests if method not in ("GET", "HEAD") and "/translation" in url]
        self.assertEqual(writes, [])
        self.assertTrue(any("annotations" in url and "lang=trans" in url for _, url in requests))

    def test_title_correction_keeps_reading_and_marks_original_title(self):
        llm = self.fx.services.llm
        with patch.object(llm, "readiness", return_value={"ready": True}), patch.object(
                llm, "chat", return_value={"text": "Already paid"}) as chat:
            self.p.reload()
            self.click("解读这张图")
            self.expect(self.p.locator(".rd-answer")).to_have_text("Already paid")
            self.fx.store.patch_paper("alpha", {"title": "Corrected title"})
            self.p.reload()
            self.expect(self.p.locator(".rd-answer")).to_have_text("Already paid")
            self.expect(self.p.locator(".rd-reading")).to_contain_text("「Sensor alpha」")
            self.assertEqual(chat.call_count, 1)

    def test_inflight_reading_survives_detail_and_paper_switch(self):
        p = self.p
        llm = self.fx.services.llm
        entered, release = threading.Event(), threading.Event()
        def delayed(*args, **kwargs):
            entered.set()
            release.wait(18)
            return {"text": "complete after navigating", "finish_reason": "stop"}
        with patch.object(llm, "readiness", return_value={"ready": True}), patch.object(
                llm, "chat", side_effect=delayed) as chat:
            p.reload()
            self.click("解读这张图")
            try:
                self.assertTrue(entered.wait(5))
                self.click("文献详情")
                self.click("← 返回工作站")
                self.expect(p.locator(".rd-reading")).to_contain_text("正在解读")
                p.locator(".rd-pick").nth(1).click()
                p.locator(".rd-pick").first.click()
                self.expect(p.locator(".rd-reading")).to_contain_text("正在解读")
            finally:
                release.set()
            self.expect(p.locator(".rd-answer")).to_have_text("complete after navigating")
            self.assertEqual(chat.call_count, 1)
            entered.clear()
            release.clear()
            p.get_by_label("追问这张图").fill("Which panel?")
            self.click("发送追问")
            try:
                self.assertTrue(entered.wait(5))
                self.click("文献详情")
                self.click("← 返回工作站")
                self.expect(p.locator(".rd-inspect")).to_contain_text("正在生成")
            finally:
                release.set()
            self.expect(p.locator(".rd-chat .rd-answer")).to_be_visible()
            self.assertEqual(chat.call_count, 2)

    def test_background_batch_survives_navigation(self):
        p = self.p
        llm = self.fx.services.llm
        entered, release = threading.Event(), threading.Event()
        def delayed(*args, **kwargs):
            entered.set()
            release.wait(18)
            return {"text": "saved in background", "finish_reason": "stop"}
        with patch.object(llm, "readiness", return_value={"ready": True}), patch.object(
                llm, "chat", side_effect=delayed) as chat:
            self.click("批量解读")
            self.click("全选")
            self.click("核对用量")
            self.click("开始解读 2 张")
            try:
                self.assertTrue(entered.wait(5))
                self.click("后台继续")
                self.click("文献详情")
                self.click("← 返回工作站")
                self.expect(p.locator(".rd-foot")).to_contain_text("停止批量")
            finally:
                release.set()
            self.expect(p.locator(".rd-foot")).to_contain_text("批量解读")
            self.expect(p.locator(".rd-state")).to_have_text(["已解读", "已解读"])
            self.assertEqual(chat.call_count, 2)

    def test_region_stream_rejoins_after_return(self):
        p = self.p
        llm = self.fx.services.llm
        entered, release = threading.Event(), threading.Event()
        def delayed(delta, options):
            delta("first part")
            entered.set()
            release.wait(18)
            delta(" and last part")
            return {"text": "first part and last part"}
        with patch.object(llm, "readiness", return_value={"ready": True}), patch.object(
                llm, "stream", side_effect=delayed) as stream:
            self.click("查看原文")
            page = p.locator(".rd-pdf-host .page canvas").first
            page.wait_for()
            self.click("框选提问")
            rect = page.bounding_box()
            p.mouse.move(rect["x"] + 30, rect["y"] + 38)
            p.mouse.down()
            p.mouse.move(rect["x"] + 250, rect["y"] + 125, steps=5)
            p.mouse.up()
            self.click("发送选区")
            try:
                self.assertTrue(entered.wait(5))
                self.expect(p.locator(".rd-dialog")).to_contain_text("first part")
                self.click("关闭")
                self.click("前往详情")
                self.click("← 返回工作站")
                self.click("选区回答")
                self.expect(p.locator(".rd-dialog")).to_contain_text("first part")
            finally:
                release.set()
            self.expect(p.locator(".rd-dialog")).to_contain_text("first part and last part")
            self.assertEqual(stream.call_count, 1)
