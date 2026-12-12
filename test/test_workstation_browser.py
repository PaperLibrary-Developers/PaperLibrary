"""Real browser coverage for the workstation shell and reading tools (no network model)."""
import os
import importlib.util
import unittest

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
