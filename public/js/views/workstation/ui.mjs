import { h, toast, copyText } from '../../util.mjs'
import { svgIcon } from '../../icons.mjs'
import { go } from '../../shell/app-api.mjs'

const paths = {
  more: 'M5 12h.1M12 12h.1M19 12h.1 M5 11a1 1 0 1 0 .1 0M12 11a1 1 0 1 0 .1 0M19 11a1 1 0 1 0 .1 0',
  edit: 'm4 16 12-12 4 4-12 12-5 1Z M14 6l4 4',
  back: 'M20 12H4m7-7-7 7 7 7', close: 'M6 6l12 12M18 6 6 18',
  left: 'm15 5-7 7 7 7', right: 'm9 5 7 7-7 7', minus: 'M5 12h14',
  copy: 'M8 8h12v13H8zM4 16V4h12', expand: 'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5',
  crop: 'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5M8 12h8m-4-4v8',
  jump: 'M6 18 18 6M7 6h11v11', save: 'M4 16v4h16v-4M12 3v12m-5-5 5 5 5-5',
  book: 'M3 5q5-2 9 1 4-3 9-1v14q-5-2-9 1-4-3-9-1ZM12 6v14',
  matrix: 'M3 4h18v16H3zM3 10h18M3 15h18M9 4v16m6-16v16'
}
export const icon = (name, size = 17) => h('span.rd-icon', { html: paths[name]
  ? '<svg aria-hidden="true" viewBox="0 0 24 24" width="' + size + '" height="' + size + '" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="' + paths[name] + '"/></svg>'
  : svgIcon(name, size) })
export const btn = (label, click, symbol, cls = '', props = {}) => h('button.rd-btn' + cls,
  { type: 'button', onclick: click, ...props }, symbol && icon(symbol), label)
export const tool = (title, click, symbol, cls = '') => btn('', click, symbol, '.rd-tool' + cls, { title, 'aria-label': title })
export const muted = value => h('div.rd-muted', { text: value })
export const setup = () => btn('模型设置', () => go('settings', { panel: 'api-ai' }), 'settings', '.rd-light')
export const busy = label => h('div.rd-busy', { role: 'status' }, h('i'), label)
export const problem = (err, retry) => h('div.rd-empty', h('strong', err.message || String(err)), retry && btn('重试', retry, null, '.rd-solid'))
export const short = p => [p.venue || p.journal || (p.authors || [])[0], p.year].filter(Boolean).join(' · ')
export const letter = i => String.fromCharCode(65 + i)
export const tag = i => h('span.rd-letter', { 'data-color': i % 4 }, letter(i))
export const copy = async text => toast(await copyText(text) ? '已复制' : '复制失败，请手动选择文本')
export function save (name, text) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }))
  h('a', { href: url, download: name }).click()
  setTimeout(() => URL.revokeObjectURL(url), 1500)
}
export function modal (label, signal, cls = '') {
  const dialog = h('dialog.rd-dialog' + cls, { 'aria-label': label })
  const close = () => dialog.close()
  dialog.addEventListener('close', () => { dialog.remove(); signal.removeEventListener('abort', close) }, { once: true })
  signal.addEventListener('abort', close, { once: true })
  dialog.addEventListener('click', e => { if (e.target === dialog) close() })
  document.body.append(dialog)
  dialog.showModal()
  return dialog
}
const jobs = new Map()
export function job (key, start) {
  if (!jobs.has(key) && start) jobs.set(key, start().finally(() => jobs.delete(key)))
  return jobs.get(key)
}
export function heading (paper, actions) {
  return h('header.rd-title', h('div', h('div.rd-byline', short(paper) || '当前文献'),
    h('h2', { title: paper.title, text: paper.title })), actions)
}
