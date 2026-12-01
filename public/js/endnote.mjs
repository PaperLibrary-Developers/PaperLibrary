import { api } from './api.mjs'
import { go } from './shell/app-api.mjs'
import { h, toast, confirmDialog } from './util.mjs'

let state = { sources: [], projects: [] }
let inflight
let pollStarted = false
const expanded = new Map()

export function refreshCollections () {
  if (!inflight) {
    inflight = api.listEndNote().then(next => {
      const updated = { sources: next.sources || [], projects: next.projects || [] }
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
      h('div.endnote-side-heading', h('strong', '项目'), button('＋', createProject, { 'aria-label': '新建项目' })),
      ...state.projects.map(project => collectionLink(project.id, project.name, project.count)),
      h('div.endnote-side-heading', h('strong', 'EndNote'),
        h('a.btn.sm', { href: '#/settings?panel=endnote', 'aria-label': '管理 EndNote 库' }, '管理')),
      ...state.sources.map(source => fold(source.id, source.name + (source.connected ? '' : '（已断开）'), [
        collectionLink(source.id + ':all', '全部文献', source.count),
        ...source.sets.map(set => fold(source.id + ':' + set.id, set.name,
          set.groups.map(group => collectionLink(source.id + ':' + group.id, group.name, group.count)), false))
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

function dialog (title, body, actions) {
  const node = h('dialog.endnote-dialog', { 'aria-label': title }, h('div.fld-head',
    h('div.fld-title', title), button('关闭', () => node.close())),
  h('div.fld-body', body), actions ? h('div.fld-foot', actions) : null)
  document.body.appendChild(node)
  node.addEventListener('close', () => node.remove(), { once: true })
  node.showModal()
  return node
}

function nameDialog (title, initial, save) {
  const input = h('input.input', { 'aria-label': '项目名称', maxlength: '100', value: initial, autofocus: true })
  const form = h('form.endnote-form', input, h('button.btn.sm.primary', { type: 'submit' }, '保存'))
  const node = dialog(title, form)
  form.addEventListener('submit', async event => {
    event.preventDefault()
    const value = input.value.trim()
    if (!value) return toast('请输入项目名称', 'warn')
    const submit = form.querySelector('button')
    submit.disabled = true
    try {
      await save(value)
      node.close()
    } catch (err) {
      toast(err.message, 'error')
    } finally { submit.disabled = false }
  })
}

function createProject () {
  nameDialog('新建项目', '', async name => {
    const result = await api.createProject(name)
    await refreshCollections()
    go('all', { collection: result.id })
  })
}

function pathDialog (title, submitLabel, save) {
  const input = h('input.input', { 'aria-label': 'EndNote 文件路径', placeholder: 'C:\\文献\\我的库.enl', autofocus: true })
  const abort = h('div.hint', { role: 'status' })
  const browse = button('浏览…', async () => {
    browse.disabled = true
    try {
      const picked = await api.pickEndNote()
      if (picked.path) input.value = picked.path
    } catch (err) { abort.textContent = err.message }
    finally { browse.disabled = false }
  })
  const submit = h('button.btn.sm.primary', { type: 'submit' }, submitLabel)
  const form = h('form', h('div.endnote-form', input, browse, submit), abort)
  const node = dialog(title, form)
  form.addEventListener('submit', async event => {
    event.preventDefault()
    submit.disabled = true
    abort.textContent = ''
    try {
      await save(input.value)
      await refreshCollections()
      node.close()
    } catch (err) { abort.textContent = err.message }
    finally { submit.disabled = false }
  })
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
      h('div.hint', `${source.count} 条题录` + (source.lastSyncedAt ? ` · 最近同步 ${new Date(source.lastSyncedAt).toLocaleString()}` : '')),
      source.error ? h('div.hint', { role: 'status' }, source.error) : null,
      h('div.endnote-actions',
        source.connected ? button('立即同步', () => run(source, 'sync')) : null,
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

export async function addPapersToProject (ids) {
  try {
    const { projects } = await refreshCollections()
    if (!projects.length) {
      nameDialog('新建项目并加入文献', '', async name => {
        const { id } = await api.createProject(name)
        await api.updateProject(id, { action: 'add', ids })
        await refreshCollections()
        toast('已加入项目')
      })
      return
    }
    const options = projects.map(project => h('label.endnote-copy-choice',
      h('input', { type: 'checkbox', value: project.id }), h('span', project.name)))
    const submit = button('加入项目', async () => {
      const checked = [...node.querySelectorAll('input:checked')]
      if (!checked.length) return toast('请选择项目', 'warn')
      submit.disabled = true
      try {
        for (const choice of checked) await api.updateProject(choice.value, { action: 'add', ids })
        await refreshCollections()
        node.close()
        toast('已加入项目')
      } catch (err) { toast(err.message, 'error') }
      finally { submit.disabled = false }
    })
    const node = dialog('加入项目', h('div', options), submit)
  } catch (err) { toast(err.message, 'error') }
}

export function getCollection (id) {
  if (!id) return null
  const project = state.projects.find(project => project.id === id)
  if (project) return { ...project, project: true }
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
  return h('div.endnote-view-head', h('h1', info.name), info.project ? h('div.endnote-actions',
    button('文献关系图', () => openProjectMap(info)),
    button('重命名项目', () => nameDialog('重命名项目', info.name, async name => {
      await api.updateProject(id, { action: 'rename', name })
      await refreshCollections()
    })),
    button('删除项目', async () => {
      if (!await confirmDialog({ title: '删除项目', body: '项目中的文献和读书笔记会继续保存在文献库。' })) return
      try {
        await api.updateProject(id, { action: 'delete' })
        await refreshCollections()
        go('all')
      } catch (err) { toast(err.message, 'error') }
    })) : null)
}

async function openProjectMap (project) {
  try {
    const res = await api.listPapers({ collection: project.id, all: true })
    const buckets = new Map()
    for (const paper of res.items) {
      const tags = paper.tags?.length ? paper.tags : ['未标注主题']
      for (const tag of tags) {
        if (!buckets.has(tag)) buckets.set(tag, [])
        buckets.get(tag).push(paper)
      }
    }
    const map = h('div.project-map', h('strong.project-map-root', project.name))
    for (const [tag, papers] of buckets) {
      map.appendChild(h('section.project-map-branch', h('h3', tag), h('div.project-map-papers',
        ...papers.map(paper => h('div.project-map-item',
          h('a', { href: '#/paper/' + encodeURIComponent(paper.id), onclick: () => node.close() }, paper.title),
          paper.notesLength ? h('a', { href: '#/paper/' + encodeURIComponent(paper.id) + '?notes=1',
            onclick: () => node.close() }, '读书笔记') : null,
          paper.hasPdf ? h('a', { href: api.pdfUrl(paper.id), target: '_blank', rel: 'noopener' }, 'PDF') : null)))))
    }
    if (!buckets.size) map.appendChild(h('div.hint', '项目里还没有文献。'))
    const node = dialog('按标签查看项目文献', map)
  } catch (err) { toast(err.message, 'error') }
}
