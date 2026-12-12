// Only local view settings. Names and explicit snapshots persist in the library.
export function session (signal, library) {
  const key = 'paperlibrary.desk.v3.' + library
  let state
  try { state = JSON.parse(localStorage.getItem(key)) } catch {}
  if (!state || state.version !== 3) state = { version: 3, views: {}, positions: {}, selected: {}, layouts: {}, compare: {} }
  state.recent ||= []
  let timer
  function flush () {
    clearTimeout(timer)
    try { localStorage.setItem(key, JSON.stringify(state)) } catch {}
  }
  function save () {
    clearTimeout(timer)
    timer = setTimeout(flush, 180)
  }
  function snapshot (papers, tab, active, template) {
    const ids = papers.map(p => p.id)
    const select = dict => Object.fromEntries(ids.filter(id => Object.hasOwn(dict, id)).map(id => [id, dict[id]]))
    const compare = {}
    for (const [name, options] of Object.entries(state.compare)) {
      compare[name] = { ...options, widths: select(options.widths), hidden: options.hidden.filter(id => ids.includes(id)),
        pin: ids.includes(options.pin) ? options.pin : null }
    }
    return structuredClone({ ids, active, tab, template, compare, layouts: state.layouts,
      selected: select(state.selected), positions: select(state.positions), views: select(state.views) })
  }
  function visit (entry) {
    const id = entry.tab === 'compare' ? entry.ids + ':' + entry.template
      : entry.tab === 'figures' ? entry.active + ':' + (entry.figure || '') : entry.active
    if (entry.tab === 'figures' && !entry.figure) return
    const existing = state.recent.find(r => r.id === id && r.tab === entry.tab)
    if (!entry.subtitle || (entry.tab === 'compare' && existing && !entry.subtitle.includes(' · '))) entry.subtitle = existing?.subtitle || entry.subtitle
    state.recent = [{ ...entry, id, time: Date.now() },
      ...state.recent.filter(r => r.id !== id || r.tab !== entry.tab)].slice(0, 30)
    save()
  }
  window.addEventListener('pagehide', () => queueMicrotask(flush), { signal })
  signal.addEventListener('abort', () => queueMicrotask(flush), { once: true })
  return { state, save, flush, snapshot, visit }
}
