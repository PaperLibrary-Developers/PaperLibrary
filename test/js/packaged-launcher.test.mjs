import assert from 'node:assert/strict'
import { createServer } from 'node:net'
import test from 'node:test'
import vm from 'node:vm'
import { debuggerForHome, evaluateHome, homeReady, homeState } from '../ui-smoke/packaged-launcher.mjs'

const port = 41022
const home = 'http://127.0.0.1:4321/#/'
const localWs = 'ws://127.0.0.1:' + port + '/devtools/page/abc'

test('only the packaged homepage target on our own debugger is eligible', () => {
  const target = { type: 'page', url: home, webSocketDebuggerUrl: localWs }
  for (const change of [{ type: 'webworker' }, { url: 'about:blank' }, { url: home + 'settings' },
    { webSocketDebuggerUrl: localWs.replace('127.0.0.1', 'other.invalid') },
    { webSocketDebuggerUrl: localWs.replace(String(port), '5000') },
    { webSocketDebuggerUrl: 'not a URL' }]) {
    assert.equal(debuggerForHome([{ ...target, ...change }], port), null)
  }
  assert.equal(debuggerForHome([target], port), localWs)
})

test('ordinary browser, splash, empty outlet, wrong UI version and off-home route never pass', () => {
  const probe = ({ bridge = true, webview = true, splash = false, shell = true, view = true,
    url = home, version = 'v2.2' } = {}) => vm.runInNewContext('(' + homeState.toString() + ')()', {
    location: { href: url }, paperlibraryNativeEndNotePicker: bridge, chrome: webview ? { webview: {} } : {},
    document: { documentElement: { dataset: { uiVersion: version } },
      getElementById: id => id === 'boot' && splash,
      querySelector: s => ({ '#app:not([hidden]) #outlet': shell, '#outlet .start-title, #outlet .fld-home-title': view })[s] }
  })
  assert.equal(homeReady(probe(), 'v2.2'), true)
  for (const opts of [{ bridge: false }, { webview: false }, { splash: true }, { shell: false },
    { view: false }, { version: '' }, { version: 'v2.1' }, { url: home + 'all' }]) {
    assert.equal(homeReady(probe(opts), 'v2.2'), false)
  }
  assert.equal(homeReady({ ok: true, app: 'literature-vault' }, 'v2.2'), false)
})

test('a debugger which accepts a socket but never answers cannot hang verification', async () => {
  const sockets = []
  const server = createServer(s => sockets.push(s))
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  try {
    await assert.rejects(evaluateHome('ws://127.0.0.1:' + server.address().port + '/devtools/page/test'),
      /timed out/i)
  } finally {
    for (const s of sockets) s.destroy()
    await new Promise(resolve => server.close(resolve))
  }
})
