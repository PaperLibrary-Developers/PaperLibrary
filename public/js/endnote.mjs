import { api } from './api.mjs'
import { h, toast } from './util.mjs'

let state = { sources: [] }
let inflight
let pollStarted = false
const expanded = new Map()

export function refreshCollections () {
  if (!inflight) {
    inflight = api.listEndNote().then(next => {
      const updated = { sources: next.sources || [] }
      if (JSON.stringify(updated) !== JSON.stringify(state)) {
        state = updated
        document.dispatchEvent(new Event('collections:changed'))
      }
      return state
    }).finally(() => { inflight = null })
  }
  return inflight
}

function button (text, onclick, extra = {}) {
  return h('button.btn.sm', { type: 'button', onclick, ...extra }, text)
}

function collectionLink (id, text, count) {
  const label = h('span.fld-name', text)
  const link = h('a.endnote-link', {
    href: '#/all?' + new URLSearchParams({ collection: id }).toString(),
    title: text, 'data-collection': id
  }, label, count == null ? null : h('span.fld-count', String(count)))
  return link
}

function collectionCount (item) {
  return item.total > item.count ? `${item.count}/${item.total}` : item.count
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
      ...state.sources.map(source => fold(source.id, source.name + (source.connected ? '' : '（已断开）'), [
        collectionLink(source.id + ':all', '全部文献', collectionCount(source)),
        ...source.sets.map(set => fold(source.id + ':' + set.id, set.name,
          set.groups.map(group => collectionLink(source.id + ':' + group.id, group.name, collectionCount(group))), false))
      ], true))
    )
    markActive()
  }
  if (!pollStarted) {
    pollStarted = true
    window.setInterval(() => { if (!document.hidden) refreshCollections().catch(() => {}) }, 5000)
  }
  document.addEventListener('collections:changed', render)
  window.addEventListener('hashchange', markActive)
  render()
  refreshCollections().catch(() => {})
  return root
}

function pathDialog (title, submitLabel, save) {
  const input = h('input.input', { 'aria-label': 'EndNote 文件路径', placeholder: 'C:\\文献\\我的库.enl', autofocus: true })
  const status = h('div.hint.endnote-picker-status', { role: 'status' })
  const close = button('关闭', () => node.close())
  const browse = button('浏览…', async () => {
    if (fields.disabled || document.querySelector('.endnote-picker-lock[open]')) return
    const lock = h('dialog.endnote-picker-lock', { 'aria-labelledby': 'endnote-picker-lock-title' },
      h('p.endnote-picker-lock-message', { id: 'endnote-picker-lock-title', autofocus: true, tabindex: '-1' },
        '请在 Windows 文件窗口中选择 .enl 文件，或取消返回。'))
    lock.addEventListener('cancel', event => event.preventDefault())
    document.body.appendChild(lock)
    let focus = browse
    try {
      lock.showModal()
      const picked = await api.pickEndNote()
      if (picked.path) {
        input.value = picked.path
        focus = input
      }
      status.textContent = ''
    } catch (err) { status.textContent = err.message }
    finally {
      lock.close()
      lock.remove()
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
  let pending = false
  const run = async (source, action, extra = {}) => {
    if (pending) return
    pending = true
    try {
      const response = await api.updateEndNote(source.id, { action, ...extra })
      await refreshCollections()
      const error = response.sources.find(item => item.id === source.id)?.error
      if (error) toast(error, 'error')
      else if (action === 'sync') toast('同步完成')
      else if (action === 'restore') toast('已恢复隐藏题录')
    } catch (err) { toast(err.message, 'error') }
    finally { pending = false; render() }
  }
  function sourcePanel (source) {
    const sets = source.sets.filter(set => set.groups.length).map(set => {
      const choices = set.groups.map(group => h('label.endnote-copy-choice',
        h('input', { type: 'checkbox', checked: group.copy, onchange: event => run(source, 'copy', {
          group: group.id, enabled: event.target.checked
        }) }), h('span', group.name)))
      return h('div.endnote-copy-set', h('strong', set.name), choices)
    })
    return h('section.endnote-source',
      h('div.endnote-source-title', h('strong', source.name), h('span.badge', source.connected ? '已连接' : '已断开')),
      h('div.hint.endnote-path', source.path),
      h('div.hint', `EndNote 共 ${source.total} 条题录` + (source.hidden ? ` · Nexus 显示 ${source.count} 条，隐藏 ${source.hidden} 条` : '') +
        (source.lastSyncedAt ? ` · 最近同步 ${new Date(source.lastSyncedAt).toLocaleString()}` : '')),
      source.error ? h('div.hint', { role: 'status' }, source.error) : null,
      h('div.endnote-actions',
        source.connected ? button('立即同步', () => run(source, 'sync')) : null,
        source.connected && source.hidden ? button('恢复已隐藏题录', () => run(source, 'restore')) : null,
        source.connected ? button('断开', () => run(source, 'disconnect')) : button('重新连接', () => run(source, 'reconnect')),
        button('重新定位', () => pathDialog('定位同一个 EndNote 库', '连接', path => api.updateEndNote(source.id, { action: 'relocate', path })))),
      h('details', { open: expanded.get('copy:' + source.id) || false, ontoggle: event => expanded.set('copy:' + source.id, event.currentTarget.open) },
        h('summary', '分组本地副本'), sets))
  }
  function render () {
    list.replaceChildren(...state.sources.map(sourcePanel))
    if (!state.sources.length) list.appendChild(h('div.hint', '还未连接 EndNote 文献库。'))
  }
  document.addEventListener('collections:changed', render, { signal })
  refreshCollections().then(render).catch(err => { list.textContent = err.message })
  return h('div', button('连接 EndNote 库', () => pathDialog('连接 EndNote 库', '连接', api.connectEndNote)), list)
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
