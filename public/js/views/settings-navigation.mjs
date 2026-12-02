import { h } from '../util.mjs'
import { go } from '../shell/app-api.mjs'

const SECTION_STATE = 'set.sections'

function readSections () {
  try { return JSON.parse(localStorage.getItem(SECTION_STATE)) || {} } catch { return {} }
}

export function settingsNavigation (sections, initialId, signal) {
  const expanded = readSections()
  const entries = new Map()
  let active
  let foreground = 'detail'

  const nav = h('nav.settings-pane.settings-menu', { 'aria-label': '设置分类' })
  const detail = h('div.settings-pane.settings-detail')
  const menuEdge = h('button.settings-edge.settings-edge-menu', {
    type: 'button', onclick: () => bringForward('menu')
  }, '设置分类')
  const detailEdge = h('button.settings-edge.settings-edge-detail', {
    type: 'button', onclick: () => bringForward('detail')
  })
  const deck = h('div.settings-deck', nav, detail, menuEdge, detailEdge)

  function menuFocus () {
    return active.button.closest('[inert]') ? active.groupToggle : active.button
  }

  function updateLayers () {
    const stacked = getComputedStyle(deck).getPropertyValue('--settings-stacked').trim() === '1'
    const focus = document.activeElement
    nav.inert = Boolean(active && stacked && foreground === 'detail')
    detail.inert = !active || (stacked && foreground === 'menu')
    if (nav.inert && nav.contains(focus)) active.heading.focus({ preventScroll: true })
    if (active && detail.inert && detail.contains(focus)) menuFocus().focus({ preventScroll: true })
    if (!stacked && focus === menuEdge) menuFocus().focus({ preventScroll: true })
    if (!stacked && focus === detailEdge) active?.heading.focus({ preventScroll: true })
  }

  function bringForward (pane) {
    foreground = pane
    deck.dataset.front = pane
    updateLayers()
    const target = pane === 'menu' ? menuFocus() : active.heading
    target.focus({ preventScroll: true })
  }

  function select (entry, interactive) {
    if (active !== entry) {
      if (active) {
        active.page.hidden = true
        active.button.removeAttribute('aria-current')
      }
      active = entry
      entry.page.hidden = false
      entry.button.setAttribute('aria-current', 'page')
      detailEdge.textContent = entry.title
      detailEdge.setAttribute('aria-label', '返回' + entry.title + '详情')
      deck.dataset.hasDetail = 'true'
      detail.scrollTop = 0
      if (entry.onOpen) requestAnimationFrame(entry.onOpen)
    }
    if (interactive) {
      const url = new URL(location.href)
      const [path, query] = url.hash.split('?')
      const params = new URLSearchParams(query)
      params.set('panel', entry.id)
      url.hash = path + '?' + params
      history.replaceState(history.state, '', url)
      bringForward('detail')
    } else {
      deck.dataset.front = 'detail'
    }
  }

  function itemButton (className, title, hint, mark, onclick) {
    return h('button.' + className, { type: 'button', onclick },
      h('span.settings-item-title', title),
      hint ? h('span.settings-item-hint', hint) : null,
      mark)
  }

  function addPage (entry, parent, className, groupToggle) {
    const heading = h('h2', { id: 'settings-title-' + entry.id, tabindex: '-1' }, entry.title)
    const page = h('section.settings-page', { id: 'settings-panel-' + entry.id, hidden: true, 'aria-labelledby': heading.id },
      h('header.settings-page-head', heading, entry.action),
      h('div.settings-page-body', entry.content))
    const warning = entry.action ? h('span.privacy-mark.settings-item-warning', {
      title: '此设置涉及向模型服务商发送内容', 'aria-hidden': 'true'
    }, '!') : null
    const button = itemButton(className, entry.title, entry.hint, warning, () => select(entries.get(entry.id), true))
    button.setAttribute('aria-controls', page.id)
    entries.set(entry.id, { ...entry, page, button, heading, groupToggle })
    parent.append(button)
    detail.append(page)
  }

  for (const section of sections) {
    const group = h('div.settings-group')
    nav.append(group)
    if (!section.children) {
      addPage(section, group, 'settings-category')
      continue
    }
    const children = h('div.settings-children', { id: 'settings-children-' + section.id })
    const list = h('div.settings-child-list')
    children.append(list)
    const toggle = itemButton('settings-category', section.title, section.hint,
      h('span.set-sec-mark', { 'aria-hidden': 'true' }), () => {
        const open = children.inert
        setExpanded(open)
        expanded[section.id] = open
        try { localStorage.setItem(SECTION_STATE, JSON.stringify(expanded)) } catch { /* 浏览器可能禁用存储 */ }
      })
    toggle.setAttribute('aria-controls', children.id)
    function setExpanded (open) {
      toggle.setAttribute('aria-expanded', String(open))
      children.inert = !open
    }
    setExpanded(Boolean(expanded[section.id] || section.children.some(item => item.id === initialId)))
    group.append(toggle, children)
    for (const entry of section.children) addPage(entry, list, 'settings-subcategory', toggle)
  }

  const initial = entries.get(initialId)
  if (initial) select(initial, false)
  detail.inert = true
  const observer = new ResizeObserver(updateLayers)
  observer.observe(deck)
  signal.addEventListener('abort', () => observer.disconnect(), { once: true })
  requestAnimationFrame(updateLayers)
  return deck
}

export function settingsBackButton () {
  return h('button.btn.settings-back', {
    type: 'button',
    onclick: () => (history.length > 1 ? history.back() : go('#/'))
  }, h('span', { 'aria-hidden': 'true' }, '←'), '返回')
}
