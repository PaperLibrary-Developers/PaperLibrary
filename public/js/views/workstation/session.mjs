// Only view settings belong here. Papers, images and model answers stay in the library.
const key = 'paperlibrary.desk.v3'
export function session (signal) {
  let state
  try { state = JSON.parse(localStorage.getItem(key)) } catch {}
  if (!state || state.version !== 3) state = { version: 3, views: {}, positions: {}, selected: {}, layouts: {}, compare: {} }
  let timer
  function flush () {
    clearTimeout(timer)
    try { localStorage.setItem(key, JSON.stringify(state)) } catch {}
  }
  function save () {
    clearTimeout(timer)
    timer = setTimeout(flush, 180)
  }
  window.addEventListener('pagehide', flush, { signal })
  signal.addEventListener('abort', () => queueMicrotask(flush), { once: true })
  return { state, save, flush }
}
