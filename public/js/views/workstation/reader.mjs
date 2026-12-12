import { h, toast } from '../../util.mjs'
import { api } from '../../api.mjs'
import { separator } from './layout.mjs'
import { editCrop } from './editor.mjs'
import { mount } from '../../pdfviewer.mjs'
import { annotationSession } from '../detail/attachments.mjs'
import { btn, tool, modal, busy, muted, problem } from './ui.mjs'

// Keep the pane alive when changing PDFs, with a separate viewer and annotation queue per language.
export function reader (parent, ctx) {
  const { signal, positions } = ctx
  let controller, viewer, panel, target, active, grip, language, navigate
  const readers = ctx.view.readers ||= {}
  const alongside = parent.matches('.rd-analysis,.rd-comparison')
  function close () {
    if (viewer?.ok && panel.isConnected) {
      positions[active.id] = { ...viewer.getViewState(), language }
      ctx.save()
    }
    if (panel && !signal.aborted) { delete readers[ctx.mode]; ctx.save() }
    controller?.abort()
    panel?.remove()
    grip?.remove()
    if (alongside) ctx.root.classList.remove('rd-proof')
    viewer = panel = controller = navigate = null
  }
  signal.addEventListener('abort', close, { once: true })
  async function open (paper, location, recrop = null, restoreLanguage = false) {
    if (signal.aborted) return
    target = location || positions[paper.id]
    if (panel && active.id === paper.id && !recrop && language === 'orig') {
      if (target) viewer?.goToSource?.(target)
      return
    }
    close()
    active = paper
    language = 'orig'
    controller = new AbortController()
    const scope = controller.signal
    let pending, ready = false, switching = false
    const host = h('div.rd-pdf-host', busy('正在打开原文'))
    const select = btn('框选提问', () => viewer?.startRegionSelect(), 'crop', '.rd-light', { disabled: true })
    const crop = btn(recrop ? '重新框选' : '框选存图', () => viewer?.startRegionSelect('crop'), 'save', '.rd-light', { disabled: true })
    const detail = btn('前往详情', () => ctx.openDetail(paper.id, viewer?.getViewState()?.page || pending?.page || target?.page), 'book', '.rd-link')
    const original = h('button.pdf-lang-btn', { type: 'button', 'aria-pressed': 'true', onclick: () => switchTo('orig') }, '原文')
    const translated = h('button.pdf-lang-btn', { type: 'button', 'aria-pressed': 'false', 'aria-disabled': 'true',
      onclick: () => switchTo('trans') }, '翻译')
    const languages = h('div.pdf-lang-switch', { role: 'group', 'aria-label': '原文 / 翻译' }, original, translated)
    const answerButton = btn('选区回答', () => showAnswer(paper.id, scope), null, '.rd-link', { hidden: !answers.has(paper.id) })
    panel = h('section.rd-pdf',
      h('div.rd-line.rd-pdf-head', btn('返回', close, 'back'), languages, h('strong', { text: paper.title, title: paper.title }),
        detail, answerButton, crop, select), host)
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
    let version, translation, timer, checking
    // 切图复用当前阅读器。切换语言或加载 PDF 期间只保留最后一次定位。
    function jump (loc) {
      if (!Number.isInteger(loc.page) || loc.page < 1 || loc.page > viewer.getPageCount()) {
        viewer.clearSourceMarker()
        toast('未找到对应的 PDF 位置，已保留当前页。', 'warn')
        return
      }
      viewer.goToSource(loc)
    }
    navigate = loc => {
      if (scope.aborted) return
      if (recrop) {
        viewer?.cancelRegionSelect()
        recrop = null
        crop.lastChild.textContent = '框选存图'
      }
      const destination = loc || {}
      if (ready && viewer) {
        jump(destination)
        if (!switching) return
      }
      pending = destination
    }
    const hint = '暂无可用译文，请到文献详情页点击「全文翻译」。'
    function checkTranslation () {
      if (checking) return checking
      clearTimeout(timer)
      checking = api.translationStatus(paper.id, scope).then(res => {
        if (scope.aborted) return
        translation = res.translation
        if (translation?.state === 'running') timer = setTimeout(checkTranslation, 3000)
      }).catch(() => { translation = null }).finally(() => {
        checking = null
        if (scope.aborted) return
        translated.setAttribute('aria-disabled', String(!translation?.exists))
        translated.title = translation?.exists ? '查看已生成的译文' : translation?.state === 'running' ? '全文翻译进行中' : hint
      })
      return checking
    }
    scope.addEventListener('abort', () => { clearTimeout(timer); version?.abort() }, { once: true })
    const checkpoint = () => {
      if (!viewer?.ok || scope.aborted) return
      positions[paper.id] = { ...viewer.getViewState(), language }
      ctx.save()
    }
    signal.addEventListener('snapshot', checkpoint, { signal: scope })
    window.addEventListener('pagehide', checkpoint, { signal: scope })

    async function switchTo (next) {
      if (next === language || switching) return
      if (next === 'trans') {
        switching = true
        try { await checkTranslation() } finally { switching = false }
        if (scope.aborted || language === next) return
        if (!translation?.exists) {
          if (viewer?.ok && ready) pending = null
          toast(translation?.state === 'running' ? '全文翻译进行中，请稍后再试。' : hint, 'warn')
          return
        }
      }
      target = viewer?.getViewState() || target
      await display(next)
    }
    async function display (lang) {
      if (scope.aborted) return
      version?.abort()
      version = new AbortController()
      const viewSignal = version.signal
      viewer = null
      ready = false
      language = lang
      const trans = lang === 'trans'
      original.setAttribute('aria-pressed', String(!trans))
      translated.setAttribute('aria-pressed', String(trans))
      select.disabled = crop.disabled = true
      crop.hidden = trans
      host.replaceChildren(busy(trans ? '正在打开译文' : '正在打开原文'))
      const session = annotationSession(paper, () => viewSignal.aborted, toast)
      const annotations = await session.loadPdfAnnotations({ file: '', lang }, viewSignal)
      if (viewSignal.aborted) return
      host.replaceChildren()
      function start () {
        if (viewSignal.aborted || !ready || !viewer) return
        select.disabled = false
        crop.disabled = trans
        if (pending) jump(pending)
        else if (!trans && target && !('preset' in target)) viewer.goToSource(target)
        pending = null
        if (recrop && !trans) viewer.startRegionSelect('crop')
      }
      const rev = translation?.outputRevision
      const result = await mount(host, {
        url: trans ? api.translationUrl(paper.id) + (rev ? '?v=' + encodeURIComponent(rev) : '') : api.pdfUrl(paper.id),
        title: paper.title + (trans ? '（译文）' : ''), signal: viewSignal, initialView: target,
        annotations: annotations.items,
        onAnnotationsChange: items => { if (!viewSignal.aborted) session.savePdfAnnotations(annotations.state, items) },
        onRegionSelected: (url, info) => {
          if (viewSignal.aborted) return
          if (info.rect && !trans) editCrop(ctx, paper, viewSignal, url, { page: info.page, rect: info.rect }, recrop)
          else regionQuestion(paper, url, info.page, viewSignal, trans, answerButton)
        },
        onPagesReady: () => { if (!viewSignal.aborted) { ready = true; start() } }
      })
      if (viewSignal.aborted) return
      if (!result.ok) {
        if (trans) {
          toast('译文不可用，已切回原文。请在文献详情页检查译文。', 'warn')
          checkTranslation()
          return display('orig')
        }
        host.replaceChildren(problem(new Error(result.reason || '原文不可用')))
        return
      }
      viewer = result
      if (!recrop) { readers[ctx.mode] = paper.id; ctx.save() }
      start()
    }
    const status = checkTranslation()
    if (restoreLanguage && target?.language === 'trans') {
      await status
      if (scope.aborted || version) return
      if (translation?.exists) return display('trans')
    }
    return display('orig')
  }
  function restore () {
    const paper = ctx.papers.find(p => p.id === readers[ctx.mode])
    if (paper?.pdfExists) open(paper, positions[paper.id], null, true)
  }
  return { open, close, restore, get navigate () { return navigate } }
}

// Only retain the most recent text per paper for this app session. No image
// data is kept in the cache. The server persists completed messages in chat.
const answers = new Map()
function watch (panel, status, answer) {
  const paint = () => { status.textContent = answer.text || '正在解读选区…' }
  paint()
  answer.changes.addEventListener('change', paint)
  panel.addEventListener('close', () => answer.changes.removeEventListener('change', paint), { once: true })
}
function showAnswer (id, signal) {
  const answer = answers.get(id)
  if (!answer) return
  const panel = modal('选区回答', signal, '.rd-region')
  const status = muted('')
  panel.append(h('div.rd-modal-content', h('div.rd-line', h('h2', answer.label),
    tool('关闭', () => panel.close(), 'close')), h('strong', answer.question), status))
  watch(panel, status, answer)
}
function regionQuestion (paper, url, page, signal, trans, answerButton) {
  const panel = modal('框选提问', signal, '.rd-region')
  const input = h('textarea', { rows: 2, placeholder: '想知道这处细节说明了什么？' })
  const status = muted('发送后将使用当前模型，回答保存到本篇的对话记录。')
  const send = btn('发送选区', async () => {
    if (answers.get(paper.id)?.pending) {
      toast('上一个选区还在解读中，可通过「选区回答」查看。', 'warn')
      return
    }
    send.disabled = input.disabled = true
    const answer = { pending: true, changes: new EventTarget(), text: '',
      label: (trans ? '译文' : '原文') + ' PDF 第 ' + page + ' 页',
      question: input.value.trim() || '请解释框选内容，区分可见现象和推断。' }
    answers.delete(paper.id)
    answers.set(paper.id, answer)
    if (answers.size > 8) {
      const oldest = [...answers].find(([, task]) => !task.pending)
      if (oldest) answers.delete(oldest[0])
    }
    answerButton.hidden = false
    watch(panel, status, answer)
    try {
      const result = await api.paperVisionStream(paper.id, { images: [url], label: answer.label, question: answer.question },
        { onDelta: s => { answer.text += s; answer.changes.dispatchEvent(new Event('change')) } })
      answer.text = result || answer.text || '模型没有返回文本。'
    } catch (err) {
      answer.text = err.message
      send.disabled = input.disabled = false
    } finally {
      answer.pending = false
      answer.changes.dispatchEvent(new Event('change'))
    }
  }, 'deep', '.rd-solid')
  panel.append(h('div.rd-modal-content', h('div.rd-line', h('h2', '框选提问 · 第 ' + page + ' 页'),
    tool('关闭', () => panel.close(), 'close')), h('img', { src: url, alt: '选区预览' }), input, status, send))
  input.focus()
}
