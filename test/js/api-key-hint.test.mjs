/**
 * 「未配置大模型 API Key」提示的纯函数测试（Node，无需浏览器）。
 * 运行：node --test test/js/api-key-hint.test.mjs
 */
import assert from 'node:assert/strict'
import test from 'node:test'
import { apiKeyMissing, maybePromptApiKey } from '../../public/js/api-key-hint.mjs'

function payload (settings) {
  return { ok: true, settings, ready: { ready: false, reason: '' } }
}

test('apiKeyMissing 按当前激活服务商判断，读不到目录时退回扁平字段', () => {
  // 空配置：需要密钥且没配
  assert.equal(apiKeyMissing(payload({ apiKey: '', hasKey: false, providers: [], activeModel: {} })), true)
  // 扁平字段已配
  assert.equal(apiKeyMissing(payload({ hasKey: true, providers: [] })), false)
  // 本地模型不需要密钥
  assert.equal(apiKeyMissing(payload({ hasKey: false, isLocal: true, providers: [] })), false)

  const providers = [
    { id: 'deepseek', hasKey: false, isLocal: false },
    { id: 'ollama', hasKey: false, isLocal: true }
  ]
  // 当前是 deepseek 且没填密钥 → 提示
  assert.equal(apiKeyMissing(payload({
    hasKey: false, providers, activeModel: { provider: 'deepseek', model: 'deepseek-flash' }
  })), true)
  // 当前是 ollama（本地）→ 不提示，即使扁平 hasKey 为 false
  assert.equal(apiKeyMissing(payload({
    hasKey: false, providers, activeModel: { provider: 'ollama', model: 'qwen' }
  })), false)
  // 当前服务商已配密钥 → 不提示
  assert.equal(apiKeyMissing(payload({
    hasKey: false, providers: [{ id: 'deepseek', hasKey: true }], activeModel: { provider: 'deepseek' }
  })), false)
  // activeModel 指向不存在的服务商：退回扁平字段
  assert.equal(apiKeyMissing(payload({
    hasKey: true, providers, activeModel: { provider: 'gone' }
  })), false)
})

test('apiKeyMissing 对异常输入返回 false（不打扰用户）', () => {
  assert.equal(apiKeyMissing(null), false)
  assert.equal(apiKeyMissing({}), false)
  assert.equal(apiKeyMissing({ settings: null }), false)
  assert.equal(apiKeyMissing({ settings: [], providers: 'x' }), false)
  assert.equal(apiKeyMissing(payload({ providers: 'not-an-array', apiKey: '' })), true)
})

test('maybePromptApiKey 在非首页 / 已提示 / 无 DOM 时短路且不读设置', async () => {
  let loads = 0
  const loadSettings = async () => { loads += 1; return payload({ hasKey: false }) }

  assert.equal(await maybePromptApiKey({ isHomeRoute: () => false, loadSettings }), null)
  assert.equal(loads, 0)

  assert.equal(await maybePromptApiKey({ isHomeRoute: () => true, shown: () => true, loadSettings }), null)
  assert.equal(loads, 0)

  // Node 里没有 document：即使配置缺失也不渲染、不抛错
  assert.equal(await maybePromptApiKey({ isHomeRoute: () => true, loadSettings }), null)
})

test('maybePromptApiKey 读设置失败时静默返回 null', async () => {
  const res = await maybePromptApiKey({
    isHomeRoute: () => true,
    loadSettings: async () => { throw new Error('offline') }
  })
  assert.equal(res, null)
  // 已配置密钥时同样不弹
  const configured = await maybePromptApiKey({
    isHomeRoute: () => true,
    loadSettings: async () => payload({ hasKey: true })
  })
  assert.equal(configured, null)
})
