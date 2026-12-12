import { h } from '../../util.mjs'
import { imageUrl, label } from './editor.mjs'
import { api } from '../../api.mjs'
import { btn, tool, modal, job, muted } from './ui.mjs'

export const money = n => '¥' + n.toFixed(4)
export const readingKey = (id, data) => 'fig:' + id + ':' + data.revision
export const requestReading = (id, figure, data) => job(readingKey(id, data),
  () => api.readFigure(id, figure.id, data.revision, { target: data.target }))

// Confirmed queues outlive the view. No queued work is created by the preview.
const batches = new Map()
const updates = new EventTarget()

export function watchBatch (ctx, button, refresh) {
  function paint ({ detail } = {}) {
    const running = batches.get(ctx.paper.id)
    button.textContent = running ? '停止批量 · ' + running.done + '/' + running.total : '批量解读'
    if (detail?.id === ctx.paper.id) refresh(detail.figureId, detail.status)
  }
  updates.addEventListener('progress', paint, { signal: ctx.signal })
  paint()
}

export function batch (ctx, items, name) {
  const { paper, signal } = ctx
  const current = batches.get(paper.id)
  if (current) { current.stop(); return }
  const dialog = modal('批量解读', signal)
  const status = muted('选择图片后先核对用量。已解读的图片会自动跳过。')
  const list = h('div.rd-batch')
  const entries = items.filter(f => f.hasImage).map(f => {
    const box = h('input', { type: 'checkbox', 'aria-label': name(f), onchange: reset })
    const note = muted('')
    list.append(h('label', box, h('img', { src: imageUrl(f), loading: 'lazy', alt: '' }),
      h('div', h('strong', { title: f.caption, text: f.location?.name || f.caption || label(f) }), note)))
    return { f, box, note }
  })
  const all = btn('全选', () => {
    const checked = !entries.every(e => e.box.checked)
    entries.forEach(e => { e.box.checked = checked })
    reset()
  }, null, '.rd-link')
  const action = btn('核对用量', () => queue.length ? start() : review(), 'deep', '.rd-solid')
  let background = false
  const hide = btn('后台继续', () => { background = true; dialog.close() }, null, '.rd-link', { hidden: true })
  const close = btn('关闭', () => dialog.close())
  dialog.append(h('div.rd-modal-content',
    h('div.rd-line', h('h2', '批量解读'), all, tool('关闭窗口', () => dialog.close(), 'close')),
    list, status, h('div.rd-line', close, hide, action)))
  let queue = []
  const active = () => dialog.open && !signal.aborted
  function reset () {
    queue = []
    action.textContent = '核对用量'
    action.disabled = !entries.some(e => e.box.checked)
    all.textContent = entries.every(e => e.box.checked) ? '取消全选' : '全选'
    status.textContent = '已选 ' + entries.filter(e => e.box.checked).length + ' 张 · 先核对用量，已保存的解读自动跳过。'
    for (const e of entries) e.note.textContent = ''
  }
  function lock (value) {
    for (const e of entries) e.box.disabled = value
    action.disabled = all.disabled = value
  }
  async function review () {
    lock(true)
    status.textContent = '正在本地匹配正文并核对缓存…'
    const revisions = new Set()
    for (const e of entries.filter(e => e.box.checked)) {
      if (!active()) return
      try {
        const data = await api.figureReading(paper.id, e.f.id, signal)
        if (data.reading || revisions.has(data.revision)) e.note.textContent = data.reading ? '已保存 · 跳过' : '相同图片和图注 · 跳过'
        else if (!data.ready) e.note.textContent = data.reason
        else {
          revisions.add(data.revision)
          queue.push({ ...e, data })
          e.note.textContent = data.model + ' · ' + data.evidence.length + ' 条原句'
        }
      } catch (err) { e.note.textContent = err.message }
    }
    lock(false)
    action.disabled = !queue.length
    if (!queue.length) { status.textContent = '没有需要发送的图片，请查看各图状态。'; return }
    const prices = queue.map(e => e.data.estimate.peakCny)
    const estimate = prices.every(Number.isFinite)
      ? '按高峰价和输出上限粗估 ' + money(prices.reduce((a, b) => a + b, 0)) + '，以账单为准。'
      : '价格请以模型服务商为准。'
    status.textContent = '逐张发送图片、标题、图注及相关原句，最多 ' + queue.length + ' 次调用。' + estimate
    action.textContent = '开始解读 ' + queue.length + ' 张'
  }
  async function start () {
    lock(true)
    const task = { done: 0, total: queue.length, stop () {
      if (batches.get(paper.id) === task) {
        batches.delete(paper.id)
        updates.dispatchEvent(new Event('progress'))
      }
    } }
    batches.set(paper.id, task)
    const notify = (figureId, status) => updates.dispatchEvent(new CustomEvent('progress',
      { detail: { id: paper.id, figureId, status } }))
    const cancelled = () => !dialog.open && !background && !signal.aborted
    dialog.addEventListener('close', () => { if (cancelled()) task.stop() }, { once: true })
    close.textContent = '停止后续解读'
    action.hidden = true
    hide.hidden = false
    try {
      for (const e of queue) {
        if (cancelled() || batches.get(paper.id) !== task) break
        status.textContent = '正在解读 ' + (task.done + 1) + ' / ' + queue.length + ' · 关闭窗口会停止后续发送。'
        e.note.textContent = '正在解读…'
        try {
          notify(e.f.id, 'pending')
          await requestReading(paper.id, e.f, e.data)
          e.note.textContent = '已保存'
          task.done++
          notify(e.f.id, 'saved')
        } catch (err) {
          notify(e.f.id, 'failed')
          e.note.textContent = err.message
          break
        }
      }
    } finally { task.stop() }
    const done = task.done
    action.hidden = false
    hide.hidden = true
    close.textContent = '完成'
    status.textContent = '已保存 ' + done + ' / ' + queue.length + ' 张。' +
      (done < queue.length ? '遇到错误已停止，重新核对后可继续。' : '')
    queue = []
    action.textContent = '重新核对'
    lock(false)
  }
  reset()
}
