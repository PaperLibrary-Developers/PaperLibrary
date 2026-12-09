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

    def test_settings_download_replacement_retry_and_restart(self):
        """Only release transport and the native host are fakes; use the real UI/API/store."""
        from playwright.sync_api import sync_playwright, expect
        from paperlib.update.service import UpdateService
        from test.test_update_service import FakeDownloader, TEST_PUBLIC, make_zip, signed_manifest

        fx = ServerFixture()
        self.addCleanup(fx.stop)
        first, second = '9.1.0', '9.2.0'
        archive = make_zip(first)
        downloader = FakeDownloader(archive)
        latest = signed_manifest(first, archive)
        fx.services.update = UpdateService(fx.config.root, fx.data_dir,
            fetch_manifest=lambda: latest, public_key=TEST_PUBLIC, downloader=downloader)
        fx.json('PUT', '/api/prefs', {'updateAutoCheck': False})
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ['CHROMIUM_PATH'])
            try:
                page = browser.new_page()
                page.set_default_timeout(8000)
                page.add_init_script("""window.installMessages = [];
                  const bridge = new EventTarget();
                  bridge.postMessage = msg => {
                    if (msg.type !== 'paperlibrary:install.request') return;
                    installMessages.push(msg.version);
                    bridge.dispatchEvent(new MessageEvent('message', {data: {
                      type: 'paperlibrary:install.result', requestId: msg.requestId, ok: true
                    }}));
                  };
                  window.chrome ??= {}; window.chrome.webview = bridge;""")
                page.goto(fx.base + '/#/settings?panel=about')
                status = page.locator('#update-check-status')
                notice = page.locator('aside.update-notice')
                page.locator('#update-check-btn').click()
                page.locator('#update-download-btn').click()
                expect(notice).to_contain_text('新版 v' + first + ' 已下载')
                notice.get_by_text('稍后', exact=True).click()
                self.assertFalse(fx.services.update.store.apply_path.exists())

                downloader.zip_bytes = make_zip(second)
                latest = signed_manifest(second, downloader.zip_bytes)
                downloader.fail_times = 2
                page.locator('#update-check-btn').click()
                page.locator('#update-download-btn').click()
                expect(status).to_contain_text('模拟下载失败')
                expect(notice).to_have_count(0)
                self.assertEqual(page.evaluate('installMessages'), [])
                page.locator('#update-retry-btn').click()
                expect(notice).to_contain_text('新版 v' + second + ' 已下载')
                notice.get_by_text('重启并更新', exact=True).click()
                expect(notice).to_have_count(0)
                self.assertEqual(page.evaluate('installMessages'), [second])
                self.assertEqual(fx.services.update.store.read_apply()['version'], second)
            finally:
                browser.close()
