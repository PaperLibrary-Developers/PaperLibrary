import { h } from '../../util.mjs'
import { btn, tool } from './ui.mjs'

export function imageCanvas (ctx, canvas, picture, memory, step) {
  const controller = new AbortController()
  const signal = controller.signal
  const close = () => controller.abort()
  ctx.signal.addEventListener('abort', close, { once: true })
  let scale = memory.scale || 1
  let drag
  const zoom = btn('', () => resize(1), null, '.rd-percent', { title: '适应窗口' })
  function fit () {
    return Math.min((canvas.clientWidth - 24) / (picture.naturalWidth || 1),
      (canvas.clientHeight - 64) / (picture.naturalHeight || 1))
  }
  function paint () {
    zoom.textContent = Math.round(scale * 100) + '%'
    if (!picture.naturalWidth || !canvas.clientWidth) return
    const factor = fit() * scale
    canvas.style.paddingBottom = scale <= 1 ? '42px' : '0'
    picture.style.width = picture.naturalWidth * factor + 'px'
    picture.style.height = picture.naturalHeight * factor + 'px'
    picture.style.cursor = scale > 1 ? 'grab' : 'zoom-in'
  }
  function remember () {
    Object.assign(memory, { scale, left: canvas.scrollLeft, top: canvas.scrollTop })
    ctx.save()
  }
  function resize (value, e) {
    const old = picture.getBoundingClientRect()
    const box = canvas.getBoundingClientRect()
    const x = e?.clientX ?? box.left + box.width / 2
    const y = e?.clientY ?? box.top + box.height / 2
    const ratio = Math.max(0.1, Math.min(16, value)) / scale
    scale *= ratio
    paint()
    const current = picture.getBoundingClientRect()
    canvas.scrollLeft += current.left + (x - old.left) * ratio - x
    canvas.scrollTop += current.top + (y - old.top) * ratio - y
    remember()
  }
  const restore = () => {
    paint()
    canvas.scrollLeft = memory.left || 0
    canvas.scrollTop = memory.top || 0
  }
  const observer = new ResizeObserver(restore)
  observer.observe(canvas)
  signal.addEventListener('abort', () => { observer.disconnect(); ctx.signal.removeEventListener('abort', close) })
  picture.addEventListener('load', restore, { signal })
  restore()
  canvas.addEventListener('scroll', remember, { signal })
  canvas.addEventListener('wheel', e => {
    if (e.ctrlKey || !e.deltaY) return
    e.preventDefault()
    resize(scale * Math.exp(-Math.sign(e.deltaY) * .12), e)
  }, { signal, passive: false })
  canvas.addEventListener('dblclick', e => resize(scale > 1 ? 1 : 2, e), { signal })
  canvas.addEventListener('pointerdown', e => {
    if (e.button || scale <= 1) return
    drag = { x: e.clientX + canvas.scrollLeft, y: e.clientY + canvas.scrollTop }
    canvas.setPointerCapture(e.pointerId)
  }, { signal })
  canvas.addEventListener('pointermove', e => {
    if (!drag) return
    canvas.scrollLeft = drag.x - e.clientX
    canvas.scrollTop = drag.y - e.clientY
  }, { signal })
  canvas.addEventListener('lostpointercapture', () => { drag = null }, { signal })
  document.addEventListener('keydown', e => {
    if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || document.querySelector('dialog[open],.rd-pdf') ||
      e.target.closest('input, textarea, select, [role=separator], [contenteditable]')) return
    if (['ArrowLeft', 'ArrowRight'].includes(e.key)) { e.preventDefault(); step(e.key === 'ArrowRight' ? 1 : -1) }
  }, { signal })
  const controls = h('div.rd-line.rd-zoom', tool('缩小', () => resize(scale - .25), 'minus'), zoom,
    tool('放大', () => resize(scale + .25), 'plus'),
    btn('适宽', () => resize((canvas.clientWidth - 24) / picture.naturalWidth / fit()), null, '.rd-link'),
    btn('原始', () => resize(1 / fit()), null, '.rd-link'), tool('专注看图', ctx.focus, 'expand'))
  return { controls, close }
}
