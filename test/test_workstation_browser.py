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
                    page.insert_text((45, 90), f"We measured the signal at {index + n} nm in Fig. {n}.")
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
