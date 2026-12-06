/**
 * 开屏公告小弹窗（方案 A：本地内置 public/notice.json）。
 *
 * 设计约束：
 *   - 独立于 update-manifest.json（更新清单契约 schema=1 已冻结，不能加未知字段）
 *   - 纯文本 + 结构化字段渲染，绝不插入原始 HTML；链接与图片做协议白名单校验
 *   - 按公告 id 去重（记入 data/prefs.json 与 localStorage），同条公告不重复打扰
 *   - 读取失败或断网静默跳过，不阻塞应用启动
 *   - 零外部模块依赖，便于在 Node 中直接单测（test/js/notice.test.mjs）
 */

export const NOTICE_URL = '/notice.json'
export const NOTES_URL = '/api/update/notes'
const FETCH_TIMEOUT_MS = 3000
// 后端首次拉取 GitHub Releases 需要一次网络往返（失败会立刻降级），给足 12 秒
const NOTES_TIMEOUT_MS = 12000

/** 轻量 DOM 节点构造（只写 textContent，不碰 innerHTML） */
function h (tag, props, ...children) {
  const parts = String(tag || 'div').split(/(?=[.#])/)
  const node = document.createElement(parts[0] || 'div')
  for (let i = 1; i < parts.length; i++) {
    const token = parts[i]
    if (token.startsWith('#')) node.id = token.slice(1)
    else if (token.startsWith('.')) node.classList.add(token.slice(1))
  }
  let attrs = props
  if (children.length && props && (props.nodeType || typeof props === 'string' || Array.isArray(props))) {
    children.unshift(props)
    attrs = null
  }
  if (attrs && typeof attrs === 'object' && !attrs.nodeType && !Array.isArray(attrs)) {
    for (const [key, value] of Object.entries(attrs)) {
      if (value == null || value === false) continue
      if (key.startsWith('on') && typeof value === 'function') {
        node.addEventListener(key.slice(2).toLowerCase(), value)
      } else if (value === true) {
        node.setAttribute(key, '')
      } else {
        node.setAttribute(key, String(value))
      }
    }
  } else if (attrs != null) {
    children.unshift(attrs)
  }
  const appendAll = list => {
    for (const item of list) {
      if (item == null || item === false || item === true) continue
      if (Array.isArray(item)) appendAll(item)
      else if (item.nodeType) node.appendChild(item)
      else node.appendChild(document.createTextNode(String(item)))
    }
  }
  appendAll(children)
  return node
}

/** 只放行安全外链协议（https / mailto），拒绝 javascript:/data:/http: 等 */
export function safeExternalUrl (raw) {
  const s = String(raw == null ? '' : raw).trim()
  if (!s) return ''
  if (/^mailto:[^\s<>"]+$/i.test(s)) return s
  try {
    const u = new URL(s)
    if (u.protocol === 'https:') return u.href
  } catch {}
  return ''
}

/** 只放行 https 图片或安全的站内相对静态路径（不含 .. 与非法协议） */
export function safeImageSrc (raw) {
  const s = String(raw == null ? '' : raw).trim()
  if (!s) return ''
  if (/^https:\/\//i.test(s)) {
    try {
      const u = new URL(s)
      return u.protocol === 'https:' ? u.href : ''
    } catch {
      return ''
    }
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(s) || s.startsWith('//')) return ''
  const cleaned = s.replace(/\\/g, '/')
  if (cleaned.split('/').some(seg => seg === '..')) return ''
  return cleaned.startsWith('/') ? cleaned : '/' + cleaned
}

/** 判断公告是否已过期；未填或格式不可解析时按「不过期」处理 */
export function isNoticeExpired (notice, nowMs) {
  if (!notice || !notice.expiresAt) return false
  const ts = Date.parse(notice.expiresAt)
  if (Number.isNaN(ts)) return false
  const now = typeof nowMs === 'number' ? nowMs : Date.now()
  return now > ts
}

/** 校验并规整公告 JSON；缺少 id 或内容全空返回 null */
export function normalizeNotice (raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const id = String(raw.id == null ? '' : raw.id).trim()
  if (!id) return null

  const title = String(raw.title == null ? '' : raw.title).trim()
  const body = String(raw.body == null ? '' : raw.body).trim()
  const bullets = Array.isArray(raw.bullets)
    ? raw.bullets.map(item => String(item == null ? '' : item).trim()).filter(Boolean)
    : []

  if (!title && !body && !bullets.length) return null

  const badge = String(raw.badge == null ? '' : raw.badge).trim()
  const date = String(raw.date == null ? '' : raw.date).trim()
  const image = safeImageSrc(raw.image)
  const expiresAt = String(raw.expiresAt == null ? '' : raw.expiresAt).trim()

  let action = null
  if (raw.action && typeof raw.action === 'object') {
    const label = String(raw.action.label == null ? '' : raw.action.label).trim()
    const url = safeExternalUrl(raw.action.url)
    if (label && url) action = { label, url }
  }

  let promo = null
  if (raw.promo && typeof raw.promo === 'object') {
    const pTitle = String(raw.promo.title == null ? '' : raw.promo.title).trim()
    const pDesc = String(raw.promo.desc == null ? '' : raw.promo.desc).trim()
    if (pTitle || pDesc) {
      promo = {
        tag: String(raw.promo.tag == null ? '' : raw.promo.tag).trim(),
        title: pTitle,
        desc: pDesc,
        linkLabel: String(raw.promo.linkLabel == null ? '了解详情 ↗' : raw.promo.linkLabel).trim() || '了解详情 ↗',
        url: safeExternalUrl(raw.promo.url)
      }
    }
  }

  return {
    id,
    enabled: raw.enabled !== false,
    badge,
    date,
    title,
    image,
    body,
    bullets,
    action,
    promo,
    expiresAt
  }
}

/** 判断本次启动是否需要自动弹出 */
export function shouldShowNotice (notice, prefs, options) {
  const opts = options || {}
  if (!notice) return false
  if (opts.force) return true
  if (!notice.enabled) return false
  if (isNoticeExpired(notice, opts.now)) return false
  const dismissedId = String((prefs && prefs.noticeDismissedId) || '').trim()
  if (dismissedId && dismissedId === notice.id) return false
  return true
}

/** 从本地静态资源拉取 notice.json（超时或异常静默返回 null） */
export async function fetchLocalNotice (options) {
  const opts = options || {}
  const fetchImpl = opts.fetchImpl || (typeof fetch === 'function' ? fetch : null)
  if (!fetchImpl) return null
  const url = opts.url || NOTICE_URL
  const timeoutMs = Number(opts.timeoutMs) > 0 ? Number(opts.timeoutMs) : FETCH_TIMEOUT_MS

  const controller = typeof AbortController === 'function' ? new AbortController() : null
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null
  try {
    const res = await fetchImpl(url, {
      cache: 'no-cache',
      signal: controller ? controller.signal : undefined
    })
    if (!res || !res.ok) return null
    const data = await res.json()
    return normalizeNotice(data)
  } catch {
    return null
  } finally {
    if (timer) clearTimeout(timer)
  }
}

/**
 * 把后端的一条 Release 说明合成公告对象。
 * 正文（标题/日期/要点）来自 GitHub Release，运营位（推广、配图、过期时间）仍取本地 notice.json；
 * 缺省时 action 指向该版本的 Release 页。opts.promo=false 用于历史版本（不重复展示广告位）。
 */
export function noticeFromRelease (entry, base, options) {
  if (!entry || typeof entry !== 'object') return null
  const opts = options || {}
  const local = base && typeof base === 'object' && !Array.isArray(base) ? base : {}
  const id = String(entry.id || entry.tag || '').trim()
  if (!id) return null
  const entryUrl = safeExternalUrl(entry.url)
  const localAction = local.action && typeof local.action === 'object' ? local.action : null
  const localActionUrl = localAction ? safeExternalUrl(localAction.url) : ''
  // 每条 Release 自己的说明页优先：翻看历史版本时点「更新说明」应当跳到那一版，
  // 而不是永远跳 notice.json 里写死的那个地址；本地 action 只作为缺省兜底。
  const action = entryUrl
    ? { label: (localAction && localAction.label) || '更新说明', url: entryUrl }
    : ((localAction && localAction.label && localActionUrl)
        ? { label: localAction.label, url: localActionUrl }
        : null)
  return normalizeNotice({
    id,
    enabled: local.enabled !== false,
    badge: entry.badge || '',
    date: entry.date || '',
    title: entry.title || '',
    image: local.image || '',
    body: entry.body || '',
    bullets: entry.bullets,
    action,
    promo: opts.promo === false ? null : (local.promo || null),
    expiresAt: local.expiresAt || ''
  })
}

/** 拉取各版更新说明（GET /api/update/notes）；失败或超时返回 null，由调用方降级 */
export async function fetchReleaseNotes (options) {
  const opts = options || {}
  const fetchImpl = opts.fetchImpl || (typeof fetch === 'function' ? fetch : null)
  if (!fetchImpl) return null
  const url = opts.notesUrl || NOTES_URL
  const timeoutMs = Number(opts.notesTimeoutMs) > 0 ? Number(opts.notesTimeoutMs) : NOTES_TIMEOUT_MS

  const controller = typeof AbortController === 'function' ? new AbortController() : null
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null
  try {
    const res = await fetchImpl(url, {
      cache: 'no-cache',
      signal: controller ? controller.signal : undefined
    })
    if (!res || !res.ok) return null
    const data = await res.json()
    if (!data || typeof data !== 'object' || data.ok === false) return null
    const history = Array.isArray(data.history)
      ? data.history.filter(entry => entry && typeof entry === 'object')
      : []
    const current = (data.current && typeof data.current === 'object')
      ? data.current
      : (history[0] || null)
    if (!current) return null
    return {
      current,
      history: history.length ? history : [current],
      source: String(data.source || ''),
      fetchedAt: String(data.fetchedAt || '')
    }
  } catch {
    return null
  } finally {
    if (timer) clearTimeout(timer)
  }
}

/**
 * 统一入口：远端正文 + 本地运营位，任一失败都回退到内置 notice.json。
 * 返回 { notice, history, base, source }；notice 为 null 表示本次没有可展示的公告。
 */
export async function fetchNotice (options) {
  const opts = options || {}
  const [local, notes] = await Promise.all([
    fetchLocalNotice(opts).catch(() => null),
    fetchReleaseNotes(opts).catch(() => null)
  ])
  if (notes) {
    const notice = noticeFromRelease(notes.current, local, { promo: true })
    if (notice) {
      return { notice, history: notes.history, base: local, source: notes.source || 'github' }
    }
  }
  return { notice: local, history: [], base: local, source: local ? 'builtin' : 'none' }
}

/**
 * 渲染并打开开屏公告小弹窗。
 * 返回控制句柄 { close, element }，方便测试或外部主动关闭。
 */
export function openNoticeModal (notice, options) {
  const opts = options || {}
  const item = normalizeNotice(notice)
  if (!item || typeof document === 'undefined') return null

  const existing = document.querySelector('.notice-modal-back')
  if (existing) existing.remove()

  const prevFocus = document.activeElement
  const defaultChecked = opts.defaultDismissChecked !== false

  /* 可浏览的版本列表（后端按版本倒序给出）。当前公告命中列表且不止一条时才显示翻页；
     历史版本的正文同样来自 Release，运营位（推广）只在最新一版展示。 */
  const base = (opts.base && typeof opts.base === 'object' && !Array.isArray(opts.base)) ? opts.base : null
  const rawHistory = Array.isArray(opts.history) ? opts.history : []
  const shownId = item.id
  let index = rawHistory.findIndex(entry => {
    if (!entry || typeof entry !== 'object') return false
    return String(entry.id || entry.tag || '').trim() === shownId
  })
  const browse = index >= 0 && rawHistory.length > 1
  if (!browse) index = -1

  function viewOf (idx) {
    if (idx < 0) return item
    return noticeFromRelease(rawHistory[idx], base, { promo: idx === 0 }) || item
  }

  const dismissInput = h('input', {
    type: 'checkbox',
    id: 'notice-dismiss-checkbox'
  })
  dismissInput.checked = defaultChecked

  let closed = false
  function close () {
    if (closed) return
    closed = true
    window.removeEventListener('keydown', onKeyDown, true)
    back.remove()
    if (typeof opts.onClose === 'function') {
      // 「不再提示」永远记录最初弹出的那一条（最新版），翻看旧版不会改变去重 id
      try { opts.onClose({ id: shownId, dismiss: !!dismissInput.checked }) } catch {}
    }
    if (typeof opts.onClosed === 'function') {
      // 关闭后的后续动作（启动流程用它接「未配置 API Key」提示），与去重写入分开、互不影响
      try { opts.onClosed({ id: shownId }) } catch {}
    }
    if (prevFocus && typeof prevFocus.focus === 'function' && document.contains(prevFocus)) {
      try { prevFocus.focus({ preventScroll: true }) } catch {}
    }
  }

  const versPrev = browse
    ? h('button.notice-vers-btn', {
      type: 'button',
      title: '上一版（更早）',
      'aria-label': '查看上一版',
      onclick: () => paint(index + 1)
    }, '‹')
    : null
  const versNext = browse
    ? h('button.notice-vers-btn', {
      type: 'button',
      title: '下一版（更新）',
      'aria-label': '查看下一版',
      onclick: () => paint(index - 1)
    }, '›')
    : null
  const versText = browse ? h('span.notice-vers-text') : null
  const versEl = browse ? h('div.notice-vers', versPrev, versText, versNext) : null

  function onKeyDown (ev) {
    // 卡片如果被别的代码从 DOM 里摘掉（路由重建、热重载），监听器不能跟着泄漏在 window 上
    if (!document.body.contains(back)) { close(); return }
    if (ev.key === 'Escape') {
      ev.preventDefault()
      ev.stopImmediatePropagation()
      close()
      return
    }
    if (!browse) return
    if (ev.key === 'ArrowLeft' || ev.key === 'ArrowUp') {
      ev.preventDefault()
      ev.stopImmediatePropagation()
      paint(index + 1)
    } else if (ev.key === 'ArrowRight' || ev.key === 'ArrowDown') {
      ev.preventDefault()
      ev.stopImmediatePropagation()
      paint(index - 1)
    }
  }

  const headMeta = h('div.notice-meta')
  const bodyHost = h('div.notice-host')
  const footActions = h('div.notice-actions')
  const primaryBtn = h('button.btn.primary', {
    type: 'button',
    id: 'notice-ok-btn',
    onclick: () => close()
  }, '我知道了')

  const head = h('div.notice-head', headMeta, versEl, h('div.notice-head-right',
    h('button.notice-close', {
      type: 'button',
      title: '关闭（Esc）',
      'aria-label': '关闭公告',
      onclick: () => close()
    }, '✕')))
  const foot = h('div.notice-foot',
    h('label.notice-check', dismissInput, h('span', '不再提示此公告')),
    footActions
  )

  /** 把 view 画到弹窗里；idx 指向 history 下标（-1 = 单条公告） */
  function paint (idx) {
    if (browse) {
      index = Math.max(0, Math.min(rawHistory.length - 1, idx))
      versPrev.disabled = index >= rawHistory.length - 1
      versNext.disabled = index <= 0
    }
    const view = viewOf(browse ? index : -1)

    headMeta.replaceChildren(...[
      view.badge ? h('span.notice-pill', h('span.dot'), view.badge) : null,
      view.date ? h('span.notice-date', view.date) : null
    ].filter(Boolean))
    if (versText) {
      const label = String(view.tag || view.id || '')
      versText.textContent = browse && index === 0 ? (label ? label + ' · 最新' : '最新') : label
    }

    const parts = []
    if (view.image) {
      const banner = h('div.notice-banner', h('img.notice-banner-img', {
        src: view.image,
        alt: view.title || '公告配图',
        onerror: () => banner.remove()
      }))
      parts.push(banner)
    }
    if (view.title || view.body) {
      parts.push(h('div.notice-title-block',
        view.title ? h('h3.notice-title', { id: 'notice-modal-title' }, view.title) : null,
        view.body ? h('p.notice-lead', view.body) : null
      ))
    }
    if (view.bullets.length) {
      parts.push(h('ul.notice-list', view.bullets.map(line => h('li', line))))
    }
    if (view.promo) {
      const p = view.promo
      const left = h('div.notice-promo-left',
        (p.tag || p.title)
          ? h('div.notice-promo-top',
            p.tag ? h('span.notice-promo-tag', p.tag) : null,
            p.title ? h('span.notice-promo-title', p.title) : null
          )
          : null,
        p.desc ? h('div.notice-promo-desc', p.desc) : null
      )
      const link = p.url
        ? h('a.notice-promo-link', {
          href: p.url,
          target: '_blank',
          rel: 'noopener noreferrer'
        }, p.linkLabel)
        : null
      parts.push(h('div.notice-promo', left, link))
    }
    bodyHost.replaceChildren(...parts)

    const actionLink = view.action
      ? h('a.btn', {
        href: view.action.url,
        target: '_blank',
        rel: 'noopener noreferrer'
      }, view.action.label)
      : null
    footActions.replaceChildren(...[actionLink, primaryBtn].filter(Boolean))
  }

  const card = h('div.modal.notice-modal', {
    role: 'dialog',
    'aria-modal': 'true',
    'aria-labelledby': 'notice-modal-title'
  },
    h('div.notice-accent-bar'),
    h('div.notice-inner',
      head,
      bodyHost,
      foot
    )
  )

  const back = h('div.modal-back.notice-modal-back', {
    onclick: ev => { if (ev.target === back) close() }
  }, card)

  paint(browse ? index : -1)
  document.body.appendChild(back)
  window.addEventListener('keydown', onKeyDown, true)
  try { primaryBtn.focus({ preventScroll: true }) } catch {}

  return { close, element: back, notice: item, history: rawHistory }
}

/**
 * 启动时按规则尝试弹出公告（仅首页触发，失败静默）。
 * fetchNotice 可注入：返回 {notice, history, base}（新）或直接返回 notice 对象（旧，兼容测试）。
 */
export async function maybeShowStartupNotice (options) {
  const opts = options || {}
  if (typeof opts.isHomeRoute === 'function' && !opts.isHomeRoute()) return null
  const fetched = typeof opts.fetchNotice === 'function'
    ? await opts.fetchNotice()
    : await fetchNotice()
  const notice = (fetched && typeof fetched === 'object' && 'notice' in fetched)
    ? fetched.notice
    : fetched
  const history = (fetched && Array.isArray(fetched.history)) ? fetched.history : []
  const base = (fetched && fetched.base) || null
  const prefs = typeof opts.getPrefs === 'function' ? opts.getPrefs() : {}
  if (!shouldShowNotice(notice, prefs, { force: !!opts.force, now: opts.now })) return null

  return openNoticeModal(notice, {
    defaultDismissChecked: true,
    history,
    base,
    onClosed: opts.onClosed,
    onClose: ({ id, dismiss }) => {
      if (dismiss && typeof opts.savePrefs === 'function') {
        opts.savePrefs({ noticeDismissedId: id }, { silent: true })
      }
    }
  })
}
