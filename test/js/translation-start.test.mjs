import assert from 'node:assert/strict'
import test from 'node:test'
import { api } from '../../public/js/api.mjs'

test('normal translation, full retranslation, and explicit reparse send distinct POST bodies', async t => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push([url, init.method, JSON.parse(init.body)])
    return { ok: true, text: async () => '{"started":true}' }
  })

  await api.startTranslation('paper id', false)
  await api.startTranslation('paper id', true)
  await api.startTranslation('paper id', true, true)

  const route = '/api/papers/paper%20id/translation'
  assert.deepEqual(calls, [
    [route, 'POST', {}],
    [route, 'POST', { force: true }],
    [route, 'POST', { reparse: true }]
  ])
})
