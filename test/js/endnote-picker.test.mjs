import assert from 'node:assert/strict'
import test from 'node:test'
import { api } from '../../public/js/api.mjs'

test('EndNote browse sends a path-free desktop request and returns the chosen path or cancellation', async t => {
  const host = new EventTarget()
  const requests = []
  host.postMessage = request => { requests.push(request) }
  globalThis.chrome = { webview: host }
  globalThis.paperlibraryNativeEndNotePicker = true
  t.after(() => {
    delete globalThis.chrome
    delete globalThis.paperlibraryNativeEndNotePicker
  })
  const fetch = t.mock.method(globalThis, 'fetch')
  const respond = (requestId, result) => host.dispatchEvent(new MessageEvent('message', { data: {
    type: 'paperlibrary:endnote-picker.result', requestId, ...result
  } }))

  const chosen = api.pickEndNote()
  assert.deepEqual(Object.keys(requests[0]).sort(), ['requestId', 'type'])
  assert.equal(requests[0].type, 'paperlibrary:endnote-picker.request')
  respond('unrelated-request', { ok: true, path: 'wrong.enl' })
  const path = 'D:\\文献\\预印本.enl'
  respond(requests[0].requestId, { ok: true, path })
  assert.equal((await chosen).path, path)

  const cancelled = api.pickEndNote()
  respond(requests[1].requestId, { ok: true, path: '' })
  assert.equal((await cancelled).path, '')

  const failed = api.pickEndNote()
  respond(requests[2].requestId, { ok: false, code: 'picker-failed', message: '选择文件失败' })
  await assert.rejects(failed, { code: 'picker-failed', message: '选择文件失败' })
  assert.equal(fetch.mock.callCount(), 0)
})

test('a regular browser or older launcher can still browse using the local service', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, path: '' }))
  assert.deepEqual(await api.pickEndNote(), { ok: true, path: '' })
  const host = new EventTarget()
  host.postMessage = t.mock.fn()
  globalThis.chrome = { webview: host }
  t.after(() => { delete globalThis.chrome })
  assert.deepEqual(await api.pickEndNote(), { ok: true, path: '' })

  assert.equal(host.postMessage.mock.callCount(), 0)
  assert.equal(fetch.mock.callCount(), 2)
  for (const { arguments: [url, init] } of fetch.mock.calls) {
    assert.equal(url, '/api/endnote/pick')
    assert.equal(init.method, 'POST')
    assert.equal(init.body, '{}')
  }
})
