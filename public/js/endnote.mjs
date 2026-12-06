import { api } from './api.mjs'
import { h, toast } from './util.mjs'

let state = { sources: [] }
let inflight
let pollStarted = false
const expanded = new Map()

export function refreshCollections (afterWrite = false) {
  if (afterWrite && inflight) return inflight.catch(() => {}).then(() => refreshCollections())
  if (!inflight) {
    inflight = api.listEndNote().then(next => {
      const updated = { sources: next.sources || [] }
      if (JSON.stringify(updated) !== JSON.stringify(state)) {
        const previous = new Map(state.sources.map(source => [source.id, source.revision]))
        const papersChanged = updated.sources.length !== previous.size ||
          updated.sources.some(source => !previous.has(source.id) || previous.get(source.id) !== source.revision)
        state = updated
        document.dispatchEvent(new CustomEvent('collections:changed', { detail: { papersChanged } }))
      }
      return state
    }).finally(() => { inflight = null })
  }
  return inflight
}

function button (text, onclick, extra = {}) {
  return h('button.btn.sm', { type: 'button', onclick, ...extra }, text)
}

export function endnoteExportButton (ids) {
  const localWindows = ['localhost', '127.0.0.1', '[::1]'].includes(globalThis.location?.hostname) &&
    /Windows/i.test(globalThis.navigator?.userAgent || '')
  const download = button('导出 EndNote 题录', async () => {
    download.disabled = true
    try {
      const { filename, content, count, missing } = await api.exportEndNote(ids)
      const url = URL.createObjectURL(new Blob([content], { type: 'application/octet-stream' }))
      const link = h('a', { href: url, download: filename, hidden: true })
      document.body.appendChild(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 30_000)
      const skipped = missing ? `，跳过 ${missing} 条已移除的文献` : ''
      toast(`已导出 ${count} 条题录${skipped}。导入已有库时，请选 EndNote Import 和 Discard Duplicates。`)
    } catch (err) {
      toast(err.message, 'error')
    } finally {
      download.disabled = false
    }
  }, { title: '下载仅含题录的 .enw 文件，用于导入已有库' })
  if (!localWindows) return download

  const action = button('新建 EndNote 库', async () => {
    let lock
    action.disabled = true
    try {
      lock = h('dialog.modal.endnote-create-dialog', {
        'aria-label': '新建 EndNote 文献库', oncancel: event => event.preventDefault()
      },
        h('h3', '新建 EndNote 文献库'), h('p', '请在文件选择器中选择保存位置和库名。'))
      document.body.appendChild(lock)
      lock.showModal()
      const { path } = await api.pickEndNote(false, true)
      if (!path) return
      lock.querySelector('p').textContent = '正在写入题录和 PDF，完成后会自动连接。'
      const { name, count, attachments, missing, missingPdfs } = await api.createEndNote(path, ids)
      const skipped = [
        missing ? `跳过 ${missing} 条已移除的文献` : '',
        missingPdfs.length ? `${missingPdfs.length} 篇原 PDF 找不到，已仅导入题录` : ''
      ].filter(Boolean)
      toast([`已建库并连接「${name}」，入库 ${count} 条题录、${attachments} 份 PDF`, ...skipped].join('，'))
      refreshCollections(true).catch(() => {})
    } catch (err) {
      toast(err.message, 'error')
    } finally {
      lock?.remove()
      action.disabled = false
    }
  }, { title: '新建 EndNote 文献库，复制 PDF 并自动连接到 PaperLibrary' })
  return h('span.endnote-export-actions', action, download)
}

function collectionLink (id, text, count) {
  const label = h('span.fld-name', text)
  const link = h('a.endnote-link', {
    href: '#/all?' + new URLSearchParams({ collection: id }).toString(),
    title: text, 'data-collection': id,
    // 窄屏时侧栏是浮层抽屉：点了分组要随手收起，否则遮罩盖着刚打开的结果。
    onclick: () => document.dispatchEvent(new CustomEvent('sidebar:close'))
  }, label, count == null ? null : h('span.fld-count', String(count)))
  return link
}

function collectionCount (item) {
  return item.total > item.count ? `${item.count}/${item.total}` : item.count
}

function connectionDot (connected) {
  const label = connected ? '已连接' : '已断开'
  return h('span.endnote-connection-dot', {
    'data-connected': String(connected), role: 'img', 'aria-label': label, title: label
  })
}

function fold (key, title, children, defaultOpen) {
  const node = h('details.endnote-fold', { open: expanded.get(key) ?? defaultOpen },
    h('summary', title), h('div.endnote-branch', children))
  node.addEventListener('toggle', () => { expanded.set(key, node.open) })
  return node
}

export function collectionSidebar () {
  const root = h('div.endnote-sidebar')
  function markActive () {
    const active = new URLSearchParams(location.hash.split('?')[1] || '').get('collection')
    for (const link of root.querySelectorAll('[data-collection]')) {
      if (link.dataset.collection === active) {
        link.setAttribute('aria-current', 'page')
        for (let ancestor = link.parentElement; ancestor && ancestor !== root; ancestor = ancestor.parentElement) {
          if (ancestor.tagName === 'DETAILS') ancestor.open = true
        }
      } else link.removeAttribute('aria-current')
    }
  }
  function render () {
    root.replaceChildren(
      h('div.endnote-side-heading', h('strong', 'EndNote'),
        h('a.btn.sm', { href: '#/settings?panel=endnote', 'aria-label': '管理 EndNote 库' }, '管理')),
      ...state.sources.map(source => fold(source.id,
        h('span.endnote-source-label',
          h('span.endnote-source-name', { title: source.name }, source.name), connectionDot(source.connected)), [
        collectionLink(source.id + ':all', '全部文献', collectionCount(source)),
        ...source.sets.map(set => fold(source.id + ':' + set.id, set.name,
          set.groups.map(group => collectionLink(source.id + ':' + group.id, group.name, collectionCount(group))), false))
      ], true))
    )
    markActive()
  }
  if (!pollStarted) {
    pollStarted = true
    const poll = () => { if (!document.hidden) refreshCollections().catch(() => {}) }
    window.setInterval(poll, 5000)
    document.addEventListener('visibilitychange', poll)
  }
  document.addEventListener('collections:changed', render)
  window.addEventListener('hashchange', markActive)
  render()
  refreshCollections().catch(() => {})
  return root
}

async function browsePaths (multiple = false) {
  if (document.querySelector('.endnote-picker-lock[open]')) return []
  const lock = h('dialog.endnote-picker-lock', { 'aria-labelledby': 'endnote-picker-lock-title' },
    h('p.endnote-picker-lock-message', { id: 'endnote-picker-lock-title', autofocus: true, tabindex: '-1' },
      '请在 Windows 文件窗口中选择 .enl 文件，或取消返回。'))
  lock.addEventListener('cancel', event => event.preventDefault())
  document.body.appendChild(lock)
  try {
    lock.showModal()
    const picked = await api.pickEndNote(multiple)
    return picked.paths || (picked.path ? [picked.path] : [])
  } finally {
    lock.close()
    lock.remove()
  }
}

function connectionNotice ({ added, duplicates, failed }) {
  const parts = []
  if (added.length) parts.push(`已连接 ${added.length} 个 EndNote 库`)
  if (duplicates.length) parts.push(added.length || failed.length
    ? `跳过 ${duplicates.length} 个已登记的库`
    : '找到的 EndNote 库均已登记')
  if (failed.length) parts.push(`${failed.length} 个库读取失败：${failed[0].error}`)
  toast(parts.join('，') || '此文件夹中没有找到 .enl 文献库', failed.length ? 'error' : undefined)
}

function connectionForm (signal) {
  let busy = false
  const input = h('input.input', {
    type: 'text', 'aria-label': 'EndNote 文件或文件夹路径', autocomplete: 'off',
    placeholder: '拖入 .enl，或粘贴文件 / 文件夹路径'
  })
  const browse = button('浏览…', () => connect(() => browsePaths(true), browse),
    { title: '从磁盘选择一个或多个 EndNote 文献库' })
  const submit = h('button.btn.sm.primary', { type: 'submit' }, '连接')
  const form = h('form.endnote-connect.import-drop', {
    onsubmit: event => {
      event.preventDefault()
      const path = input.value.trim()
      if (path) connect(() => path, input)
      else input.focus()
    },
    ondragover: event => {
      if (!event.dataTransfer.types.includes('Files')) return
      event.preventDefault()
      event.dataTransfer.dropEffect = busy ? 'none' : 'link'
      if (!busy) form.classList.add('dragging')
    },
    ondragleave: event => {
      if (!form.contains(event.relatedTarget)) form.classList.remove('dragging')
    },
    ondrop: event => {
      event.preventDefault()
      form.classList.remove('dragging')
      if (busy) return
      const files = Array.from(event.dataTransfer.files).filter(file => /\.enl$/i.test(file.name))
      if (files.length) connect(() => api.endNoteDropPaths(files))
      else toast('请拖入 EndNote 的 .enl 文件', 'error')
    }
  }, input, browse, submit)

  async function connect (getSelection, trigger) {
    if (busy) return
    busy = input.disabled = browse.disabled = submit.disabled = true
    submit.textContent = '连接中…'
    form.setAttribute('aria-busy', 'true')
    try {
      const selection = await getSelection()
      if (!selection?.length || signal.aborted) return
      const result = await api.connectEndNote(selection)
      if (!signal.aborted) {
        if (result.added.length) input.value = ''
        connectionNotice(result)
      }
      await refreshCollections(true)
    } catch (err) {
      if (!signal.aborted) toast(err.message, 'error')
    } finally {
      busy = input.disabled = browse.disabled = submit.disabled = false
      submit.textContent = '连接'
      form.removeAttribute('aria-busy')
      if (trigger && !signal.aborted) trigger.focus({ preventScroll: true })
    }
  }
  return form
}

function pathDialog (title, submitLabel, save) {
  const input = h('input.input', { 'aria-label': 'EndNote 文件路径', placeholder: 'C:\\文献\\我的库.enl', autofocus: true })
  const status = h('div.hint.endnote-picker-status', { role: 'status' })
  const close = button('关闭', () => node.close())
  const browse = button('浏览…', async () => {
    if (fields.disabled) return
    let focus = browse
    try {
      const [path] = await browsePaths()
      if (path) {
        input.value = path
        focus = input
      }
      status.textContent = ''
    } catch (err) { status.textContent = err.message }
    finally {
      if (node.open) focus.focus()
    }
  })
  const submit = h('button.btn.sm.primary', { type: 'submit' }, submitLabel)
  const fields = h('fieldset.endnote-form', input, browse, submit)
  const form = h('form', fields, status)
  const node = h('dialog.endnote-dialog', { 'aria-label': title },
    h('div.fld-head', h('div.fld-title', title), close),
    h('div.fld-body.fld-body--ask', form))

  function setPending (message) {
    fields.disabled = close.disabled = message !== null
    if (message !== null) status.textContent = message
  }

  node.addEventListener('cancel', event => { if (fields.disabled) event.preventDefault() })
  node.addEventListener('close', () => node.remove(), { once: true })
  form.addEventListener('submit', async event => {
    event.preventDefault()
    if (fields.disabled) return
    setPending('正在连接 EndNote 库…')
    try {
      await save(input.value)
      await refreshCollections()
      node.close()
    } catch (err) {
      status.textContent = err.message
    } finally {
      setPending(null)
      if (node.open) input.focus()
    }
  })
  document.body.appendChild(node)
  node.showModal()
}

export function endNoteSettings (signal) {
  const list = h('div.endnote-settings-list', h('div.hint', '正在读取连接…'))
  let pending = ''
  const PENDING_TEXT = {
    sync: '正在同步题录…',
    restore: '正在恢复隐藏题录…',
    disconnect: '正在断开连接…',
    reconnect: '正在重新连接…'
  }
  const run = async (source, action, extra = {}) => {
    if (pending) return
    pending = action
    render()
    try {
      const response = await api.updateEndNote(source.id, { action, ...extra })
      await refreshCollections()
      const error = response.sources.find(item => item.id === source.id)?.error
      if (error) toast(error, 'error')
      else if (action === 'sync') toast('同步完成')
      else if (action === 'restore') toast('已恢复隐藏题录')
    } catch (err) { toast(err.message, 'error') }
    finally { pending = ''; render() }
  }
  function sourcePanel (source) {
    return h('section.endnote-source',
      h('div.endnote-source-title', h('strong', source.name), h('span.badge', source.connected ? '已连接' : '已断开')),
      h('div.hint.endnote-path', source.path),
      h('div.hint', `EndNote 共 ${source.total} 条题录` + (source.hidden || source.duplicates ? ` · PaperLibrary 显示 ${source.count} 条` : '') +
        (source.duplicates ? ` · 合并显示 ${source.duplicates} 条重复题录` : '') +
        (source.hidden ? ` · 隐藏 ${source.hidden} 条` : '') +
        (source.lastSyncedAt ? ` · 最近同步 ${new Date(source.lastSyncedAt).toLocaleString()}` : '')),
      source.error ? h('div.hint', { role: 'status' }, source.error) : null,
      pending ? h('div.hint', { role: 'status' }, PENDING_TEXT[pending] || '正在处理…') : null,
      h('div.endnote-actions',
        source.connected ? button('立即同步', () => run(source, 'sync'), { disabled: !!pending }) : null,
        source.connected && source.hidden ? button('恢复已隐藏题录', () => run(source, 'restore'), { disabled: !!pending }) : null,
        source.connected ? button('断开', () => run(source, 'disconnect'), { disabled: !!pending }) : button('重新连接', () => run(source, 'reconnect'), { disabled: !!pending }),
        button('重新定位', () => pathDialog('定位同一个 EndNote 库', '连接', path => api.updateEndNote(source.id, { action: 'relocate', path })), { disabled: !!pending })))
  }
  function render () {
    list.replaceChildren(...state.sources.map(sourcePanel))
    if (!state.sources.length) list.appendChild(h('div.hint', '还未连接 EndNote 文献库。'))
  }
  document.addEventListener('collections:changed', render, { signal })
  refreshCollections().then(render).catch(err => { list.textContent = err.message })
  return h('div', connectionForm(signal), list)
}

function getCollection (id) {
  if (!id) return null
  const [sourceId, groupId] = id.split(':')
  const source = state.sources.find(source => source.id === sourceId)
  if (!source) return null
  if (groupId === 'all') return { name: source.name }
  for (const set of source.sets) {
    const group = set.id === groupId ? set : set.groups.find(group => group.id === groupId)
    if (group) return { name: `${source.name} / ${group.name}` }
  }
  return null
}

export function collectionHeader (id) {
  const info = getCollection(id)
  if (!info) return null
  return h('div.endnote-view-head', h('h1', info.name))
}
