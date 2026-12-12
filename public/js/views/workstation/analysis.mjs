import { h, toast } from '../../util.mjs'
import { api } from '../../api.mjs'
import { renderMathInText } from '../../markdown.mjs'
import { btn, tool, busy, muted, heading, job, setup, copy, save } from './ui.mjs'
import { passage } from './figures.mjs'
import { reader } from './reader.mjs'

const chapters = [
  ['研究问题', ['中文概述', '研究背景', '核心要点', '主要贡献', '原文摘要']],
  ['方法与实验', ['核心方法', '方法步骤', '实验体系', '实验条件', '对照与基线', '评价指标', '关键公式']],
  ['结果与证据', ['主要结果', '作者主张', '证据判断', '消融与稳健性', '优势']],
  ['局限与展望', ['作者自述局限', '推断局限', '适用条件', '不适用情形', '相关工作', '开放问题']],
  ['五维评价', ['评分理由']]
]
const meaningful = s => s && !/^未提及|^未报告/.test(String(s))
const draftResults = new Map()

export async function analysis (ctx) {
  const { paper, outline, body, signal } = ctx
  const center = h('div.rd-center.rd-analysis')
  const aside = h('aside.rd-inspect')
  const pdf = reader(center, ctx)
  const report = h('article.rd-report')
  const actions = h('div.rd-line')
  center.append(heading(paper, actions), report)
  body.append(h('div.rd-panes', center, aside))
  report.append(busy('整理原文线索'))
  const [preview, config, gallery] = await Promise.all([
    api.deskAnalysis(paper.id, signal), api.aiSettings(), api.deskFigures(paper.id, signal).catch(() => ({ figures: [] }))
  ])
  if (signal.aborted) return
  const key = 'deep:' + paper.id
  let data = draftResults.get(paper.id) || preview.analysis
  let saved = !!preview.saved && !draftResults.has(paper.id)
  let chapter = ctx.view.chapter || 0
  function fieldValue (name) {
    if (data.model !== 'local-heuristic') return data.fields[name]
    if (preview.sources[name]) return preview.sources[name].snippet
    return ['中文概述', '原文摘要', '证据判断', '评分理由'].includes(name) ? data.fields[name] : ''
  }
  const text = () => ['# ' + paper.title, data.oneLine, data.fields['分析模式'],
    ...chapters.flatMap(([name, keys]) => ['## ' + name, ...keys.filter(k => meaningful(fieldValue(k))).map(k => '**' + k + '**  ' + fieldValue(k))]),
    ...Object.entries(data.scores || {}).map(([k, v]) => k + '  ' + v + '/5'),
    '## 原文线索', ...Object.values(preview.sources).map(s => (s.page ? 'p. ' + s.page + '  ' : '') + s.snippet)].join('\n\n')
  function draw () {
    const local = data.model === 'local-heuristic'
    const ready = !!config.ready?.ready
    const run = btn(saved && (!local || !ready) ? '重新分析' : '开始分析', submit, 'deep', '.rd-solid', {
      title: ready ? '将标题、正文节选、图注和已有图表解读发给当前模型' : '在本机生成并保存分析，未配置模型'
    })
    const status = muted((local ? '本地提取' : data.model) + (saved ? ' · 已保存' : draftResults.has(paper.id) ? ' · 仅本次会话' : ' · 预览'))
    actions.replaceChildren(tool('复制分析', () => copy(text()), 'copy'), tool('导出 Markdown', () => save('analysis-' + paper.id + '.md', text()), 'save'))
    if (paper.pdfExists) actions.append(tool('查看原文', () => pdf.open(paper), 'book'))
    const nodes = []
    const lead = h('div.rd-analysis-lead', h('div.rd-line', status, run),
      local ? muted(ready ? '当前为本地原句。开始分析将使用 ' + config.settings.model + '。' : '按关键词筛选原文，未调用模型。') :
        h('p', data.oneLine))
    if (local && /调用失败/.test(data.fields['分析模式'] || '')) lead.append(muted(data.fields['分析模式']))
    report.replaceChildren(lead)
    outline.replaceChildren(h('div.rd-outline-head', h('h3', '分析目录')))
    const links = []
    chapters.forEach(([name, keys], i) => {
      const part = h('section.rd-chapter', h('h3', h('span', '0' + (i + 1)), name))
      if (i === 4) {
        if (local) part.append(muted('本地评分依据可提取的材料与题录特征，仅供参考。'))
        const scores = h('div.rd-scores')
        for (const [label, value] of Object.entries(data.scores || {})) {
          scores.append(h('div.rd-score', h('span', label), h('strong', String(value), h('small', ' / 5')),
            h('div', Array.from({ length: 5 }, (_, n) => h('i' + (n < value ? '.filled' : ''))))))
        }
        part.append(scores)
      }
      let count = 0
      for (const k of keys) {
        const src = preview.sources[k]
        const value = fieldValue(k)
        if (!meaningful(value)) continue
        const field = h('div.rd-field', h('div.rd-line', h('h4', local && k === '证据判断' ? '可用材料' : k),
          src?.page ? btn((local ? '' : '相关原句 · ') + '第 ' + src.page + ' 页', () => pdf.open(paper, src), 'jump', '.rd-link') : null),
        String(value).includes('�') ? h('div.rd-caution', '原文有缺字，请核对 PDF') : null,
        h('div', { html: renderMathInText(String(value).replaceAll('�', '〔缺字〕')) }))
        if (k === '原文摘要') part.append(h('details', h('summary', '展开原文摘要'), field))
        else part.append(field)
        count++
      }
      if (!count && i !== 4) part.append(muted('没有提取到可靠的相关内容。'))
      nodes.push(part)
      report.append(part)
      const link = btn('', () => {
        ctx.hideRail()
        pdf.close()
        report.scrollTo({ top: i ? part.offsetTop - 12 : 0, behavior: 'instant' })
        activate(i)
      }, null, '.rd-chapter-btn')
      link.append(h('span', '0' + (i + 1)), name)
      links.push(link)
      outline.append(link)
    })
    function activate (i) {
      ctx.view.chapter = chapter = i
      ctx.save()
      links.forEach((link, j) => link.setAttribute('aria-pressed', String(j === i)))
      const related = Object.entries(preview.sources).sort(([a], [b]) =>
        Number(chapters[i][1].includes(b)) - Number(chapters[i][1].includes(a)))
      const figs = gallery.figures.filter(f => f.hasImage && f.caption)
      aside.replaceChildren()
      if (figs.length) {
        const strip = h('div.rd-related')
        const info = h('div.rd-line', h('h3', '文中图表'), muted('点击解读 · ' + figs.length))
        for (const f of figs) {
          strip.append(h('button', { type: 'button', title: f.caption, onclick: () => {
            ctx.selectFigure(String(f.id)); ctx.switchTo(paper.id, 'figures')
          } }, h('img', { loading: 'lazy', src: api.figureImageUrl(f.id), alt: '' }),
          f.caption.match(/^(?:Fig(?:ure)?\.?|Scheme|Chart|Table|图|表)\s*S?\d+/i)?.[0] || '图 ' + f.figIndex))
        }
        aside.append(info, strip)
      }
      aside.append(h('div.rd-line', h('h3', '原文线索'), h('span.rd-total', String(related.length))),
        muted('按主题匹配，点击页码核对原文。'))
      for (const [label, item] of related) {
        const block = passage(item, loc => pdf.open(paper, loc))
        block.querySelector('.rd-line').prepend(h('strong', label))
        aside.append(block)
      }
      if (!related.length) aside.append(muted('未检索到原句。'))
      if (!ready) aside.append(setup())
      aside.scrollTop = 0
    }
    report.scrollTop = ctx.view.report || 0
    report.onscroll = () => {
      ctx.view.report = report.scrollTop
      ctx.save()
      const i = nodes.findLastIndex(n => n.offsetTop <= report.scrollTop + 65)
      if (i >= 0 && i !== chapter && report.scrollTop + report.clientHeight < report.scrollHeight - 1) activate(i)
    }
    activate(chapter)
    if (job(key)) submit()
    async function submit () {
      run.disabled = true
      status.textContent = ready ? '正在分析 · ' + config.settings.model : '正在保存本地结果'
      try {
        const response = await job(key, () => api.generateDeskAnalysis(paper.id, saved || draftResults.has(paper.id)).then(r => {
          if (r.saved) draftResults.delete(paper.id)
          else draftResults.set(paper.id, r.analysis)
          return r
        }))
        if (signal.aborted) return
        if (response.warning) toast(response.warning, 'warn')
        data = response.analysis
        saved = response.saved
        draw()
      } catch (err) { run.disabled = false; status.textContent = err.message }
    }
  }
  draw()
}
