import { h, toast } from '../../util.mjs'
import { api } from '../../api.mjs'
import { separator } from './layout.mjs'
import { editCrop } from './editor.mjs'
import { mount } from '../../pdfviewer.mjs'
import { annotationSession } from '../detail/attachments.mjs'
import { btn, tool, modal, busy, muted, problem } from './ui.mjs'

// The same original-PDF annotation queue is shared with the detail reader.
export function reader (parent, ctx) {
  const { signal, positions } = ctx
  let controller, viewer, panel, target, active, grip
  const readers = ctx.view.readers ||= {}
  const alongside = parent.matches('.rd-analysis,.rd-comparison')
  function close () {
    if (viewer?.ok && panel.isConnected) {
      positions[active.id] = viewer.getViewState()
      ctx.save()
    }
    if (panel && !signal.aborted) { delete readers[ctx.mode]; ctx.save() }
    controller?.abort()
    panel?.remove()
    grip?.remove()
    if (alongside) ctx.root.classList.remove('rd-proof')
    viewer = panel = controller = null
  }
  signal.addEventListener('abort', close, { once: true })
  async function open (paper, location, recrop = null) {
    if (signal.aborted) return
    target = location || positions[paper.id]
    if (panel && active.id === paper.id && !recrop) {
      if (target) viewer?.goToSource?.(target)
      return
    }
    close()
    active = paper
    controller = new AbortController()
    const scope = controller.signal
    const host = h('div.rd-pdf-host', busy('正在打开原文'))
    const select = btn('框选提问', () => viewer?.startRegionSelect(), 'crop', '.rd-light', { disabled: true })
    const crop = btn(recrop ? '重新框选' : '框选存图', () => viewer?.startRegionSelect('crop'), 'save', '.rd-light', { disabled: true })
    panel = h('section.rd-pdf',
      h('div.rd-line.rd-pdf-head', btn('返回', close, 'back'), h('strong', { text: paper.title, title: paper.title }), crop, select),
      host)
    if (alongside) {
      const grid = parent.parentElement
      const settings = ctx.state.layouts[ctx.root.dataset.mode]
      const width = () => Math.max(330, Math.min(grid.clientWidth - 380, settings.proof || grid.clientWidth * .52))
      function resize () { grid.style.setProperty('--pdf-width', width() + 'px') }
      grip = separator('原文宽度', width, n => {
        settings.proof = Math.max(330, Math.min(grid.clientWidth - 380, n))
        resize()
        ctx.save()
      }, () => { delete settings.proof; resize(); ctx.save() })
      grip.classList.add('rd-proof-grip')
      ctx.root.classList.remove('rd-focus', 'rd-open')
      ctx.root.classList.add('rd-proof')
      grid.prepend(panel, grip)
      resize()
      window.addEventListener('resize', resize, { signal: scope })
    } else parent.append(panel)
    const session = annotationSession(paper, () => scope.aborted, toast)
    const annotations = await session.loadPdfAnnotations({ file: '' }, scope)
    if (scope.aborted) return
    host.replaceChildren()
    let ready = false
    function start () {
      if (scope.aborted || !ready || !viewer) return
      select.disabled = crop.disabled = false
      if (target && !('preset' in target)) viewer.goToSource(target)
      if (recrop) viewer.startRegionSelect('crop')
    }
    const result = await mount(host, {
      url: api.pdfUrl(paper.id), title: paper.title, signal: scope, initialView: target,
      annotations: annotations.items,
      onAnnotationsChange: items => { if (!scope.aborted) session.savePdfAnnotations(annotations.state, items) },
      onRegionSelected: (url, info) => info.rect
        ? editCrop(ctx, paper, scope, url, { page: info.page, rect: info.rect }, recrop)
        : regionQuestion(paper, url, info.page, scope),
      onPagesReady: () => {
        ready = true
        start()
      }
    })
    if (scope.aborted) return
    if (!result.ok) { host.replaceChildren(problem(new Error(result.reason || '原文不可用'))); return }
    viewer = result
    if (!recrop) { readers[ctx.mode] = paper.id; ctx.save() }
    start()
    const checkpoint = () => {
      positions[paper.id] = result.getViewState()
      ctx.save()
    }
    signal.addEventListener('snapshot', checkpoint, { signal: scope })
    window.addEventListener('pagehide', checkpoint, { signal: scope })
  }
  function restore () {
    const paper = ctx.papers.find(p => p.id === readers[ctx.mode])
    if (paper?.pdfExists) open(paper)
  }
  return { open, close, restore }
}

function regionQuestion (paper, url, page, signal) {
  const panel = modal('框选提问', signal, '.rd-region')
  const input = h('textarea', { rows: 2, placeholder: '想知道这处细节说明了什么？' })
  const status = muted('发送后将使用当前模型，回答保存到本篇的对话记录。')
  const send = btn('发送选区', async () => {
    send.disabled = true
    status.textContent = '正在解读选区…'
    try {
      let text = ''
      const result = await api.paperVisionStream(paper.id, { images: [url], label: 'PDF 第 ' + page + ' 页',
        question: input.value.trim() || '请解释框选内容，区分可见现象和推断。' },
      { onDelta: s => { text += s; status.textContent = text } })
      status.textContent = result || text || '模型没有返回文本。'
    } catch (err) { status.textContent = err.message; send.disabled = false }
  }, 'deep', '.rd-solid')
  panel.append(h('div.rd-modal-content', h('div.rd-line', h('h2', '框选提问 · 第 ' + page + ' 页'),
    tool('关闭', () => panel.close(), 'close')), h('img', { src: url, alt: '选区预览' }), input, status, send))
  input.focus()
}
