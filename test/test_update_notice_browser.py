"""Exercise the actual update notice DOM with a simulated WebView2 handshake."""
import importlib.util
import os
import unittest

from test.test_api_smoke import ServerFixture


@unittest.skipUnless(os.environ.get("CHROMIUM_PATH") and importlib.util.find_spec("playwright"),
                     "set CHROMIUM_PATH to run browser acceptance")
class UpdateNoticeBrowser(unittest.TestCase):
    def test_later_and_one_click_restart(self):
        from playwright.sync_api import sync_playwright
        fx = ServerFixture()
        self.addCleanup(fx.stop)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["CHROMIUM_PATH"])
            try:
                page = browser.new_page()
                page.goto(fx.base + "/js/update-notice.mjs")
                page.evaluate("""async () => {
                    document.body.replaceChildren()
                    window.calls = []
                    const bridge = new EventTarget()
                    bridge.postMessage = msg => {
                      calls.push(msg.type)
                      bridge.dispatchEvent(new MessageEvent('message', {data: {
                        ok: true, type: 'paperlibrary:install.result', requestId: msg.requestId
                      }}))
                    }
                    window.chrome ??= {}
                    window.chrome.webview = bridge
                    const { api } = await import('/js/api.mjs')
                    api.updateStatus = async () => ({ phase: 'idle' })
                    api.startUpdateDownload = async () => {
                      calls.push('download')
                      return { phase: 'ready', stagingVersion: '3.0.0' }
                    }
                    api.applyUpdate = async () => { calls.push('apply'); return {apply:{version:'3.0.0'}} }
                    const { mountUpdateNotice } = await import('/js/update-notice.mjs')
                    window.notice = mountUpdateNotice()
                    notice.available({tag:'v3.0', version:'3.0.0'})
                }""")
                notice = page.locator("aside.update-notice")
                notice.get_by_text("下载更新", exact=True).click()
                notice.get_by_text("稍后", exact=True).click()
                self.assertEqual(page.evaluate("calls"), ["download"])
                self.assertEqual(notice.count(), 0)
                page.evaluate("""document.dispatchEvent(new CustomEvent('update:download-started',
                    {detail:{phase:'ready', stagingVersion:'3.1.0'}}))""")
                notice.get_by_text("重启并更新", exact=True).click()
                notice.wait_for(state="detached")
                self.assertEqual(page.evaluate("calls"), ["download", "apply", "paperlibrary:install.request"])
            finally:
                browser.close()
