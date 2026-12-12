import { h } from '../../util.mjs'
import { tool } from './ui.mjs'

export function separator (name, read, write, reset, direction = 1) {
  const el = h('div.rd-handle', { role: 'separator', 'aria-label': name, tabindex: 0,
    'aria-orientation': 'vertical', title: name + ' · 拖动调整，双击复位' })
  let start
  function sync () { el.setAttribute('aria-valuenow', String(Math.round(read()))) }
  el.onpointerdown = e => {
    if (e.button !== 0) return
    e.preventDefault()
    start = { x: e.clientX, width: read() }
    el.setPointerCapture(e.pointerId)
    el.classList.add('dragging')
  }
  el.onpointermove = e => {
    if (!start) return
    write(start.width + direction * (e.clientX - start.x))
    sync()
  }
  el.onlostpointercapture = () => { start = null; el.classList.remove('dragging') }
  el.ondblclick = () => { reset(); sync() }
  el.onkeydown = e => {
    if (!['ArrowLeft', 'ArrowRight', 'Home'].includes(e.key)) return
    e.preventDefault()
    if (e.key === 'Home') reset()
    else write(read() + direction * (e.key === 'ArrowRight' ? 16 : -16))
    sync()
  }
  requestAnimationFrame(sync)
  return el
}

export function layout (root, sidebar, body, save, signal) {
  let prefs
  const split = sidebar.parentElement
  const left = tool('展开或收起目录', () => {
    if (innerWidth <= 1000) return root.classList.toggle('rd-open')
    prefs.fold = !prefs.fold
    paint()
  }, 'sidebar')
  const right = tool('展开或收起辅助栏', () => {
    prefs.hide = !prefs.hide
    paint()
  }, 'sidebar', '.rd-right-toggle')
  const focus = tool('专注模式', () => root.classList.toggle('rd-focus'), 'expand')
  function paint () {
    root.classList.toggle('rd-fold', !!prefs.fold)
    body.classList.toggle('rd-focused', !!prefs.hide)
    split.style.setProperty('--rail', (prefs.left || 220) + 'px')
    body.style.setProperty('--inspector', (prefs.right || 380) + 'px')
    save()
  }
  function handle (side, label, target, min, max, sign) {
    const el = separator(label, () => target()?.offsetWidth || min, n => {
      prefs[side] = Math.round(Math.max(min, Math.min(max(), n)))
      paint()
    }, () => { delete prefs[side]; paint() }, sign)
    el.classList.add('rd-' + side)
    return el
  }
  split.append(handle('left', '目录宽度', () => sidebar, 184, () => Math.min(390, innerWidth * .27), 1))
  const rightGrip = handle('right', '辅助栏宽度', () => body.querySelector('.rd-inspect'), 286,
    () => Math.min(760, body.clientWidth - 440), -1)
  window.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !document.querySelector('dialog[open]')) root.classList.remove('rd-focus', 'rd-open')
  }, { signal })
  return { left, right, focus, apply (tab, config, empty) {
    prefs = config
    root.dataset.mode = tab
    root.classList.remove('rd-focus')
    focus.hidden = empty
    left.hidden = empty || tab === 'compare'
    right.hidden = empty || tab === 'compare'
    if (!right.hidden) body.append(rightGrip)
    paint()
  } }
}
