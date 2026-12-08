"""Real-browser regression for #/all. Uses only temporary libraries and browser profiles.

Run from the checkout with app requirements + playwright installed:
    python -m playwright install chromium
    python test/ui-smoke/list-batch.py
Set PAPERLIB_TEST_BROWSER to a local Chromium/Edge executable to use it instead.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
CHECK = 'input[data-paper-check]'


@contextmanager
def sandbox():
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp, 'data')
        data.mkdir()
        (data / '.seeded').write_text('{}')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        base = f'http://127.0.0.1:{port}'

        def api(path, body=None, method=None):
            request = Request(base + '/api/' + path, method=method,
                              data=json.dumps(body).encode() if body is not None else None,
                              headers={'Origin': base, 'Content-Type': 'application/json'})
            with urlopen(request, timeout=5) as response:
                return json.load(response)

        env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, QUIET='1', PAPERLIB_SKIP_MIGRATE='1', PYTHONDONTWRITEBYTECODE='1')
        server = subprocess.Popen([sys.executable, '-m', 'paperlib', '--host', '127.0.0.1',
                                   '--port', str(port), '--no-open', '--idle-exit', '0', '--data-dir', str(data)],
                                  cwd=ROOT, env=env, stdout=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError('Temporary PaperLibrary server exited')
                try:
                    health = api('health')
                    assert Path(health['dataDir']).resolve() == data.resolve()
                    break
                except URLError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Temporary PaperLibrary server not ready')
            assert not api('papers?all=1')['items']
            api('prefs', {'updateAutoCheck': False}, 'PUT')
            titles = {}
            for i in range(10):
                title = f'批量验收 {i:02}'
                paper = api('papers', {'title': title, 'year': 2026, 'type': 'journal',
                                       'authors': ['测试作者'], 'tags': ['原标签']})['paper']
                titles[paper['id']] = title
            yield base, api, titles
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def run(browser, base, api, titles, view, width):
    with browser.new_context(viewport={'width': width, 'height': 850},
                             permissions=['clipboard-read', 'clipboard-write']) as ctx:
        ctx.route('**/*', lambda r: r.continue_() if r.request.url.startswith(base + '/') else r.abort())
        page = ctx.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(base + '/#/all')
        checks = page.locator(CHECK)
        expect(checks).to_have_count(10)
        mode = '.row-item' if view == 'rows' else '.card'
        if not page.locator('#list-results ' + mode).count():
            page.locator(f'button[data-view="{view}"]').click()
        expect(page.locator('#list-results ' + mode)).to_have_count(10)
        ids = checks.evaluate_all('els => els.map(e => e.dataset.paperCheck)')
        assert set(ids) == set(titles)
        toolbar = page.get_by_role('group', name='文献选择')
        btn = lambda name: toolbar.get_by_role('button', name=name, exact=True)
        tags, compare, select_all = btn('加标签'), btn('⇄ 横向对比'), btn('全选')
        dialog = page.get_by_role('dialog', name='批量添加标签')
        input_box = dialog.get_by_role('textbox')
        checked = lambda: page.locator(CHECK + ':checked').evaluate_all('els => els.map(e => e.dataset.paperCheck)')

        order = [3, 0, 9, 6, 2, 8, 1, 7, 4, 5]
        for n, ix in enumerate(order, 1):
            checks.nth(ix).click()
            expect(toolbar).not_to_contain_text('null')
            expect(compare).to_have_count(int(2 <= n <= 8))
        btn('复制引用').click()
        wanted = '\n'.join(api(f'papers/{ids[i]}/cite?format=gb')['text'].strip() for i in order)
        page.wait_for_function('async expected => (await navigator.clipboard.readText()) === expected', arg=wanted)
        btn('全不选').click()

        def shift(i):
            checks.nth(i).click(modifiers=['Shift'])

        shift(2)
        assert checked() == [ids[2]]
        shift(5)
        assert checked() == ids[2:6]
        shift(3)  # Clicking a checked endpoint deselects the inclusive range.
        assert checked() == [ids[2]]
        checks.nth(2).click()
        shift(8)  # An ordinary uncheck also clears the anchor at zero.
        assert checked() == [ids[8]]
        checks.nth(3).click()
        tags.click()
        expect(input_box).to_be_focused()
        assert dialog.evaluate("e => e.matches(':modal')")
        # The document shortcut or programmatic focus must not steal the modal.
        page.locator('#search-input').evaluate('e => e.focus()')
        expect(input_box).to_be_focused()
        page.keyboard.press('Control+k')
        expect(input_box).to_be_focused()
        for key in ('Tab', 'Shift+Tab'):
            for _ in range(8):
                page.keyboard.press(key)
                assert dialog.evaluate('e => e.contains(document.activeElement)')
        dialog.get_by_role('button', name='取消').focus()
        page.keyboard.press('n')
        assert page.url.endswith('#/all')
        page.keyboard.press('Escape')
        expect(dialog).to_have_count(0)
        expect(tags).to_be_focused()
        assert checked() == [ids[3], ids[8]]

        tags.click()
        dialog.get_by_role('button', name='取消').click()
        expect(tags).to_be_focused()
        tags.click()
        page.mouse.click(2, 2)
        expect(dialog).to_have_count(0)
        expect(tags).to_be_focused()
        tags.click()
        submit = dialog.get_by_role('button', name='添加标签', exact=True)
        submit.click()  # Empty input: no write and a message inside the top layer.
        expect(dialog.get_by_role('status')).to_contain_text('请先输入')
        expect(input_box).to_be_focused()
        # A background list refresh may replace the opener even before dismissal.
        old = tags.element_handle()
        page.evaluate("document.dispatchEvent(new CustomEvent('collections:changed', {detail:{papersChanged:true}}))")
        page.wait_for_function('old => !old.isConnected', arg=old)
        page.keyboard.press('Escape')
        expect(tags).to_be_focused()
        tags.click()
        input_box.fill('实验组, 对照组')
        input_box.press('Enter')
        expect(input_box).to_be_focused()
        if width < 400:
            bounds = dialog.bounding_box()
            assert 0 <= bounds['x'] < bounds['x'] + bounds['width'] <= width
            assert dialog.evaluate('e => e.scrollWidth <= e.clientWidth + 1')
        # Inject just one backend failure. The editor must keep the tags and allow a real retry.
        page.route('**/api/papers/bulk', lambda route: route.fulfill(
            status=503, content_type='application/json', body='{"error":"测试：服务暂时不可用"}'), times=1)
        submit.click()
        expect(dialog.get_by_role('status')).to_have_text('测试：服务暂时不可用')
        expect(submit).to_be_enabled()
        assert checked() == [ids[3], ids[8]]
        with page.expect_response(lambda r: '/api/papers/bulk' in r.url and r.request.method == 'POST'):
            submit.click()
        expect(dialog).to_have_count(0)
        expect(select_all).to_be_focused()
        expect(page.locator(CHECK + ':checked')).to_have_count(0)
        for ix, paper_id in enumerate(ids):
            actual = set(api('papers/' + paper_id)['paper']['tags'])
            expected = {'原标签', '实验组', '对照组'} if ix in (3, 8) else {'原标签'}
            assert actual == expected, (ix, actual, expected)

        # Library refresh may reorder rows by modification time. Test the new visual order.
        # Wait for the actual rows/cards to repaint, not just the selection update.
        expect(page.locator('#list-results').get_by_text('实验组', exact=True)).to_have_count(2)
        ordered = checks.evaluate_all('els => els.map(e => e.dataset.paperCheck)')
        shift(0)
        assert checked() == [ordered[0]]
        checks.nth(4).click()
        shift(7)
        shift(5)
        assert checked() == [ordered[0], ordered[4]]
        compare.click()
        expect(page.locator('.cmp-chip-title')).to_have_text([titles[ordered[0]], titles[ordered[4]]])
        assert parse_qs(urlsplit(page.url).fragment.split('?', 1)[1])['ids'][0].split(',') == [ordered[0], ordered[4]]
        assert not errors, errors
        print(f'PASS: {view}, {width}px; 10 ordered citations, 2 exact compare IDs, tags, keyboard and anchor')


if __name__ == '__main__':
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('PAPERLIB_TEST_BROWSER') or None)
        try:
            print('Chromium', browser.version)
            for view, width in [('rows', 1280), ('cards', 390)]:
                with sandbox() as fixture:
                    run(browser, *fixture, view, width)
        finally:
            browser.close()
