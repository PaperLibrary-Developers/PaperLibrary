import { h } from '../../util.mjs'
import { api } from '../../api.mjs'
import * as md from '../../markdown.mjs'
import { btn, tool, busy, muted, icon, heading, setup, job, copy, problem, modal } from './ui.mjs'
import { reader } from './reader.mjs'
import { batch, watchBatch, readingKey, requestReading, money } from './batch.mjs'

import { imageUrl as url, label as name, imageMenu } from './editor.mjs'
import { imageCanvas } from './canvas.mjs'

const description = f => f.caption?.startsWith(name(f)) ? f.caption.slice(name(f).length).replace(/^[\s.:：]+/, '') : f.caption
const states = { saved: '已解读', pending: '解读中', failed: '失败', stale: '待更新', missing: '缺图' }

export function passage (item, open) {
  const at = item.match ? item.snippet.toLowerCase().indexOf(item.match.toLowerCase()) : -1
  const text = item.snippet
  return h('article.rd-passage',
    h('div.rd-line', item.page
      ? btn('PDF 第 ' + item.page + ' 页', () => open(item), 'jump', '.rd-link')
      : muted('本地文本'), tool('复制原句', () => copy(text), 'copy')),
    text.includes('�') ? h('div.rd-caution', '原文有缺字，请核对 PDF') : null,
    h('p', at < 0 ? text.replaceAll('�', '〔缺字〕') : [text.slice(0, at).replaceAll('�', '〔缺字〕'), h('mark', text.slice(at, at + item.match.length)), text.slice(at + item.match.length).replaceAll('�', '〔缺字〕')]))
}

export async function figures (ctx) {
  const { paper, outline, body, signal } = ctx
  const center = h('div.rd-center')
  const aside = h('aside.rd-inspect')
  const pdf = reader(center, ctx)
  const rail = h('div.rd-thumbs')
  const count = h('span.rd-total')
  const canvas = h('div.rd-canvas')
  const caption = h('div.rd-caption')
  const actions = h('div.rd-line')
  let active, revision = 0, viewer, regenerate, items = []
  let lookup = 0
  async function locate (figure) {
    const ticket = revision
    const request = ++lookup
    const navigate = pdf.navigate
    let loc = figure?.location
    if (figure && !loc?.rect) {
      const detail = await api.getPaper(paper.id, signal, figure.id).catch(() => null)
      loc = detail?.figureLocation || loc
    }
    // 旧图可能要回读图注。期间切图、退出或重新打开阅读器都应丢弃旧结果。
    if (signal.aborted || ticket !== revision || request !== lookup || navigate !== pdf.navigate) return
    if (loc?.rect && figure.figureType === 'manual') loc = { ...loc, image: true }
    if (navigate) return navigate(loc)
    pdf.open(paper, loc?.page ? loc : ctx.positions[paper.id])
  }
  const paperBtn = btn('查看原文', () => locate(active), 'book', '.rd-light')
  center.append(heading(paper, paper.pdfExists ? paperBtn : null), actions, canvas, caption)
  body.append(h('div.rd-panes', center, aside))
  const multi = btn('批量解读', () => batch(ctx, filtered(), name), null, '.rd-link', { hidden: true })
  const add = btn('添加图片', () => pdf.open(paper, ctx.positions[paper.id], {}), 'crop', '.rd-light')
  const compact = btn('紧凑', () => {
    ctx.view.compact = !ctx.view.compact
    ctx.save()
    renderRail()
  }, null, '.rd-link')
  const search = h('input', { type: 'search', 'aria-label': '搜索图表', placeholder: '搜索图表', oninput: renderRail })
  const filter = h('select', { 'aria-label': '图表来源', onchange: renderRail },
    ['全部', '原文', '手动'].map(t => h('option', t)))
  outline.append(h('div.rd-line.rd-outline-head', h('h3', '图表目录', count), compact),
    h('div.rd-find', search, filter), rail,
    h('div.rd-line.rd-foot', paper.pdfExists && add, multi))
  canvas.append(busy('查找图表'))
  items = (await api.deskFigures(paper.id, signal)).figures
  if (signal.aborted) return
  function filtered () {
    const q = search.value.trim().toLowerCase()
    return items.filter(f => (!filter.selectedIndex || (f.figureType === 'manual') === (filter.selectedIndex === 2)) &&
      [name(f), f.location?.number, f.caption].join(' ').toLowerCase().includes(q))
  }
  function update (f, status) {
    f.readingStatus = status
    const el = rail.querySelector('[data-figure="' + f.id + '"] .rd-state')
    if (el) el.textContent = states[status] || ''
  }
  function menu (f) {
    imageMenu(ctx, f, pdf, () => locate(f), f === active ? regenerate : null)
  }
  function renderRail () {
    const list = filtered()
    multi.hidden = !list.some(f => f.hasImage)
    count.textContent = String(list.length)
    compact.textContent = ctx.view.compact ? '缩略图' : '紧凑'
    rail.classList.toggle('compact', !!ctx.view.compact)
    rail.replaceChildren(...list.map(f => h('div.rd-entry', { 'data-figure': f.id,
      oncontextmenu: e => { e.preventDefault(); menu(f) } },
    h('button.rd-thumb', { type: 'button', title: f.caption || name(f), 'aria-label': name(f),
      'aria-pressed': String(active === f), onclick: () => {
        if (active !== f || !pdf.navigate) show(items.indexOf(f))
        else ctx.hideRail()
        if (pdf.navigate) locate(f)
      } },
    f.hasImage ? h('img', { src: url(f), loading: 'lazy', alt: '',
      onerror: e => e.currentTarget.replaceWith(icon('figures')) }) : icon('figures'),
    h('div', h('strong', name(f)), h('small.rd-state', states[f.readingStatus] || ''),
      muted((f.figureType === 'manual' ? '手动 · ' : '') + (description(f) || '无图注')))),
    h('button.rd-entry-action', { type: 'button', title: '图片操作', 'aria-label': '图片操作 ' + name(f),
      onclick: () => menu(f) }, h('span', { 'aria-hidden': 'true' })))))
    if (!list.length && items.length) rail.append(muted('没有匹配的图表'))
  }
  function build () {
    renderRail()
    const initial = items.find(f => String(f.id) === ctx.figure) ||
      items.find(f => f.location?.page && f.location.page === ctx.positions[paper.id]?.page) ||
      items.find(f => f.hasImage && f.caption) || items[0]
    if (initial) return show(items.indexOf(initial))
    const note = muted(paper.pdfExists ? '从 PDF 本地提取，或打开原文框选感兴趣的部分。' : '请先在文献详情关联 PDF。')
    const extract = btn('提取图表', async () => {
      extract.disabled = true
      try {
        await api.extractFigures(paper.id, {})
        items = (await api.deskFigures(paper.id, signal)).figures
        if (signal.aborted) return
        if (items.length) build()
        else note.textContent = '未找到带图注的图片，可在原文中框选提问。'
      } catch (err) { note.textContent = err.message } finally { extract.disabled = false }
    }, 'figures', '.rd-solid')
    canvas.replaceChildren(h('div.rd-empty', icon('figures', 32), h('strong', '暂无图表'), note, paper.pdfExists && extract))
    aside.append(h('h3', '文献摘要'), h('p', paper.summaryZh || paper.summary || '暂无摘要'))
  }
  function step (n) {
    const list = filtered()
    if (!list.length) return
    const j = list.indexOf(active)
    show(items.indexOf(list[j < 0 ? 0 : (j + list.length + n) % list.length]))
  }
  // 即使预览图加载失败，也可以用方向键切换图表。
  document.addEventListener('keydown', e => {
    if (!active || pdf.navigate || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey ||
      document.querySelector('dialog[open]') || e.target.closest('input, textarea, select, [role=separator], [contenteditable]')) return
    if (['ArrowLeft', 'ArrowRight'].includes(e.key)) { e.preventDefault(); step(e.key === 'ArrowRight' ? 1 : -1) }
  }, { signal })
  function show (i) {
    const ticket = ++revision
    const f = active = items[i]
    ctx.hideRail()
    ctx.selectFigure(String(f.id))
    ctx.visit(name(f) + (f.readingStatus === 'saved' ? ' · 已解读' : ''))
    regenerate = null
    viewer?.close()
    viewer = null
    rail.querySelectorAll('.rd-thumb').forEach(el => el.setAttribute('aria-pressed', String(el.parentElement.dataset.figure === String(f.id))))
    rail.querySelector('[aria-pressed=true]')?.scrollIntoView({ block: 'nearest' })
    const saved = (ctx.view.images ||= {})[f.id] ||= {}
    function fallback (msg) {
      viewer?.close()
      viewer = null
      center.querySelector('.rd-zoom')?.remove()
      canvas.style.paddingBottom = ''
      canvas.replaceChildren(h('div.rd-empty', icon('figures', 32), muted(msg),
        paper.pdfExists ? btn('在 PDF 中查看', () => locate(f), 'book', '.rd-light') : null))
    }
    const picture = f.hasImage ? h('img', { alt: f.caption || name(f), src: url(f), draggable: 'false' }) : null
    if (picture) {
      picture.onerror = () => {
        if (signal.aborted || ticket !== revision) return
        fallback('图片加载失败')
      }
      canvas.replaceChildren(picture)
      viewer = imageCanvas(ctx, canvas, picture, saved)
    } else fallback('未找到本地图像文件')
    actions.className = 'rd-line rd-imagebar'
    actions.replaceChildren(h('div.rd-line', tool('上一张', () => step(-1), 'left'), h('strong', name(f)),
      tool('下一张', () => step(1), 'right'),
      paper.pdfExists ? btn(f.location?.page ? '第 ' + f.location.page + ' 页' : '定位原图', () => locate(f), 'jump', '.rd-link') : null),
    tool('当前图片操作', () => menu(f), 'more'))
    center.querySelector('.rd-zoom')?.remove()
    if (viewer) canvas.parentNode.insertBefore(viewer.controls, caption)
    const fold = btn('', () => { saved.expanded = !saved.expanded; drawCaption(); ctx.save() }, null, '.rd-link')
    function drawCaption () {
      fold.textContent = saved.expanded ? '收起' : '展开'
      caption.classList.toggle('short', !saved.expanded)
      caption.replaceChildren(h('div.rd-line', h('h3', f.figureType === 'manual' ? '手动裁图' : '原文图注'),
        h('div.rd-line', fold, tool('复制图注', () => copy(f.caption || ''), 'copy'))),
      h('p', f.caption || '未识别到图注'))
      if (f.location?.note) caption.append(muted('个人备注 · ' + f.location.note))
    }
    drawCaption()
    aside.replaceChildren(busy('正在匹配正文'))
    aside.scrollTop = 0
    load().catch(err => { if (!signal.aborted && ticket === revision) aside.replaceChildren(problem(err, () => show(i))) })
    async function load () {
      const data = await api.figureReading(paper.id, f.id, signal)
      if (signal.aborted || ticket !== revision) return
      const read = h('div.rd-reading', { 'aria-live': 'polite' })
      const evidence = h('div.rd-evidence', h('div.rd-line', h('h3', '正文引用'), h('span.rd-total', String(data.evidence.length))))
      const chat = h('div.rd-chat')
      const notes = h('div.rd-ai', read)
      const stream = h('div.rd-flow', notes, evidence, chat)
      const tabs = h('div.rd-segments')
      aside.classList.add('rd-figure-aside')
      aside.replaceChildren(tabs, stream)
      function select (n) {
        saved.panel = n
        ctx.save()
        ;[notes, evidence, chat].forEach((node, index) => {
          node.hidden = index !== n
          tabs.children[index].setAttribute('aria-pressed', String(index === n))
        })
        stream.scrollTop = n === 2 ? stream.scrollHeight : 0
      }
      ;['解读', '引用 ' + data.evidence.length, '对话'].forEach((t, n) =>
        tabs.append(btn(t, () => select(n), null)))
      if (!data.reading) chat.append(muted('先解读图片，再就图中内容追问。'))
      else if ((data.reading.turns?.length || 0) < data.maxTurns) chat.append(muted('可以在下方继续追问。'))
      if (data.previous) read.append(h('details.rd-old', h('summary', '图片或上下文已变化 · 查看旧解读'),
        h('div.rd-answer', { html: md.render(data.previous.text) })))
      select(saved.panel || 0)
      for (const quote of data.evidence) evidence.append(passage(quote, loc => {
        lookup++
        if (pdf.navigate) pdf.navigate(loc)
        else pdf.open(paper, loc)
      }))
      if (!data.evidence.length) evidence.append(muted('没有找到直接引用此图号的原句。'))
      const key = readingKey(paper.id, data)
      const estimate = data.estimate.peakCny == null
        ? '输出上限 ' + data.estimate.maxOutput + ' token，费用以服务商为准。'
        : '按高峰价和输出上限粗估 ' + money(data.estimate.peakCny) + '，以账单为准。'
      if (data.reading) {
        // A route change only detaches the view. Rejoin any in-flight
        // replacement or follow-up for this precise image and source revision.
        const running = job(key)
        if (running) {
          update(f, 'pending')
          const waiting = busy('正在生成，离开后仍会继续…')
          aside.prepend(waiting)
          try { await running } catch (err) {
            if (!signal.aborted && ticket === revision) waiting.replaceWith(muted(err.message))
          }
          if (signal.aborted || ticket !== revision) return
          if (waiting.isConnected) return load()
        }
        update(f, 'saved')
        if (data.reading.sourceTitle && data.reading.sourceTitle !== paper.title) {
          read.append(muted('这份解读生成时的文献标题为「' + data.reading.sourceTitle + '」。'))
        }
        ctx.visit(name(f) + ' · 已解读')
        if (data.ready) regenerate = () => {
          const confirm = modal('重新解读', signal)
          confirm.append(h('div.rd-modal-content', h('h2', '重新解读这张图？'),
            muted('会再次发送图片和关联原句，成功后替换原有解读与追问。' + estimate),
            btn('取消', () => confirm.close()), btn('确认重新解读', async e => {
              e.currentTarget.disabled = true
              update(f, 'pending')
              try {
                const work = job(key, () => api.readFigure(paper.id, f.id, data.revision,
                  { target: data.target, refresh: data.reading.updatedAt }))
                saved.panel = 0
                ctx.save()
                confirm.close()
                aside.replaceChildren(busy('正在重新解读，可切换到其他页面…'))
                await work
                update(f, 'saved')
                if (!signal.aborted && ticket === revision) { saved.panel = 0; await load() }
              } catch (err) {
                update(f, 'saved')
                if (!signal.aborted && ticket === revision) aside.replaceChildren(problem(err, () => show(i)))
              }
            }, 'deep', '.rd-solid')))
        }
        const turn = data.reading.turns?.length || 0
        async function follow (question) {
          saved.panel = 2
          ctx.save()
          await job(key, () => api.readFigure(paper.id, f.id, data.revision,
            { target: data.target, question, turn }))
          if (!signal.aborted && ticket === revision) await load()
        }
        conversation(read, chat, aside, data, estimate, follow)
        select(saved.panel || 0)
        return
      }
      const status = muted(data.ready ? '将发送单张图、标题、图注和 ' + data.evidence.length + ' 条原句。' + estimate :
        data.reason + ' 可直接核对下方原句。')
      const run = btn('解读这张图', submit, 'deep', '.rd-solid')
      read.append(status, data.ready ? h('div.rd-line', run, muted(data.model)) : setup())
      if (job(key)) submit()
      async function submit () {
        update(f, 'pending')
        run.disabled = true
        status.textContent = '正在解读，可切换到其他图表…'
        try {
          await requestReading(paper.id, f, data)
          update(f, 'saved')
          if (!signal.aborted && ticket === revision) await load()
        } catch (err) { update(f, 'failed'); status.textContent = err.message; run.disabled = false }
      }
    }
  }
  signal.addEventListener('abort', () => body.classList.remove('rd-focused'), { once: true })
  build()
  watchBatch(ctx, multi, (id, value) => {
    const f = items.find(item => item.id === id)
    if (!f) return
    update(f, value)
    if (active === f && value === 'saved' && !pdf.navigate) show(items.indexOf(f))
  })
  pdf.restore()
}

function conversation (initial, chat, aside, data, estimate, ask) {
  const reading = data.reading
  const turns = reading.turns || []
  for (const item of [reading, ...turns]) {
    const read = item.question ? chat : initial
    if (item.question) read.append(h('p.rd-question', item.question))
    const usage = item.usage
    read.append(h('div.rd-line', muted('已保存 · ' + item.model), tool('复制解读', () => copy(item.text), 'copy')),
      h('div.ws-answer.rd-answer', { html: md.render(item.text) }))
    if (usage?.input || usage?.output) {
      read.append(muted('输入 ' + usage.input + ' · 输出 ' + usage.output + ' token' +
        (usage.peakCny == null ? '' : ' · 按高峰价约 ' + money(usage.peakCny))))
    }
  }
  if (turns.length >= data.maxTurns) {
    chat.append(muted('已达到本图的 ' + data.maxTurns + ' 轮追问上限，历史对话已保留。'))
    return
  }
  if (!data.ready) { aside.append(muted(data.reason), setup()); return }
  const input = h('textarea', { rows: 2, maxlength: 600, placeholder: '就这张图继续追问…', 'aria-label': '追问这张图' })
  const status = muted('将再次发送此图、原文线索、首次解读和最近 4 轮问答。' + estimate)
  const send = btn('发送追问', async () => {
    const question = input.value.trim()
    if (!question) { input.focus(); return }
    input.disabled = send.disabled = true
    status.parentNode.open = true
    status.textContent = '正在回答…'
    try { await ask(question) } catch (err) {
      status.textContent = err.message
      input.disabled = send.disabled = false
    }
  }, 'deep', '.rd-solid')
  aside.append(h('div.rd-follow', input, h('div.rd-line', h('details', h('summary', data.model + ' · 用量'), status), send)))
}
