/**
 * 「还没有配置大模型 API Key」的右上角提示。
 *
 * 触发时机：应用启动、开屏公告关闭之后（或本次没有公告）只检查一次。
 *
 * 约束：
 *   - 只读 GET /api/ai/settings，不发任何模型请求，也不接触密钥原文（后端只回 hasKey/keyHint）；
 *   - 本地模型（Ollama 等，isLocal）不需要密钥，不提示；
 *   - 多服务商：看当前激活服务商的 hasKey / isLocal，读不到目录时退回扁平字段；
 *   - 同一会话只弹一次：关闭或点「去配置」后不再出现，不做跨会话/按天的节流；
 *   - 全部节点用 textContent 组装，不插入任何 HTML；
 *   - 零外部模块依赖，纯函数可在 Node 里直接单测（test/js/api-key-hint.test.mjs）。
 */

export const HINT_ID = 'api-key-hint'

/** 判断「需要密钥但没配」；payload 是 GET /api/ai/settings 的响应 */
export function apiKeyMissing (payload) {
  if (!payload || typeof payload !== 'object') return false
  const settings = payload.settings
  if (!settings || typeof settings !== 'object' || Array.isArray(settings)) return false
  const providers = Array.isArray(settings.providers) ? settings.providers : []
  const active = (settings.activeModel && typeof settings.activeModel === 'object')
    ? settings.activeModel
    : {}
  const current = providers.find(item => item && item.id && item.id === active.provider) || null
  const hasKey = current ? !!current.hasKey : !!settings.hasKey
  const isLocal = current ? !!current.isLocal : !!settings.isLocal
  return !hasKey && !isLocal
}

function el (tag, className, text) {
  const node = document.createElement(tag)
  if (className) node.className = className
  if (text != null) node.textContent = String(text)
  return node
}

/**
 * 渲染右上角提示卡片。
 * options: { go(path, params)?, onClose?, onNavigate? }
 * 返回 { element, close }，方便测试或外部主动关闭。
 */
export function mountApiKeyHint (options) {
  const opts = options || {}
  if (typeof document === 'undefined') return null

  const existing = document.getElementById(HINT_ID)
  if (existing) existing.remove()

  let closed = false
  function close () {
    if (closed) return
    closed = true
    const finish = () => {
      card.remove()
      if (typeof opts.onClose === 'function') {
        try { opts.onClose() } catch {}
      }
    }
    // 关闭时向右滑出淡出；系统开了「减少动态效果」或动画不触发时直接移除
    let reduced = false
    try {
      reduced = typeof window.matchMedia === 'function' &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches
    } catch {}
    if (reduced || typeof card.animate !== 'function') {
      finish()
      return
    }
    card.classList.add('is-leaving')
    let done = false
    const once = () => {
      if (done) return
      done = true
      finish()
    }
    card.addEventListener('animationend', once, { once: true })
    setTimeout(once, 400)   // 兜底：动画被浏览器跳过时不至于留一个不可交互的浮层
  }

  const card = el('aside', 'api-key-hint')
  card.id = HINT_ID
  card.setAttribute('role', 'status')
  card.setAttribute('aria-live', 'polite')

  const closeBtn = el('button', 'api-key-hint-close', '✕')
  closeBtn.type = 'button'
  closeBtn.title = '关闭提示'
  closeBtn.setAttribute('aria-label', '关闭提示')
  closeBtn.addEventListener('click', close)

  const head = el('div', 'api-key-hint-head')
  head.append(el('span', 'api-key-hint-badge', '未配置'), closeBtn)

  const goBtn = el('button', 'btn primary sm', '去配置大模型')
  goBtn.type = 'button'
  goBtn.addEventListener('click', () => {
    if (typeof opts.onNavigate === 'function') {
      try { opts.onNavigate() } catch {}
    }
    close()
    if (typeof opts.go === 'function') {
      try { opts.go('/settings', { panel: 'api-ai' }) } catch {}
    }
  })

  const laterBtn = el('button', 'btn ghost sm', '稍后')
  laterBtn.type = 'button'
  laterBtn.addEventListener('click', close)

  const actions = el('div', 'api-key-hint-actions')
  actions.append(goBtn, laterBtn)

  card.append(
    head,
    el('div', 'api-key-hint-title', '还没有配置大模型 API Key'),
    el('div', 'api-key-hint-desc',
      'AI 总结、智能问答与 PDF 翻译都要用它。本地模型（如 Ollama）不需要密钥，可以忽略这条提示。'),
    actions
  )
  document.body.appendChild(card)

  // 打开后不抢焦点：它是提示，不是对话框，用户正在看首页
  return { element: card, close }
}

/**
 * 启动时的完整入口：首页 → 读设置 → 未配置则弹出。
 * options: { isHomeRoute(): boolean, shown(): boolean, loadSettings(): Promise,
 *            go(path, params), onClose(), onNavigate() }
 */
export async function maybePromptApiKey (options) {
  const opts = options || {}
  if (typeof document === 'undefined') return null
  if (typeof opts.isHomeRoute === 'function' && !opts.isHomeRoute()) return null
  if (typeof opts.shown === 'function' && opts.shown()) return null
  if (typeof opts.loadSettings !== 'function') return null
  let payload = null
  try {
    payload = await opts.loadSettings()
  } catch {
    return null
  }
  if (!apiKeyMissing(payload)) return null
  // 请求期间用户可能已经跳走，落地前再确认一次
  if (typeof opts.isHomeRoute === 'function' && !opts.isHomeRoute()) return null
  return mountApiKeyHint(opts)
}
