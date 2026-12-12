/* 详情页子模块：PDF 阅读器多标签页（原文 + PDF 补充材料）、逐份批注读写与补充材料列表 */
import * as util from '../../util.mjs'
import { api } from '../../api.mjs'
import * as pdfviewer from '../../pdfviewer.mjs'
import { showRegionPreview } from '../../pdfviewer/translation-review.mjs'
import { refreshMeta, render } from '../../shell/app-api.mjs'
import {
  buildAnnotKey,
  clearAnnotDraft,
  mergeAnnotations,
  pendingAnnotationSaves,
  readAnnotDraft,
  writeAnnotDraft
} from './annot-draft.mjs'

const { h } = util

async function mountPdfViewer (host, options) {
  const { signal, url } = options
  const showIframe = reason => {
    if (signal.aborted) return null
    if (reason) console.warn('[pdf] 使用浏览器自带查看器：' + reason)
    host.classList.add('pdf-fallback')
    const page = options.initialView?.page
    host.replaceChildren(h('iframe.pdf-frame', {
      src: url + (page > 0 ? '#page=' + page + '&view=FitH' : '#view=FitH'),
      title: 'PDF 预览'
    }))
    signal.addEventListener('abort', () => host.replaceChildren(), { once: true })
    return null
  }
  try {
    const res = await pdfviewer.mount(host, options)
    return res.ok ? res : showIframe(res.reason)
  } catch (err) {
    return showIframe(err && err.message)
  }
}

export function annotationSession (paper, isStale, toast) {
  async function loadPdfAnnotations (tab, viewSignal) {
    /* tab.lang 只在原文标签页上有意义（'' 标签既能显示原文也能显示译文）；
       补充材料永远按原文存，所以一律传 'orig'。 */
    const file = tab.file
    const lang = tab.file ? 'orig' : (tab.lang || 'orig')
    const key = buildAnnotKey(paper.id, file, tab.addedAt, lang)
    await pendingAnnotationSaves.get(key)
    if (viewSignal.aborted) return null
    let items = []
    let loaded = false
    try {
      const res = await api.getAnnotations(paper.id, viewSignal, file, lang)
      items = Array.isArray(res && res.items) ? res.items : []
      loaded = true
    } catch (err) {
      // 草稿仍可读取。只有成功读到服务端列表后，才会静默补存草稿。
    }
    if (viewSignal.aborted) return null
    const draft = readAnnotDraft(key)
    const state = { file, lang, key, knownIds: items.map(item => item.id), removed: new Set(draft.removed), warned: false }
    if (draft.items.length || draft.removed.length) {
      items = mergeAnnotations(items, draft.items).filter(item => !state.removed.has(item.id))
      if (loaded) savePdfAnnotations(state, items, true)
    }
    return { state, items }
  }

  function savePdfAnnotations (state, items, silent = false) {
    const { key, file, lang } = state
    const list = Array.isArray(items) ? items : []
    const ids = list.map(item => item && item.id).filter(Boolean)
    const saving = (pendingAnnotationSaves.get(key) || Promise.resolve())
      .then(() => api.saveAnnotations(paper.id, list, file, lang))
      .then(() => {
        state.knownIds = ids
        state.removed.clear()
        state.warned = false
        clearAnnotDraft(key)
      })
      .catch(err => {
        for (const id of state.knownIds) if (!ids.includes(id)) state.removed.add(id)
        for (const id of ids) state.removed.delete(id)
        writeAnnotDraft(key, list, [...state.removed])
        if (isStale() || silent || state.warned) return
        state.warned = true
        toast('批注保存失败：' + err.message + '（已暂存在本机，下次打开会自动重试）', 'error')
      })
      .finally(() => {
        if (pendingAnnotationSaves.get(key) === saving) pendingAnnotationSaves.delete(key)
      })
    pendingAnnotationSaves.set(key, saving)
  }
  return { loadPdfAnnotations, savePdfAnnotations }
}

export function buildPdfAndAttachments ({
  paper, pdfOk, figureLocation, signal, isStale, toast, confirm, isReadingOriginal, syncHeight, onRegionSelected,
  onAttachmentsChange, loadAiSettings
}) {
  let activePdfViewer = null
  let pdfTabController = null

  const { loadPdfAnnotations, savePdfAnnotations } = annotationSession(paper, isStale, toast)

  /* ---------- PDF 面板与多标签页 ---------- */
  const uploadInput = h('input', {
    type: 'file',
    accept: 'application/pdf,.pdf',
    style: { display: 'none' },
    onchange: async ev => {
      const file = ev.target.files && ev.target.files[0]
      if (!file) return
      toast('正在上传 ' + file.name + ' …')
      try {
        const res = await api.uploadPdf(file, paper.id, () => {})
        await api.updatePaper(paper.id, { pdfFile: res.pdfFile })
        if (isStale()) return
        if (res.extract && res.extract.ok) {
          toast('PDF 已关联，并已提取正文 ' + res.extract.chars + ' 字')
        } else if (res.extract && res.extract.ok === false) {
          toast('PDF 已关联，但正文提取失败：' + res.extract.error, 'warn')
        } else {
          toast('PDF 已关联')
        }
        await refreshMeta()
        if (!isStale()) render()
      } catch (err) {
        toast(err.message, 'error')
      }
    }
  })

  const pdfTabs = new Map([['', { file: '', title: 'PDF', url: pdfOk ? api.pdfUrl(paper.id) : '' }]])
  let translationMode = 'orig'
  let translationInfo = { state: 'idle', exists: false }
  let translationPoll = null
  let translationAction = false
  let translationRevision = 0
  let regionVersion = 0
  let regionBusy = false
  let regionPoll = null
  let regionDraft = null
  let regionPanel = null
  let activePdfTab = ''
  let pdfMount = null
  const pdfTabBar = h('div.pdf-doc-tabs', { role: 'tablist', 'aria-label': 'PDF 文档' })
  const pdfBody = h('div', { id: 'pdf-document-panel', role: 'tabpanel' })
  /* 翻译按钮的主体在运行时会变成「取消翻译 · 阶段说明」两段：
     左边是动作（取消翻译），右边是实时进度（等待 MinerU 返回 / deepseek-flash 翻译中 3/12 /
     渲染回填中 / 正在保存译文），末尾一个转圈的小点，让「还在动」这件事一眼可见。
     以前只有一个「取消翻译 0」，用户看不出到底卡在哪一步、还要不要等。 */
  const translateLabel = h('span.translate-label', '翻译')
  const translateSpinner = h('span.translate-spinner', { 'aria-hidden': 'true' }, h('span'), h('span'), h('span'))
  const translateBtn = h('button.btn.sm.split-main', {
    type: 'button',
    title: '把原文就地翻译成中文并保留原版式，可随时切回原文',
    onclick: () => { setTranslateMenu(false); toggleTranslation() }
  }, translateLabel)
  /* 「全文翻译 ⋮」：和按钮是同一个胶囊（边框、圆角都画在 .translate-split 上），
     主体=全文翻译 / 全文重译，右侧 ⋮ 展开推理与重新解析选项。 */
  const reasoningTip = h('span.reasoning-tip', { role: 'tooltip', id: 'translate-reasoning-tip' },
    '请确认选用模型', h('b', '支持推理'), '；', h('br'), '开启后翻译效果更好但更昂贵')
  const reasoningWarn = h('span.reasoning-warn', { 'aria-hidden': 'true' }, h('span.reasoning-bang'))
  const reasoningItem = h('button.more-item.translate-reasoning', {
    type: 'button',
    role: 'menuitemcheckbox',
    'aria-checked': 'false',
    'aria-describedby': 'translate-reasoning-tip',
    onclick: () => toggleReasoning()
  },
  h('span.translate-reasoning-label.reasoning-label', '开启推理'),
  reasoningWarn,
  h('span.reasoning-tick', { 'aria-hidden': 'true' }, '✓'))
  const reparseItem = h('button.more-item.translate-reparse', {
    type: 'button',
    role: 'menuitem',
    title: '忽略缓存，重新上传原文 PDF 到 MinerU 后全文翻译',
    onclick: () => { setTranslateMenu(false); toggleTranslation({ reparse: true }) }
  }, '重新解析并翻译')
  const translateMenu = h('div.more-menu.translate-menu', {
    id: 'translate-menu', role: 'menu', 'aria-label': '翻译选项', hidden: ''
  }, reasoningItem, reasoningTip, reparseItem)
  const translateCaret = h('button.split-caret.translate-caret', {
    type: 'button',
    'aria-haspopup': 'menu',
    'aria-expanded': 'false',
    'aria-controls': 'translate-menu',
    title: '翻译选项：推理与重新解析',
    'aria-label': '翻译选项',
    onclick: ev => { ev.stopPropagation(); setTranslateMenu(translateMenu.hidden) },
    onkeydown: ev => {
      if (ev.key === 'ArrowDown') { ev.preventDefault(); setTranslateMenu(true) }
    }
  }, '⋮')
  const translateSplit = h('div.split.translate-split', translateBtn, translateCaret, translateMenu)
  let reasoningOn = false
  /* 当前模型能不能推理（模型页里给它开了推理档位）+ 它记住的档位名。
     翻译开关只是「这次翻译要不要推理」，档位始终用模型自己的那一档。 */
  let reasonReady = true
  let reasoningLevel = ''
  let reasoningBusy = false
  /* 已提示过的降档上限：后端每轮都会带 throttledLimit，只在数值变化时弹一次 toast */
  let lastThrottled = 0
  let translateOutside = null
  /* 原文 / 翻译开关不再单独占一个位置：它被渲染进「PDF」标签内部（见 paintPdfTabs），
     这样面板头只剩「标签条 + 动作组」两组，宽度变化时不会再出现两组各自 margin-left:auto
     把开关挤到中间的错位。 */
  const langSwitch = h('div.pdf-lang-switch', { role: 'group', 'aria-label': '原文 / 翻译', hidden: '' },
    h('button.pdf-lang-btn', { type: 'button', 'data-mode': 'orig', 'aria-pressed': 'true', onclick: () => switchLang('orig') }, '原文'),
    h('button.pdf-lang-btn', { type: 'button', 'data-mode': 'trans', 'aria-pressed': 'false', onclick: () => switchLang('trans') }, '翻译')
  )
  const originalPdfActions = h('div.pdf-head-actions',
    pdfOk ? translateSplit : null,
    paper.pdfFile && !paper.endnote ? h('button.btn.sm', { type: 'button', onclick: () => uploadInput.click() }, '更换文件') : null,
    paper.pdfFile && !paper.endnote ? h('button.btn.sm.danger', {
      type: 'button',
      onclick: async () => {
        const ok = await confirm({
          title: '取消关联这个 PDF？',
          body: '只会取消关联并删除副本，不会影响你磁盘上其他位置的原始文件。',
          okText: '取消关联',
          danger: true
        })
        if (!ok) return
        try {
          await api.updatePaper(paper.id, { pdfFile: '' })
          if (isStale()) return
          toast('已取消关联')
          render()
        } catch (err) { toast(err.message, 'error') }
      }
    }, '取消关联') : null
  )
  const originalEmpty = paper.endnote ? h('div.pdf-empty',
    h('div', { text: paper.endnote.pdfName ? '找不到 EndNote 附件：' + paper.endnote.pdfName : 'EndNote 题录尚未附上 PDF。' }),
    h('div.hint', '在 EndNote 中确认附件位置后，回到设置同步该库。')) : h('div.pdf-empty',
    h('div', { text: paper.pdfFile ? '关联的 PDF 文件不见了：' + paper.pdfFile : '这条文献还没有关联 PDF。' }),
    h('div', { style: { fontSize: '13px', color: 'var(--faint)', maxWidth: '560px' } },
      '上传后文件会复制到数据目录的 papers/ 文件夹，之后无论原文件挪到哪里都能继续打开。也可以在编辑页填写「PDF 文件名」来关联 papers/ 目录里已有的文件。'),
    h('button.btn.primary', { type: 'button', onclick: () => uploadInput.click() }, '选择 PDF 文件上传')
  )
  const previousMessage = h('span')
  const previousDownload = h('a', { download: 'previous-translation.pdf' }, '下载旧译文')
  const previousNotice = h('div.hint', { role: 'status', hidden: '' }, previousMessage, ' ', previousDownload)
  const pdfPanel = h('section.panel', { id: 'pdf-panel' },
    h('div.panel-head.pdf-head', pdfTabBar, originalPdfActions), previousNotice, uploadInput, pdfBody
  )

  /* ---------- 原文 / 译文切换（保留原版式的原位翻译） ---------- */
  /* 运行中按钮上那句话：按后端 stage 翻成人话，尾部带一个转圈的点。
     阶段含义（与 domain/translate.py 的 _write_state 一一对应）：
       queued    → 排队
       parse     → 等待 MinerU 返回 / 本地 PyMuPDF 分析
       translate → <模型名> 翻译中 x/n
       render    → 渲染回填中 x/n 页
       publish   → 正在保存译文（抽复核帧、替换文件，这步之前没有提示，看起来像卡死）
       cancelling→ 正在取消 */
  function translationPhaseText () {
    const info = translationInfo
    if (info.retryBlock) return '重译写回中'
    const stage = String(info.stage || '')
    const progress = info.progress || 0
    const total = info.total || 0
    if (stage === 'cancelling') return '正在取消'
    if (stage === 'parse') {
      if (info.mineruCacheHit) return '使用已保存的 MinerU 版面'
      return info.layoutEngine === 'mineru' ? '等待 MinerU 返回结果' : '本地 PyMuPDF 分析中'
    }
    if (stage === 'translate') {
      const model = info.modelName || '模型'
      return total ? model + ' 翻译中 ' + progress + '/' + total : model + ' 翻译中'
    }
    if (stage === 'render') {
      const pages = info.pages || 0
      const done = info.pagesDone || 0
      return pages ? '渲染回填中 ' + done + '/' + pages + ' 页' : '渲染回填中'
    }
    if (stage === 'publish') return '正在保存译文'
    if (stage === 'queued') return '排队中'
    // 刚点下去、状态还没回来：给个不误导的说法
    return total ? '翻译中 ' + progress + '/' + total : '翻译中'
  }

  function uncoveredCaptionMessage (state) {
    if (!state.uncoveredCaptions) return ''
    const pages = state.uncoveredCaptionPages || []
    const locations = pages.length ? '（第 ' + pages.join('、') + ' 页）' : ''
    return state.uncoveredCaptions + ' 个图注块未进入翻译' + locations
  }

  function concentrationReviewMessage (state) {
    const review = state.concentrationReview || {}
    const reasons = [
      ['source_concentration_conflict', 'PDF 文字层与识别结果的浓度不一致'],
      ['concentration_mismatch', '译文未能保留原文浓度数值或单位']
    ]
    return reasons.flatMap(([key, message]) => Array.isArray(review[key]) && review[key].length
      ? ['第 ' + review[key].join('、') + ' 页：' + message + '，已保留相关原文']
      : []).join('；')
  }

  function paintLangSwitch () {
    const hasTrans = !!translationInfo.exists
    previousNotice.hidden = !translationInfo.previousUrl
    previousMessage.textContent = translationInfo.outputWarning || ''
    if (translationInfo.previousUrl) previousDownload.href = translationInfo.previousUrl
    else previousDownload.removeAttribute('href')
    const translating = translationInfo.state === 'running'
    // 开关已经是「PDF」标签的一部分，标签在不在当前页都保留位置，只靠样式表达非活动态，
    // 避免切到 SI 标签页时标签条宽度跳变。翻译能力本身仍只在有 PDF 时可用。
    langSwitch.hidden = !pdfOk
    for (const btn of langSwitch.querySelectorAll('.pdf-lang-btn')) {
      const on = btn.dataset.mode === translationMode
      btn.setAttribute('aria-pressed', String(on))
      btn.disabled = btn.dataset.mode === 'trans' && !hasTrans
    }
    translateBtn.disabled = translationAction
    reparseItem.disabled = translationAction || translating
    translateBtn.classList.toggle('is-running', translating)
    if (translating) {
      translateLabel.textContent = '取消翻译'
      const phase = translationPhaseText()
      translateBtn.replaceChildren(
        translateLabel,
        h('span.translate-phase', { title: phase }, phase),
        translateSpinner
      )
      // 读屏：状态每隔几秒变一次，用 aria-live 播报会让辅助技术很吵，这里只在 title 里给全
      translateBtn.setAttribute('aria-label', '取消翻译（' + phase + '）')
    } else {
      translateLabel.textContent = translationInfo.previousUrl ? '按当前原文重译' : (hasTrans ? '全文重译' : '全文翻译')
      translateBtn.replaceChildren(translateLabel)
      translateBtn.removeAttribute('aria-label')
    }
    translateBtn.title = translating
      ? '正在翻译：点一下取消（已经花掉的模型调用不会退回）'
      : (translationInfo.state === 'failed' && translationInfo.error
          ? '上次失败：' + translationInfo.error
          : [concentrationReviewMessage(translationInfo), uncoveredCaptionMessage(translationInfo)].filter(Boolean).join('；') ||
            '把原文就地翻译成中文并保留原版式，可随时切回原文')
  }

  /* 配置没配好时不再在按钮旁边挂红字：只在真正点下去的时候拦一次，用右下角 toast 说明原因。
     返回 { reason, warning }：reason=大模型不可用（硬拦截），warning=MinerU 缺失（只降级提示）。 */
  async function translationPreflight () {
    let preflight = translationInfo.preflight
    if (!preflight) {
      // 页面刚打开、状态还没拉回来：补拉一次，别因为没数据就放行
      try {
        const { translation } = await api.translationStatus(paper.id, signal)
        preflight = translation && translation.preflight
      } catch (err) {
        return { reason: '', warning: '' }   // 状态都拉不到就交给后端判断，不在这里误拦
      }
    }
    if (!preflight) return { reason: '', warning: '' }
    return {
      reason: preflight.ok === false ? String(preflight.reason || '还没有配置好翻译所需的服务') : '',
      warning: String(preflight.warning || '')
    }
  }

  /* ---------- 「开启推理」：翻译选项菜单 ---------- */
  function paintReasoning () {
    reasoningItem.setAttribute('aria-checked', reasoningOn ? 'true' : 'false')
    reasoningItem.disabled = reasoningBusy
    // 模型没开推理时，把档位说清楚：勾了也只会在启动时被拒绝，不如直接标出来
    const levelHint = reasoningLevel ? '（' + reasoningLevel + ' 档）' : ''
    const label = reasoningItem.querySelector('.reasoning-label')
    if (label) {
      label.textContent = reasonReady
        ? '开启推理' + levelHint
        : '开启推理（当前模型未启用）'
    }
    reasoningItem.title = reasonReady
      ? '这次翻译带上推理（用当前模型记住的' + (reasoningLevel || '默认') + '档）'
      : '当前模型没有启用推理：先到「设置 → 大模型」为它打开推理'
    reasoningItem.classList.toggle('is-unavailable', !reasonReady)
  }

  /* 提示只跟着红色叹号走：鼠标停在开关文字上不该把说明顶出来 */
  function showReasoningTip (on) {
    reasoningTip.classList.toggle('is-open', !!on)
  }

  reasoningWarn.addEventListener('mouseenter', () => showReasoningTip(true))
  reasoningWarn.addEventListener('mouseleave', () => showReasoningTip(false))

  function setTranslateMenu (open) {
    const next = !!open
    translateMenu.hidden = !next
    translateCaret.setAttribute('aria-expanded', next ? 'true' : 'false')
    translateSplit.classList.toggle('is-open', next)
    if (!next) showReasoningTip(false)
    if (translateOutside) {
      document.removeEventListener('click', translateOutside)
      document.removeEventListener('keydown', onTranslateEsc, true)
      translateOutside = null
    }
    if (!next) return
    translateOutside = ev => {
      if (!translateSplit.isConnected) { setTranslateMenu(false); return }
      if (!translateSplit.contains(ev.target)) setTranslateMenu(false)
    }
    document.addEventListener('click', translateOutside, { signal })
    document.addEventListener('keydown', onTranslateEsc, { capture: true, signal })
    try { reasoningItem.focus({ preventScroll: true }) } catch (err) { /* 老浏览器忽略 */ }
  }

  function onTranslateEsc (ev) {
    if (ev.key !== 'Escape') return
    ev.stopImmediatePropagation()
    setTranslateMenu(false)
    try { translateCaret.focus({ preventScroll: true }) } catch (err) { /* 同上 */ }
  }

  /* 开关落在 settings.json 的 translationReasoning 上（PUT /api/ai/settings）：
     后端 Translator 在整篇翻译开始时读一次，再随每个文本块的请求下发；
     具体下发哪些字段由「当前模型」的推理档位决定（模型页里每个模型自己配）。
     模型没启用推理时不写这个开关：勾了也只会让翻译被拒绝，直接说清楚更好。 */
  async function toggleReasoning () {
    if (reasoningBusy) return
    if (!reasoningOn && !reasonReady) {
      toast('当前模型没有启用推理：先到「设置 → API服务 → 大模型」编辑该模型并打开推理等级', 'error')
      setTranslateMenu(false)
      return
    }
    const next = !reasoningOn
    reasoningBusy = true
    paintReasoning()
    try {
      const res = await api.aiSaveSettings({ translationReasoning: next })
      const saved = res && res.settings ? res.settings.translationReasoning : next
      reasoningOn = !!saved
      if (!signal.aborted) toast(reasoningOn ? '已开启推理' : '已关闭推理')
    } catch (err) {
      if (!signal.aborted) toast('保存翻译选项失败：' + err.message, 'error')
    } finally {
      reasoningBusy = false
      if (!signal.aborted) paintReasoning()
    }
  }

  paintReasoning()
  loadAiSettings()
    .then(res => {
      if (signal.aborted) return
      const settings = (res && res.settings) || {}
      reasoningOn = !!settings.translationReasoning
      reasoningLevel = String(settings.reasoningLevel || '')
      reasonReady = settings.reasoningAvailable !== false
      paintReasoning()
    })
    .catch(() => { /* 读不到就按默认「未勾选」显示，点一下仍会写回 */ })

  function updateTranslationState (state) {
    const wasRunning = translationInfo.state === 'running'
    translationInfo = state
    if (translationMode === 'trans' && !state.exists) switchLang('orig')
    paintLangSwitch()
    // 服务商限流自动降档：同一次降档只提示一次（后端把降到的并发数写在 throttledLimit 里）
    const throttled = Number(state.throttledLimit || 0)
    if (throttled && throttled !== lastThrottled) {
      if (!signal.aborted) toast(state.throttledNote || ('服务商限流，已暂时将并发降为 ' + throttled), 'warn')
    }
    lastThrottled = throttled
    if (!wasRunning) return
    if (state.state !== 'running' && regionDraft) void refreshRegion()
    if (state.retryBlock) {
      if (state.state === 'done') {
        toast('已更新所选区域的译文')
        const tab = pdfTabs.get('')
        if (tab.lang === 'trans') {
          tab.url = translatedPdfUrl()
          if (activePdfTab === '') switchLang('trans')
        }
      } else if (state.state === 'failed' && !regionPanel) {
        toast(state.error || '已保留当前译文', 'error')
      }
      return
    }
    if (state.state === 'done') {
      const captions = state.renderedCaptions ? `，已翻译 ${state.renderedCaptions} 条图表题注` : ''
      const retained = state.preservedOriginal ? `，${state.preservedOriginal} 个文本块仍显示原文` : ''
      const detail = [uncoveredCaptionMessage(state), concentrationReviewMessage(state)].filter(Boolean).join('；')
      toast('译文已生成' + captions + retained + (detail ? '。' + detail : ''), retained ? 'warn' : undefined)
      switchLang('trans')
    } else if (state.state === 'failed') {
      toast('翻译失败：' + (state.error || '未知原因'), 'error')
    }
  }

  async function refreshTranslationState () {
    const revision = translationRevision
    try {
      const { translation } = await api.translationStatus(paper.id, signal)
      if (!signal.aborted && !translationAction && revision === translationRevision) {
        updateTranslationState(translation)
      }
    } catch {
      // 保留上一次状态，后台任务仍在运行时会继续轮询。
    }
  }

  function scheduleTranslationPoll () {
    if (signal.aborted || translationPoll !== null || translationInfo.state !== 'running') return
    translationPoll = setTimeout(async () => {
      await refreshTranslationState()
      translationPoll = null
      scheduleTranslationPoll()
      // 1.2 秒：阶段（解析 → 翻译 → 渲染 → 保存）切换得很密，
      // 2.5 秒的间隔会让按钮上的说明明显「慢半拍」，看起来像卡住。
    }, 1200)
  }

  /* 标签按钮上的说明文字（悬停提示）随原文/译文变化，但标签正文固定为「PDF」——
     当前是哪一版由标签内部的开关显示，不需要再在标签名后面追一个「（译文）」。 */
  function paintOriginalTabTitle () {
    const btn = pdfTabBar.querySelector('.pdf-doc-tab[data-original="true"] .pdf-doc-tab-name')
    if (btn) btn.title = (pdfTabs.get('') || {}).title || 'PDF'
  }

  function translatedPdfUrl () {
    const url = api.translationUrl(paper.id)
    return translationInfo.outputRevision ? url + '?v=' + encodeURIComponent(translationInfo.outputRevision) : url
  }

  function switchLang (mode) {
    if (mode === 'trans' && !translationInfo.exists) return
    translationMode = mode
    const tab = pdfTabs.get('')
    if (!tab) return
    if (activePdfTab === '' && activePdfViewer) tab.view = activePdfViewer.getViewState()
    tab.url = mode === 'trans' ? translatedPdfUrl() : api.pdfUrl(paper.id)
    tab.title = mode === 'trans' ? 'PDF（译文）' : 'PDF'
    // 原文 / 译文各存一份批注：换版本要连批注一起换，不能把英文的坐标叠到中文上
    tab.lang = mode
    paintLangSwitch()
    paintOriginalTabTitle()
    // 正在看某份补充材料时点开关：先切回原文标签页，再按新版本重新挂载。
    if (activePdfTab !== '') {
      selectPdfTab('')
      return
    }
    abortViewer()
    pdfTabController = new AbortController()
    pdfMount = openPdfDocument(tab, pdfTabController.signal)
  }

  async function toggleTranslation ({ reparse = false } = {}) {
    if (!pdfOk || translationAction) return
    const cancelling = translationInfo.state === 'running'
    if (reparse && cancelling) return
    // 取消随时可以做；开始翻译前先看配置。普通翻译可以降级，
    // 但明确请求重新解析时，不能把本地降级误说成重新解析。
    translationAction = true
    translationRevision++
    paintLangSwitch()
    try {
      let warning = ''
      if (!cancelling) {
        const preflight = await translationPreflight()
        if (signal.aborted) return
        if (preflight.reason || (reparse && preflight.warning)) {
          toast('翻译失败：' + (preflight.reason || '请先在 API 服务中配置并启用 MinerU'), 'error')
          return
        }
        warning = preflight.warning
      }
      const res = cancelling
        ? await api.cancelTranslation(paper.id)
        : await api.startTranslation(paper.id, translationInfo.exists, reparse)
      if (signal.aborted) return
      updateTranslationState(res.state)
      if (cancelling) {
        if (res.state.state === 'running') toast('已请求取消，正在收尾…')
      } else if (res.reason === 'cached') {
        switchLang('trans')
      } else if (res.started) {
        toast('已开始翻译：完成后会自动切到译文（关掉页面任务也会在后台继续）')
        // MinerU 没配置只是降级，不是失败：真正开始跑了才提示一次
        if (warning) toast(warning, 'warn')
      }
    } catch (err) {
      if (!signal.aborted) toast(err.message, 'error')
    } finally {
      translationAction = false
      if (!signal.aborted) {
        paintLangSwitch()
        scheduleTranslationPoll()
      }
    }
  }

  async function applyRegion (token) {
    if (translationAction || translationInfo.state === 'running') throw new Error('这篇文献正在翻译，请稍后再试')
    translationAction = true
    translationRevision++
    paintLangSwitch()
    try {
      const res = await api.translationRegion(paper.id, { action: 'apply', token })
      if (!signal.aborted) updateTranslationState(res.state)
    } finally {
      translationAction = false
      if (!signal.aborted) {
        paintLangSwitch()
        scheduleTranslationPoll()
      }
    }
  }

  function paintRegion (draft, focus = false) {
    if (!draft || draft.token !== regionDraft?.token) {
      regionPanel?.dispose(!draft)
      regionPanel = null
    }
    regionDraft = draft
    if (!draft) return
    if (regionPanel) regionPanel.update(draft)
    else regionPanel = showRegionPreview({
      draft, focus, onAction: action => actOnRegion(action, { token: draft.token })
    })
  }

  function scheduleRegionPoll () {
    if (signal.aborted || regionPoll !== null || !['previewing', 'applying'].includes(regionDraft?.phase)) return
    regionPoll = setTimeout(() => {
      regionPoll = null
      void refreshRegion()
    }, 1200)
  }

  async function refreshRegion () {
    const version = regionVersion
    try {
      const { draft } = await api.translationRegion(paper.id, { action: 'status' }, signal)
      if (!signal.aborted && !regionBusy && version === regionVersion) paintRegion(draft)
    } catch {
      // Keep the visible draft while a transient connection error prevents refreshing it.
    } finally {
      scheduleRegionPoll()
    }
  }

  async function actOnRegion (action, fields) {
    if (regionBusy) return
    regionBusy = true
    regionVersion++
    try {
      if (action === 'apply') {
        await applyRegion(fields.token)
        if (!signal.aborted) paintRegion({ ...regionDraft, phase: 'applying', message: '' })
      } else if (action === 'note') {
        await pendingAnnotationSaves.get(buildAnnotKey(paper.id, '', '', 'trans'))
        const { noteIds } = await api.translationRegion(paper.id, { action, ...fields })
        if (signal.aborted) return
        paintRegion(null)
        toast('译文已保存为旁注')
        if (activePdfTab === '' && translationMode === 'trans') {
          switchLang('trans')
          const viewer = await pdfMount
          if (!signal.aborted && noteIds?.length) viewer?.goToAnnotation(noteIds[0])
        }
      } else {
        // The operation is owned by the document, so switching views does not abort it.
        const response = await api.translationRegion(paper.id, { action, ...fields })
        if (!signal.aborted) paintRegion(action === 'close' ? null : response, action === 'inspect')
      }
    } catch (err) {
      if (!signal.aborted) {
        if (regionPanel) regionPanel.showError(err.message)
        else toast(err.message, 'warn')
      }
    } finally {
      regionBusy = false
      scheduleRegionPoll()
    }
  }

  function openRegionPreview (area, revision) {
    if (translationAction || translationInfo.state === 'running') {
      toast('这篇文献正在翻译，请稍后再试', 'warn')
      return
    }
    if (regionDraft) {
      regionPanel?.showError('请先应用或关闭已有的框选重译。')
      return
    }
    void actOnRegion('inspect', { revision, ...area })
  }

  signal.addEventListener('abort', () => {
    clearTimeout(translationPoll)
    clearTimeout(regionPoll)
    regionPanel?.dispose()
    setTranslateMenu(false)
  }, { once: true })

  function paintPdfTabs () {
    const files = [...pdfTabs.keys()]
    pdfTabBar.replaceChildren(...files.map((file, index) => {
      const tab = pdfTabs.get(file)
      const selected = file === activePdfTab
      const buttonId = 'pdf-document-tab-' + index
      if (selected) pdfBody.setAttribute('aria-labelledby', buttonId)
      return h('div.pdf-doc-tab', {
        role: 'presentation', 'data-active': String(selected), 'data-original': file ? null : 'true'
      },
      h('button.pdf-doc-tab-name', {
        id: buttonId, type: 'button', role: 'tab', title: tab.title,
        'aria-controls': pdfBody.id, 'aria-selected': String(selected), tabindex: selected ? 0 : -1,
        onclick: () => selectPdfTab(file, true),
        onkeydown: ev => {
          const step = { ArrowRight: 1, ArrowLeft: -1 }[ev.key]
          if (step === undefined && ev.key !== 'Home' && ev.key !== 'End') return
          ev.preventDefault()
          const next = ev.key === 'Home' ? 0 : ev.key === 'End' ? files.length - 1 : (index + step + files.length) % files.length
          selectPdfTab(files[next], true)
        }
      }, file ? tab.title : 'PDF'),
      // 原文标签页把「原文 / 翻译」开关收进标签内部，面板头因此只剩「标签条 + 动作组」两段
      file ? null : langSwitch,
      file ? h('button.pdf-doc-tab-close', {
        type: 'button', title: '关闭标签页', 'aria-label': '关闭 ' + tab.title,
        onclick: () => closePdfTab(file, true)
      }, '×') : null)
    }))
    originalPdfActions.hidden = activePdfTab !== ''
    paintLangSwitch()
  }

  function selectPdfTab (file, focus = false) {
    if (file === activePdfTab && pdfMount) {
      if (focus) pdfTabBar.querySelector('[aria-selected="true"]')?.focus()
      return pdfMount
    }
    if (isReadingOriginal()) {
      toast('正在识图识别全文，完成后可切换标签页', 'warn')
      return null
    }
    const previous = pdfTabs.get(activePdfTab)
    if (previous && activePdfViewer) previous.view = activePdfViewer.getViewState()
    activePdfViewer?.closeAnnotationEditor()
    if (pdfTabController) pdfTabController.abort()
    pdfTabController = new AbortController()
    activePdfViewer = null
    activePdfTab = file
    paintPdfTabs()
    const selected = pdfTabBar.querySelector('[aria-selected="true"]')
    if (focus || file) selected?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    if (focus) selected?.focus()
    pdfMount = openPdfDocument(pdfTabs.get(file), pdfTabController.signal)
    return pdfMount
  }

  async function openPdfDocument (tab, viewSignal) {
    if (!tab.url) {
      pdfBody.replaceChildren(originalEmpty)
      syncHeight()
      return null
    }
    const host = h('div.pdf-viewer-host', { id: 'pdf-viewer-host' }, h('div.pdf-empty', '正在打开 PDF…'))
    pdfBody.replaceChildren(host)
    syncHeight()
    const isTranslation = tab.lang === 'trans'
    const [annotations, review] = await Promise.all([
      loadPdfAnnotations(tab, viewSignal),
      isTranslation ? api.translationReview(paper.id, viewSignal).catch(() => null) : null
    ])
    if (!annotations || viewSignal.aborted) return null
    host.replaceChildren()
    const target = !tab.file && !tab.view ? figureLocation : null
    const viewer = await mountPdfViewer(host, {
      url: tab.url, title: tab.title, downloadUrl: tab.url, signal: viewSignal,
      initialView: tab.view || target,
      annotations: annotations.items,
      onTranslationRegion: review?.revision
        ? area => openRegionPreview(area, review.revision)
        : undefined,
      onAnnotationsChange: items => { if (!viewSignal.aborted) savePdfAnnotations(annotations.state, items) },
      onRegionSelected: (dataUrl, info) => {
        if (!viewSignal.aborted) onRegionSelected(dataUrl, { ...info, source: tab.file ? tab.title : '' })
      }
    })
    if (viewSignal.aborted) return null
    // A direct PDF request may discover an external same-name replacement since
    // the last status check. Replace the failed viewer with the original + notice.
    if (!viewer && isTranslation) {
      await refreshTranslationState()
      if (viewSignal.aborted) return null
    }
    activePdfViewer = viewer
    syncHeight()
    if (target) {
      const topbar = document.getElementById('topbar')
      host.style.scrollMarginTop = (topbar?.getBoundingClientRect().height || 0) + 'px'
      host.scrollIntoView({ block: 'start', behavior: 'instant' })
    }
    return viewer
  }

  function openPdfAttachment (att) {
    if (!/\.pdf$/i.test(att.file)) {
      toast('此格式不支持在 PDF 阅读器中打开，可下载原文件。', 'warn')
      return
    }
    if (isReadingOriginal()) {
      toast('正在识图识别全文，完成后可切换标签页', 'warn')
      return
    }
    if (!pdfTabs.has(att.file)) {
      pdfTabs.set(att.file, { file: att.file, addedAt: att.addedAt, title: att.originalName || att.file,
        url: api.attachmentUrl(paper.id, att.file) })
    }
    selectPdfTab(att.file)
    pdfPanel.scrollIntoView({ block: 'nearest' })
  }

  function closePdfTab (file, focus = false) {
    if (!pdfTabs.has(file) || !file) return
    const files = [...pdfTabs.keys()]
    pdfTabs.delete(file)
    if (file === activePdfTab) selectPdfTab(files[files.indexOf(file) - 1], focus)
    else {
      paintPdfTabs()
      if (focus) pdfTabBar.querySelector('[aria-selected="true"]')?.focus()
    }
  }

  function abortViewer () {
    activePdfViewer?.closeAnnotationEditor()
    if (pdfTabController) pdfTabController.abort()
    activePdfViewer = null
  }

  /* ---------- 补充材料（尽量紧凑：只显示文件名） ---------- */
  const attList = h('div', { style: { display: 'grid', gap: '6px' } })
  const attStatus = h('div.hint', '')
  const attInput = h('input', {
    type: 'file',
    multiple: true,
    style: { display: 'none' },
    onchange: async ev => {
      const files = Array.from(ev.target.files || [])
      if (!files.length) return
      attStatus.textContent = '正在上传 ' + files.length + ' 个文件…'
      for (const file of files) {
        try {
          const res = await api.uploadAttachment(paper.id, file)
          const ex = res.extract
          attStatus.textContent = ex && ex.ok
            ? `✓ ${file.name}：已抽取 ${ex.chars} 字，会用于 AI 总结与问答`
            : `✓ ${file.name}：已保存为附件（${ex ? ex.error : '未抽取文字'}）`
          attStatus.style.color = ex && ex.ok ? 'var(--accent-text)' : 'var(--muted)'
        } catch (err) {
          attStatus.textContent = '✗ ' + file.name + '：' + err.message
          attStatus.style.color = 'var(--danger)'
        }
      }
      ev.target.value = ''
      await loadAttachments()
      refreshMeta()
    }
  })

  const ATT_VISIBLE = 3
  let attExpanded = false

  async function loadAttachments () {
    try {
      if (isStale()) return
      const res = await api.listAttachments(paper.id, signal)
      if (isStale()) return
      const list = res.attachments || []
      paper.attachments = list
      onAttachmentsChange?.()
      if (!list.length) {
        attList.replaceChildren(h('div.hint.compact', '还没有补充材料（SI、附录、数据集说明等都可以放这里）'))
        return
      }
      const shown = attExpanded ? list : list.slice(0, ATT_VISIBLE)
      const restCount = list.length - shown.length
      const rows = shown.map(att => h('div.att-row',
        h('button.att-name', {
          type: 'button', onclick: () => openPdfAttachment(att),
          title: att.originalName + ' · ' + util.fileSize(att.size) +
            (att.hasText ? ' · 已抽取 ' + att.textChars + ' 字（用于总结与问答）' : ' · 尚未抽取文字')
        }, att.originalName),
        att.hasText ? h('span.att-flag', { title: '已抽取文字，会用于 AI 总结与问答' }, '已读入') : null,
        h('a.att-download', { href: api.attachmentUrl(paper.id, att.file), download: att.originalName || att.file,
          title: '下载原文件', 'aria-label': '下载 ' + att.originalName }, '↓'),
        h('button.att-del', {
          type: 'button',
          title: '删除这个补充材料',
          onclick: async () => {
            const ok = await confirm({
              title: '删除这个补充材料？',
              body: '「' + att.originalName + '」会从这篇文献上移除。',
              okText: '删除',
              danger: true
            })
            if (!ok) return
            try {
              await api.deleteAttachment(paper.id, att.file)
              closePdfTab(att.file)
              toast('已删除')
              await loadAttachments()
            } catch (err) { toast(err.message, 'error') }
          }
        }, '×')
      ))
      if (restCount > 0) {
        rows.push(h('button.att-more', {
          type: 'button',
          title: '展开剩下的 ' + restCount + ' 个补充材料',
          onclick: () => { attExpanded = true; loadAttachments() }
        }, '还有 ' + restCount + ' 个 ▾'))
      } else if (list.length > ATT_VISIBLE) {
        rows.push(h('button.att-more', {
          type: 'button',
          title: '收起',
          onclick: () => { attExpanded = false; loadAttachments() }
        }, '收起 ▴'))
      }
      attList.replaceChildren(...rows)
    } catch (err) {
      attList.replaceChildren(h('div.hint', { style: { color: 'var(--danger)' } }, '读取附件失败：' + err.message))
    }
  }

  const moreUploadBtn = h('button.btn.sm.ghost', {
    type: 'button',
    title: '上传补充材料。PDF 可在阅读器中打开并批注。',
    onclick: () => attInput.click()
  }, '＋ 上传')
  const morePanel = h('section.panel.compact', { id: 'more-panel' },
    h('div.panel-head',
      h('span', '补充材料'),
      h('div.right', moreUploadBtn)
    ),
    h('div.panel-body.more-body',
      attInput,
      attList,
      attStatus
    )
  )
  loadAttachments()

  if (pdfOk) refreshTranslationState().then(scheduleTranslationPoll)
  void refreshRegion()

  return {
    pdfPanel,
    morePanel,
    selectPdfTab,
    getOriginalPage: () => activePdfTab === '' && translationMode !== 'trans' ? activePdfViewer?.getViewState?.()?.page : null,
    getActivePdfViewer: () => activePdfViewer,
    abortViewer
  }
}
