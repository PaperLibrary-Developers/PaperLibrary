import { h } from '../../util.mjs'
import { api } from '../../api.mjs'
import * as md from '../../markdown.mjs'
import { btn, tool, busy, muted, icon, heading, setup, job, copy, problem } from './ui.mjs'
import { reader } from './reader.mjs'
import { batch, readingKey, requestReading, money } from './batch.mjs'

const name = f => (f.caption || '').match(/^(?:fig(?:ure)?\.?|scheme|chart|table|图|表)\s*S?\d+(?:[.-]\d+)?[a-z]?/i)?.[0] || ('图像 ' + f.figIndex)
const description = f => f.caption?.startsWith(name(f)) ? f.caption.slice(name(f).length).replace(/^[\s.:：]+/, '') : f.caption
const url = f => api.figureImageUrl(f.id)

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
  const paperBtn = btn('查看原文', () => pdf.open(paper, ctx.positions[paper.id] || active?.location), 'book', '.rd-light')
  center.append(heading(paper, paper.pdfExists ? paperBtn : null), actions, canvas, caption)
  body.append(h('div.rd-panes', center, aside))
  const multi = btn('批量解读', () => batch(ctx, items, name, f => {
    if (active === f) show(items.indexOf(f))
  }), null, '.rd-link', { hidden: true })
  outline.append(h('div.rd-line.rd-outline-head', h('h3', '图表目录', count), multi), rail)
  canvas.append(busy('查找图表'))
  let items = (await api.deskFigures(paper.id, signal)).figures
  let active, revision = 0
  if (signal.aborted) return
  function build () {
    multi.hidden = !items.some(f => f.hasImage)
    count.textContent = String(items.length)
    rail.replaceChildren(...items.map((f, i) => h('button.rd-thumb', {
      type: 'button', title: f.caption || name(f), 'aria-label': name(f), onclick: () => show(i) },
    f.hasImage ? h('img', { src: url(f), loading: 'lazy', alt: '' }) : icon('figures'),
    h('div', h('strong', name(f)), muted((f.figureType === 'manual' ? '手动裁图 · ' : '') + (description(f) || '无图注'))))))
    const initial = items.find(f => String(f.id) === ctx.figure) ||
      items.find(f => f.location?.page === ctx.positions[paper.id]?.page) ||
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
  function show (i) {
    const ticket = ++revision
    const f = active = items[i]
    pdf.close()
    ctx.hideRail()
    ctx.selectFigure(String(f.id))
    Array.from(rail.children).forEach((el, n) => el.setAttribute('aria-pressed', String(n === i)))
    rail.children[i]?.scrollIntoView({ block: 'nearest' })
    const step = n => show((i + items.length + n) % items.length)
    const saved = (ctx.view.images ||= {})[f.id] ||= {}
    let scale = 1
    const picture = h('img', { alt: f.caption || name(f), src: url(f), draggable: 'false' })
    const zoom = btn('100%', () => resize(1), null, '.rd-percent', { title: '适应窗口' })
    function resize (value) {
      scale = Math.min(4, Math.max(1, value))
      saved.scale = scale
      ctx.save()
      zoom.textContent = Math.round(scale * 100) + '%'
      picture.style.width = scale * 100 + '%'
      picture.style.height = scale * 100 + '%'
      picture.style.cursor = scale === 1 ? 'zoom-in' : 'zoom-out'
      canvas.scrollLeft = (canvas.scrollWidth - canvas.clientWidth) / 2
      canvas.scrollTop = (canvas.scrollHeight - canvas.clientHeight) / 2
    }
    picture.onclick = () => resize(scale === 1 ? 2 : 1)
    const target = async () => {
      const loc = f.location || (await api.getPaper(paper.id, signal, f.id).catch(() => null))?.figureLocation
      if (ticket === revision) pdf.open(paper, loc)
    }
    actions.className = 'rd-line rd-imagebar'
    actions.replaceChildren(h('div.rd-line', tool('上一张', () => step(-1), 'left'), h('strong', name(f)),
      tool('下一张', () => step(1), 'right'),
      paper.pdfExists ? btn(f.location?.page ? '第 ' + f.location.page + ' 页' : '定位原图', target, 'jump', '.rd-link') : null),
    h('div.rd-line', tool('缩小', () => resize(scale - 0.25), 'minus'), zoom, tool('放大', () => resize(scale + 0.25), 'plus'),
      tool('专注看图', ctx.focus, 'expand')))
    canvas.replaceChildren(f.hasImage ? picture : muted('未找到本地图像文件'))
    resize(saved.scale || 1)
    canvas.scrollLeft = saved.left ?? canvas.scrollLeft
    canvas.scrollTop = saved.top ?? canvas.scrollTop
    canvas.onscroll = () => { saved.left = canvas.scrollLeft; saved.top = canvas.scrollTop; ctx.save() }
    caption.replaceChildren(h('div.rd-line', h('h3', '原文图注'), tool('复制图注', () => copy(f.caption || ''), 'copy')),
      h('p', f.caption || '未识别到图注'))
    aside.replaceChildren(busy('正在匹配正文'))
    aside.scrollTop = 0
    load().catch(err => { if (!signal.aborted && ticket === revision) aside.replaceChildren(problem(err, () => show(i))) })
    async function load () {
      const data = await api.figureReading(paper.id, f.id, signal)
      if (signal.aborted || ticket !== revision) return
      const read = h('div.rd-reading', { 'aria-live': 'polite' })
      const evidence = h('div.rd-evidence', h('div.rd-line', h('h3', '正文引用'), h('span.rd-total', String(data.evidence.length))))
      aside.replaceChildren(h('div.rd-ai', h('h3', icon('deep', 19), '图表解读'), read), evidence)
      for (const quote of data.evidence) evidence.append(passage(quote, loc => pdf.open(paper, loc)))
      if (!data.evidence.length) evidence.append(muted('没有找到直接引用此图号的原句。'))
      const key = readingKey(paper.id, data)
      const estimate = data.estimate.peakCny == null
        ? '输出上限 ' + data.estimate.maxOutput + ' token，费用以服务商为准。'
        : '按高峰价和输出上限粗估 ' + money(data.estimate.peakCny) + '，以账单为准。'
      if (data.reading) {
        const turn = data.reading.turns?.length || 0
        const pending = key + ':' + turn
        async function follow (question) {
          await job(pending, () => api.readFigure(paper.id, f.id, data.revision,
            { target: data.target, question, turn }))
          if (signal.aborted || ticket !== revision) return
          await load()
          if (!signal.aborted && ticket === revision) aside.querySelector('textarea')?.scrollIntoView({ block: 'nearest' })
        }
        if (job(pending)) {
          read.append(busy('正在回答追问'))
          await follow()
        } else conversation(read, data, estimate, follow)
        return
      }
      const status = muted(data.ready ? '将发送单张图、标题、图注和 ' + data.evidence.length + ' 条原句。' + estimate :
        data.reason + ' 可直接核对下方原句。')
      const run = btn('解读这张图', submit, 'deep', '.rd-solid')
      read.append(status, data.ready ? h('div.rd-line', run, muted(data.model)) : setup())
      if (job(key)) submit()
      async function submit () {
        run.disabled = true
        status.textContent = '正在解读，可切换到其他图表…'
        try {
          await requestReading(paper.id, f, data)
          if (!signal.aborted && ticket === revision) await load()
        } catch (err) { status.textContent = err.message; run.disabled = false }
      }
    }
  }
  signal.addEventListener('abort', () => body.classList.remove('rd-focused'), { once: true })
  build()
}

function conversation (read, data, estimate, ask) {
  const reading = data.reading
  const turns = reading.turns || []
  for (const item of [reading, ...turns]) {
    if (item.question) read.append(h('p.rd-question', item.question))
    const usage = item.usage
    read.append(h('div.rd-line', muted('已保存 · ' + item.model), tool('复制解读', () => copy(item.text), 'copy')),
      h('div.ws-answer.rd-answer', { html: md.render(item.text) }))
    if (usage?.input || usage?.output) {
      read.append(muted('输入 ' + usage.input + ' · 输出 ' + usage.output + ' token' +
        (usage.peakCny == null ? '' : ' · 按高峰价约 ' + money(usage.peakCny))))
    }
  }
  if (!data.ready) { read.append(muted(data.reason), setup()); return }
  const input = h('textarea', { rows: 2, maxlength: 600, placeholder: '就这张图继续追问…', 'aria-label': '追问这张图' })
  const status = muted('将再次发送此图、原文线索、首次解读和最近 4 轮问答。' + estimate)
  const send = btn('发送追问', async () => {
    const question = input.value.trim()
    if (!question) { input.focus(); return }
    input.disabled = send.disabled = true
    status.textContent = '正在回答…'
    try { await ask(question) } catch (err) {
      status.textContent = err.message
      input.disabled = send.disabled = false
    }
  }, 'deep', '.rd-solid')
  read.append(h('div.rd-follow', input, status, h('div.rd-line', muted(data.model), send)))
}
