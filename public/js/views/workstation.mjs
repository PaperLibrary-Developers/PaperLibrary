import { h, debounce, toast } from '../util.mjs'
import { api } from '../api.mjs'
import { home, projectDialog } from './workstation/home.mjs'
import { session } from './workstation/session.mjs'
import { layout } from './workstation/layout.mjs'
import { paperTabs } from './workstation/tabs.mjs'
import { go, getState, savePrefs } from '../shell/app-api.mjs'
import { btn, tool, icon, modal, short, busy, muted, problem } from './workstation/ui.mjs'
import { figures } from './workstation/figures.mjs'
import { analysis } from './workstation/analysis.mjs'
import { compare } from './workstation/compare.mjs'

const modes = {
  figures: ['图表解读', 'figures', figures],
  deep: ['深度分析', 'deep', analysis],
  compare: ['横向对比', 'matrix', compare]
}

export async function workstationHandler ({ outlet, params, routeParams, path, signal }) {
  let catalog
  try { catalog = await api.deskProjects(signal) } catch (err) {
    if (signal.aborted) return
    outlet.replaceChildren(problem(err, () => workstationHandler({ outlet, params, routeParams, path, signal })))
    return
  }
  if (signal.aborted) return
  let projects = catalog.projects
  const desk = session(signal, catalog.library)
  const { state, save } = desk
  let project = projects.find(item => item.id === params.get('project'))
  if (params.has('project') && !project) toast('未找到该工作区', 'warn')
  const snapshot = project?.snapshot
  if (snapshot) {
    for (const key of ['views', 'positions', 'selected']) {
      for (const id of snapshot.ids) delete state[key][id]
      Object.assign(state[key], structuredClone(snapshot[key]))
    }
    state.layouts = structuredClone(snapshot.layouts)
    state.compare = structuredClone(snapshot.compare)
  }
  if (!project) project = projects.find(item => item.id === params.get('workspace'))
  const input = params.get('ids') || routeParams.id || params.get('paperId') || params.get('id') || ''
  const ids = snapshot?.ids || [...new Set(input.split(',').map(x => x.trim()).filter(Boolean))].slice(0, 8)
  const requested = snapshot?.tab || (path.startsWith('/deep') ? 'deep' : path === '/compare' ? 'compare' : params.get('tab'))
  let tab = Object.hasOwn(modes, requested) ? requested : 'figures'
  let current = snapshot?.active || (ids.includes(params.get('active')) ? params.get('active') : ids[0])
  let papers = []
  const { positions, selected } = state
  if (current && params.get('figure')) selected[current] = params.get('figure')
  if (current && Number(params.get('pdfPage')) > 0 && positions[current]?.page !== Number(params.get('pdfPage'))) positions[current] = { page: Number(params.get('pdfPage')) }
  let template = snapshot?.template || params.get('template') || state.template || 'general'
  let scope
  const tabs = h('nav.rd-tabs', { 'aria-label': '工作站工具' })
  const sidebar = h('aside.rd-sidebar')
  const list = h('nav.rd-docs', { 'aria-label': '已打开文献', hidden: true })
  const outline = h('div.rd-outline')
  const body = h('div.rd-body')
  function openDetail (paperId, page) {
    scope.signal.dispatchEvent(new Event('snapshot'))
    desk.flush()
    go('paper/' + encodeURIComponent(paperId), { from: 'workstation', pdfPage: page })
  }
  const detail = tool('文献详情', () => openDetail(current), 'book', '.rd-detail')
  detail.append(h('span.rd-detail-label', '文献详情'))
  const controls = h('div.rd-controls')
  const brand = h('div.rd-brand', tool('返回文献库', () => go('all'), 'back'), h('i'), h('h1', '文献工作站'))
  const root = h('div.rd',
    h('header.rd-bar', brand, tabs, controls), list,
    h('div.rd-split', sidebar, body,
      h('button.rd-shade', { 'aria-label': '关闭目录', onclick: () => root.classList.remove('rd-open') })))
  outlet.replaceChildren(root)
  sidebar.append(outline)
  const frame = layout(root, sidebar, body, save, signal)
  brand.append(frame.left)
  const saveProject = tool('保存工作区', () => {
    scope.signal.dispatchEvent(new Event('snapshot'))
    projectDialog(scope.signal, project, 'save', desk.snapshot(papers, tab, current, template), records => {
      projects = records
      project = records[0]
      persist()
    })
  }, 'save')
  saveProject.append(h('span.rd-save-label', '保存工作区'))
  saveProject.classList.add('rd-save-project')
  const start = tool('工作站首页', () => go('workstation', { tab }), 'matrix')
  controls.append(start, saveProject, detail, frame.right, frame.focus,
    tool('切换明暗主题', () => savePrefs({ theme: getState().prefs.theme === 'night' ? 'paper' : 'night' }, { silent: true }), 'sun'))
  window.addEventListener('keydown', e => {
    if (current && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && !document.querySelector('dialog[open]')) {
      e.preventDefault()
      saveProject.click()
    }
  }, { signal })
  signal.addEventListener('abort', () => scope?.abort(), { once: true })
  body.append(busy('正在读取文献'))
  function persist () {
    const values = { ids: papers.map(p => p.id).join(','), tab }
    if (current) values.active = current
    if (project && current) values.workspace = project.id
    if (selected[current]) values.figure = selected[current]
    if (tab === 'compare') values.template = template
    if (current) history.replaceState(history.state, '', '#/workstation?' + new URLSearchParams(values))
    else history.replaceState(history.state, '', '#/workstation?tab=' + tab)
    if (current) {
      state.last = { ...values, title: project?.name || papers.find(p => p.id === current)?.title }
      const title = tab === 'compare' ? papers.map(p => p.title).join(' / ') : papers.find(p => p.id === current)?.title
      desk.visit({ ...values, title, subtitle: tab === 'compare' ? papers.length + ' 篇文献' : '' })
      state.template = template
      save()
    }
  }
  function switchTo (id, mode = tab, figureId) {
    if (figureId) {
      selected[id] = figureId
      if (state.views[id]?.readers) delete state.views[id].readers.figures
    }
    current = id
    tab = mode
    root.classList.remove('rd-open')
    draw()
  }
  function reorder (from, to) {
    const start = papers.findIndex(p => p.id === from)
    const end = papers.findIndex(p => p.id === to)
    if (start < 0 || end < 0 || start === end) return
    papers.splice(end, 0, papers.splice(start, 1)[0])
    draw()
  }
  function renderList () {
    paperTabs(list, papers, current, id => {
      if (id !== current || tab === 'compare') switchTo(id, tab === 'compare' ? 'deep' : tab)
    }, id => {
      const i = papers.findIndex(p => p.id === id)
      papers = papers.filter(p => p.id !== id)
      if (!papers.length) { project = null; delete state.last; save() }
      switchTo(current === id ? (papers[i] || papers.at(-1))?.id : current)
    }, reorder, showPicker)
    detail.hidden = start.hidden = saveProject.hidden = !current
    saveProject.title = (project ? '保存工作区 · ' + project.name : '保存工作区') + ' (Ctrl+S)'
  }
  function draw () {
    if (signal.aborted) return
    scope?.abort()
    scope = new AbortController()
    const local = scope.signal
    persist()
    renderList()
    tabs.replaceChildren(...Object.entries(modes).map(([key, [label, glyph]]) =>
      btn(label, () => { if (key !== tab) switchTo(current, key) }, glyph, '', { 'aria-pressed': String(key === tab) })))
    outline.replaceChildren()
    body.replaceChildren()
    frame.apply(tab, state.layouts[tab] ||= {}, !papers.length)
    if (!papers.length) {
      root.classList.add('rd-start')
      home({ body, state, projects, tab, picker: picker(local, []), signal: local, changed: records => {
        projects = records
        if (state.last?.workspace) {
          const saved = projects.find(p => p.id === state.last.workspace)
          if (saved) state.last.title = saved.name
          else delete state.last
          save()
        }
        draw()
      } })
      return
    }
    root.classList.remove('rd-start')
    const paper = papers.find(p => p.id === current)
    const view = state.views[current] ||= {}
    const ctx = { signal: local, paper, papers, positions, body, outline, switchTo, showPicker, view, save,
      visit: subtitle => {
        if (!local.aborted) desk.visit({ ...state.last, title: tab === 'compare' ? papers.map(p => p.title).join(' / ') : paper.title, subtitle })
      },
      mode: tab, root, state, reorder, openDetail, focus: () => frame.focus.click(),
      figure: selected[current], template, hideRail: () => root.classList.remove('rd-open'),
      selectFigure: id => { selected[current] = id; persist() },
      setTemplate: t => { template = t; persist() } }
    modes[tab][2](ctx).catch(err => { if (!local.aborted) body.replaceChildren(problem(err, draw)) })
  }
  function showPicker () {
    if (!scope || papers.length >= 8) return
    const dialog = modal('添加文献', scope.signal)
    const content = picker(scope.signal, papers, dialog)
    dialog.append(h('div.rd-modal-content', h('div.rd-line', h('h2', '添加文献'), tool('关闭', () => dialog.close(), 'close')), content))
    content.querySelector('input').focus()
  }
  function picker (local, existing, dialog) {
    const input = h('input', { type: 'search', placeholder: '搜索题名、作者或期刊', 'aria-label': '搜索文献' })
    const results = h('div.rd-results')
    const label = h('div.rd-subhead')
    const picks = new Map()
    const done = btn('添加所选', async () => {
      done.disabled = true
      try {
        const items = await Promise.all([...picks.keys()].map(id => api.getPaper(id, local)))
        if (local.aborted || (dialog && !dialog.open)) return
        papers.push(...items.map(r => ({ ...r.paper, pdfExists: r.pdfExists })))
        dialog?.close()
        switchTo(current || papers[0].id)
      } catch (err) { if (!local.aborted) toast(err.message, 'error'); done.disabled = false }
    }, 'plus', '.rd-solid', { disabled: true })
    let seq = 0
    async function search () {
      const token = ++seq
      try {
        const res = await api.listPapers({ q: input.value.trim(), sort: 'updatedAt', pageSize: 40 })
        if (token !== seq || local.aborted) return
        label.textContent = input.value.trim() ? '匹配文献 · ' + res.total : '最近更新'
        results.replaceChildren(...res.items.map(p => {
          const exists = existing.some(x => x.id === p.id)
          const check = h('span.rd-check', exists || picks.has(p.id) ? '✓' : '')
          const pick = h('button.rd-result', { type: 'button', disabled: exists, 'aria-pressed': String(picks.has(p.id)),
            onclick: () => {
              if (picks.has(p.id)) picks.delete(p.id)
              else if (picks.size + existing.length === 8) return toast('一次最多选择 8 篇', 'warn')
              else picks.set(p.id, p)
              pick.setAttribute('aria-pressed', String(picks.has(p.id)))
              check.textContent = picks.has(p.id) ? '✓' : ''
              done.disabled = !picks.size
              done.textContent = picks.size ? '添加所选文献（' + picks.size + '）' : '添加所选'
            } }, icon('pdf', 20), h('div', h('strong', p.title), muted(short(p))), check)
          return pick
        }))
        if (!res.items.length) results.append(muted('没有找到匹配的文献。'))
      } catch (err) { if (!local.aborted) results.replaceChildren(problem(err, search)) }
    }
    const delay = debounce(search, 180)
    input.oninput = delay
    input.onkeydown = e => { if (e.key === 'Enter') { delay.cancel(); search() } }
    search()
    return h('div.rd-selector', h('div.rd-search', icon('search'), input), label, results,
      h('div.rd-line', muted('可同时选择 1–8 篇'), done))
  }
  const loaded = await Promise.all(ids.map(id => api.getPaper(id, signal).catch(() => null)))
  if (signal.aborted) return
  papers = loaded.filter(Boolean).map(r => ({ ...r.paper, pdfExists: r.pdfExists }))
  if (papers.length !== ids.length) toast('部分文献无法读取，已跳过', 'warn')
  if (!papers.some(x => x.id === current)) current = papers[0]?.id
  draw()
}
