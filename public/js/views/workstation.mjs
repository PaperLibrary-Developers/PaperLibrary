import { h, debounce, toast } from '../util.mjs'
import { api } from '../api.mjs'
import { session } from './workstation/session.mjs'
import { layout } from './workstation/layout.mjs'
import { paperTabs } from './workstation/tabs.mjs'
import { go, getState, savePrefs } from '../shell/app-api.mjs'
import { btn, tool, icon, modal, short, tag, busy, muted, problem } from './workstation/ui.mjs'
import { figures } from './workstation/figures.mjs'
import { analysis } from './workstation/analysis.mjs'
import { compare } from './workstation/compare.mjs'

const modes = {
  figures: ['图表解读', 'figures', figures],
  deep: ['深度分析', 'deep', analysis],
  compare: ['横向对比', 'matrix', compare]
}

export async function workstationHandler ({ outlet, params, routeParams, path, signal }) {
  const desk = session(signal)
  const { state, save } = desk
  let last = state.last || {}
  const input = params.get('ids') || routeParams.id || params.get('paperId') || params.get('id') || ''
  const ids = [...new Set(input.split(',').map(x => x.trim()).filter(Boolean))].slice(0, 8)
  const requested = path.startsWith('/deep') ? 'deep' : path === '/compare' ? 'compare' : params.get('tab')
  let tab = Object.hasOwn(modes, requested) ? requested : 'figures'
  let current = ids.includes(params.get('active')) ? params.get('active') : ids[0]
  let papers = []
  const { positions, selected } = state
  if (current && params.get('figure')) selected[current] = params.get('figure')
  if (current && Number(params.get('pdfPage')) > 0 && positions[current]?.page !== Number(params.get('pdfPage'))) positions[current] = { page: Number(params.get('pdfPage')) }
  let template = params.get('template') || state.template || 'general'
  let scope
  const tabs = h('nav.rd-tabs', { 'aria-label': '工作站工具' })
  const sidebar = h('aside.rd-sidebar')
  const list = h('nav.rd-docs', { 'aria-label': '已打开文献', hidden: true })
  const outline = h('div.rd-outline')
  const body = h('div.rd-body')
  const detail = tool('文献详情', () => go('paper/' + encodeURIComponent(current)), 'book')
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
  controls.append(detail, frame.right, frame.focus,
    tool('切换明暗主题', () => savePrefs({ theme: getState().prefs.theme === 'night' ? 'paper' : 'night' }, { silent: true }), 'sun'))
  window.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
      e.preventDefault()
      showPicker()
    }
  }, { signal })
  signal.addEventListener('abort', () => scope?.abort(), { once: true })
  body.append(busy('正在读取文献'))
  function persist () {
    const values = { ids: papers.map(p => p.id).join(','), tab }
    if (current) values.active = current
    if (selected[current]) values.figure = selected[current]
    if (positions[current]?.page) values.pdfPage = positions[current].page
    if (tab === 'compare') values.template = template
    if (current) history.replaceState(history.state, '', '#/workstation?' + new URLSearchParams(values))
    else history.replaceState(history.state, '', '#/workstation?tab=' + tab)
    if (current) {
      state.last = last = { ...values, title: papers.find(p => p.id === current)?.title }
      state.template = template
      save()
    }
  }
  function switchTo (id, mode = tab, figureId) {
    if (figureId) selected[id] = figureId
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
      if (!papers.length) { last = {}; delete state.last; save() }
      switchTo(current === id ? (papers[i] || papers.at(-1))?.id : current)
    }, reorder, showPicker)
    detail.hidden = !current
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
      const resume = last.ids
        ? btn('继续阅读  ·  ' + last.title, () => { const { title, ...target } = last; go('workstation', target) }, 'book', '.rd-resume')
        : null
      body.append(h('div.rd-landing', h('div.rd-welcome', icon(modes[tab][1], 26),
        h('h2', tab === 'compare' ? '选择要对比的文献' : '从一篇文献开始'), resume,
        picker(local, []))))
      return
    }
    root.classList.remove('rd-start')
    const paper = papers.find(p => p.id === current)
    const view = state.views[current] ||= {}
    const ctx = { signal: local, paper, papers, positions, body, outline, switchTo, showPicker, view, save,
      root, state, reorder, focus: () => frame.focus.click(),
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
