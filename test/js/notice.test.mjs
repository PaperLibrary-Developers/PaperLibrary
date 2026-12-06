/**
 * 开屏公告小弹窗逻辑测试（Node，无需浏览器）。
 * 运行：node --test test/js/notice.test.mjs（也由 test/test_notice.py 调起）
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import {
  safeExternalUrl,
  safeImageSrc,
  isNoticeExpired,
  normalizeNotice,
  shouldShowNotice,
  fetchLocalNotice,
  fetchReleaseNotes,
  fetchNotice,
  noticeFromRelease,
  maybeShowStartupNotice
} from '../../public/js/notice.mjs'

test('safeExternalUrl 只允许 https 与 mailto', () => {
  assert.equal(safeExternalUrl('https://github.com/PaperLibrary-Developers/PaperLibrary'),
    'https://github.com/PaperLibrary-Developers/PaperLibrary')
  assert.equal(safeExternalUrl('mailto:hi@example.com'), 'mailto:hi@example.com')
  assert.equal(safeExternalUrl('http://example.com'), '')
  assert.equal(safeExternalUrl('javascript:alert(1)'), '')
  assert.equal(safeExternalUrl('data:text/html,hi'), '')
  assert.equal(safeExternalUrl(''), '')
})

test('safeImageSrc 只允许 https 或安全站内相对路径', () => {
  assert.equal(safeImageSrc('notice-banner.png'), '/notice-banner.png')
  assert.equal(safeImageSrc('/assets/banner.png'), '/assets/banner.png')
  assert.equal(safeImageSrc('https://cdn.example.com/a.png'), 'https://cdn.example.com/a.png')
  assert.equal(safeImageSrc('../secret.png'), '')
  assert.equal(safeImageSrc('javascript:alert(1)'), '')
  assert.equal(safeImageSrc('data:image/png;base64,abc'), '')
  assert.equal(safeImageSrc('//evil.example/a.png'), '')
})

test('isNoticeExpired 正确判断过期与非法日期兜底', () => {
  const now = Date.parse('2026-11-23T12:00:00Z')
  assert.equal(isNoticeExpired({ expiresAt: '' }, now), false)
  assert.equal(isNoticeExpired({ expiresAt: 'not-a-date' }, now), false)
  assert.equal(isNoticeExpired({ expiresAt: '2026-12-01T00:00:00Z' }, now), false)
  assert.equal(isNoticeExpired({ expiresAt: '2026-11-01T00:00:00Z' }, now), true)
})

test('normalizeNotice 清洗结构并忽略不安全链接与空项', () => {
  assert.equal(normalizeNotice(null), null)
  assert.equal(normalizeNotice({ id: '', title: 'x' }), null)
  assert.equal(normalizeNotice({ id: 'n1' }), null)

  const n = normalizeNotice({
    id: '2026-11-v1.9.1',
    badge: ' 版本更新 ',
    title: ' 标题 ',
    body: ' 正文 ',
    bullets: [' 第一条 ', '', '  ', '第二条'],
    image: '../bad.png',
    action: { label: '点我', url: 'javascript:alert(1)' },
    promo: { tag: '招租', title: '广告位', desc: '说明', url: 'https://example.com/ad' }
  })
  assert.equal(n.id, '2026-11-v1.9.1')
  assert.equal(n.enabled, true)
  assert.equal(n.badge, '版本更新')
  assert.deepEqual(n.bullets, ['第一条', '第二条'])
  assert.equal(n.image, '')
  assert.equal(n.action, null)
  assert.equal(n.promo.tag, '招租')
  assert.equal(n.promo.url, 'https://example.com/ad')
})

test('shouldShowNotice 按 enabled / expiresAt / dismissedId / force 判定', () => {
  const now = Date.parse('2026-11-23T12:00:00Z')
  const item = normalizeNotice({
    id: 'n-1',
    enabled: true,
    title: '公告',
    expiresAt: '2026-12-31T00:00:00Z'
  })
  assert.equal(shouldShowNotice(item, {}, { now }), true)
  assert.equal(shouldShowNotice(item, { noticeDismissedId: 'n-0' }, { now }), true)
  assert.equal(shouldShowNotice(item, { noticeDismissedId: 'n-1' }, { now }), false)
  assert.equal(shouldShowNotice(item, { noticeDismissedId: 'n-1' }, { now, force: true }), true)

  const disabled = normalizeNotice({ id: 'n-2', enabled: false, title: '关闭' })
  assert.equal(shouldShowNotice(disabled, {}, { now }), false)
  assert.equal(shouldShowNotice(disabled, {}, { now, force: true }), true)

  const expired = normalizeNotice({ id: 'n-3', enabled: true, title: '过期', expiresAt: '2026-01-01T00:00:00Z' })
  assert.equal(shouldShowNotice(expired, {}, { now }), false)
  assert.equal(shouldShowNotice(expired, {}, { now, force: true }), true)
})

test('fetchLocalNotice 成功解析并静默处理异常响应', async () => {
  const ok = await fetchLocalNotice({
    fetchImpl: async () => ({
      ok: true,
      json: async () => ({ id: 'ok-1', title: '测试公告' })
    })
  })
  assert.equal(ok.id, 'ok-1')

  const notFound = await fetchLocalNotice({
    fetchImpl: async () => ({ ok: false, status: 404 })
  })
  assert.equal(notFound, null)

  const netErr = await fetchLocalNotice({
    fetchImpl: async () => { throw new Error('offline') }
  })
  assert.equal(netErr, null)
})

test('maybeShowStartupNotice 非首页或已读时跳过且不拉取/不弹窗', async () => {
  let fetched = 0
  const skippedRoute = await maybeShowStartupNotice({
    isHomeRoute: () => false,
    fetchNotice: async () => { fetched += 1; return normalizeNotice({ id: 'x', title: 't' }) }
  })
  assert.equal(skippedRoute, null)
  assert.equal(fetched, 0)

  const skippedDismissed = await maybeShowStartupNotice({
    isHomeRoute: () => true,
    getPrefs: () => ({ noticeDismissedId: 'seen-1' }),
    fetchNotice: async () => normalizeNotice({ id: 'seen-1', title: 't' })
  })
  assert.equal(skippedDismissed, null)
})

/* ---------------- GitHub Release 正文（/api/update/notes） ---------------- */

const RELEASE_NEW = {
  id: 'v2.0.1',
  tag: 'v2.0.1',
  version: '2.0.1',
  title: 'PaperLibrary v2.0.1 HELIX',
  badge: '版本更新 · v2.0.1',
  date: '2026-11-24',
  publishedAt: '2026-11-24T06:14:45Z',
  url: 'https://github.com/PaperLibrary-Developers/PaperLibrary/releases/tag/v2.0.1',
  body: '从 v2.0（2.0.0）升级到 v2.0.1，本版共 4 项更新。',
  bullets: ['主页卡片更紧凑', '打开原文目录不再躲在后台']
}
const RELEASE_OLD = {
  id: 'v2.0',
  tag: 'v2.0',
  title: 'PaperLibrary v2.0 HELIX',
  badge: '重大更新 · v2.0',
  date: '2026-11-23',
  url: 'https://github.com/PaperLibrary-Developers/PaperLibrary/releases/tag/v2.0',
  body: '从 v1.9.1升级到 v2.0，本版共 6 项更新。',
  bullets: ['代号改为 HELIX']
}
const LOCAL_NOTICE = {
  id: '2026-11-v2.0.0',
  enabled: true,
  badge: '重大更新 · v2.0',
  date: '2026-11-24',
  title: 'PaperLibrary HELIX v2.0 已就绪',
  body: '本地兜底公告',
  bullets: ['本地兜底条目'],
  image: '',
  action: { label: '更新说明', url: 'https://github.com/PaperLibrary-Developers/PaperLibrary/releases' },
  promo: { tag: '招租', title: '广告位', desc: '说明', url: 'https://example.com/ad' },
  expiresAt: ''
}

function fakeJson (data, ok = true) {
  return { ok, status: ok ? 200 : 500, json: async () => data }
}

test('noticeFromRelease 用 Release 正文并保留本地运营位', () => {
  const n = noticeFromRelease(RELEASE_NEW, LOCAL_NOTICE)
  assert.equal(n.id, 'v2.0.1')
  assert.equal(n.title, 'PaperLibrary v2.0.1 HELIX')
  assert.deepEqual(n.bullets, RELEASE_NEW.bullets)
  assert.equal(n.body, RELEASE_NEW.body)
  assert.equal(n.date, '2026-11-24')
  assert.ok(n.promo && n.promo.title === '广告位', '推广位仍来自本地 notice.json')
  assert.equal(n.action.url, RELEASE_NEW.url, '每条 Release 自己的说明页优先（翻历史版本时跳到那一版）')

  // Release 没给 url 时才用本地 notice.json 的 action 兑底
  const noEntryUrl = noticeFromRelease({ ...RELEASE_NEW, url: '' }, LOCAL_NOTICE)
  assert.equal(noEntryUrl.action.url, LOCAL_NOTICE.action.url)

  const noPromo = noticeFromRelease(RELEASE_NEW, LOCAL_NOTICE, { promo: false })
  assert.equal(noPromo.promo, null)

  // 没有本地运营位时 action 指向该版本 Release 页
  const bare = noticeFromRelease(RELEASE_NEW, null)
  assert.equal(bare.action.url, RELEASE_NEW.url)
  assert.equal(bare.promo, null)

  assert.equal(noticeFromRelease(null, LOCAL_NOTICE), null)
  assert.equal(noticeFromRelease({}, LOCAL_NOTICE), null)
})

test('fetchReleaseNotes 解析 current/history，异常与非 2xx 返回 null', async () => {
  const urls = []
  const notes = await fetchReleaseNotes({
    fetchImpl: async url => {
      urls.push(url)
      return fakeJson({ ok: true, source: 'github', fetchedAt: '2026-11-29T00:00:00Z', current: RELEASE_NEW, history: [RELEASE_NEW, RELEASE_OLD] })
    }
  })
  assert.deepEqual(urls, ['/api/update/notes'])
  assert.equal(notes.current.id, 'v2.0.1')
  assert.equal(notes.history.length, 2)
  assert.equal(notes.source, 'github')

  const empty = await fetchReleaseNotes({ fetchImpl: async () => fakeJson({ ok: false, current: null, history: [] }) })
  assert.equal(empty, null)

  const httpErr = await fetchReleaseNotes({ fetchImpl: async () => fakeJson({}, false) })
  assert.equal(httpErr, null)

  const offline = await fetchReleaseNotes({ fetchImpl: async () => { throw new Error('offline') } })
  assert.equal(offline, null)
})

test('fetchNotice 远端成功时合并运营位，远端失败回退内置公告', async () => {
  const ok = await fetchNotice({
    fetchImpl: async url => url === '/api/update/notes'
      ? fakeJson({ ok: true, source: 'github', current: RELEASE_NEW, history: [RELEASE_NEW, RELEASE_OLD] })
      : fakeJson(LOCAL_NOTICE)
  })
  assert.equal(ok.notice.id, 'v2.0.1')
  assert.equal(ok.history.length, 2)
  assert.equal(ok.source, 'github')
  assert.equal(ok.base.id, '2026-11-v2.0.0')
  assert.ok(ok.notice.promo)

  const fallback = await fetchNotice({
    fetchImpl: async url => url === '/api/update/notes'
      ? fakeJson({ ok: false, current: null, history: [] })
      : fakeJson(LOCAL_NOTICE)
  })
  assert.equal(fallback.notice.id, '2026-11-v2.0.0')
  assert.deepEqual(fallback.history, [])
  assert.equal(fallback.source, 'builtin')

  const none = await fetchNotice({
    fetchImpl: async () => { throw new Error('offline') }
  })
  assert.equal(none.notice, null)
  assert.equal(none.source, 'none')
})

test('maybeShowStartupNotice 接受 {notice, history} 并在已读时跳过', async () => {
  let calls = 0
  const skipped = await maybeShowStartupNotice({
    isHomeRoute: () => true,
    getPrefs: () => ({ noticeDismissedId: 'v2.0.1' }),
    fetchNotice: async () => {
      calls += 1
      return { notice: noticeFromRelease(RELEASE_NEW, LOCAL_NOTICE), history: [RELEASE_NEW, RELEASE_OLD], base: LOCAL_NOTICE }
    }
  })
  assert.equal(skipped, null)
  assert.equal(calls, 1)
})

test('内置 public/notice.json 合法且满足自动弹出条件', () => {
  const file = path.resolve(process.cwd(), 'public', 'notice.json')
  const raw = JSON.parse(fs.readFileSync(file, 'utf8'))
  const item = normalizeNotice(raw)
  assert.ok(item, 'public/notice.json 解析后不能为空')
  assert.equal(item.enabled, true)
  assert.ok(item.title.length > 0)
  assert.ok(item.bullets.length >= 1)
  assert.ok(item.promo && item.promo.title && item.promo.url)
  assert.equal(shouldShowNotice(item, {}), true)
})
