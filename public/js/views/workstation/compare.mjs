import { h } from '../../util.mjs'
import { api } from '../../api.mjs'
import { btn, tool, busy, muted, tag, short, setup, job, save, copy, icon, problem } from './ui.mjs'
import { reader } from './reader.mjs'

export async function compare (ctx) {
  const { papers, signal, body, outline } = ctx
  const ids = papers.map(p => p.id)
  const panel = h('section.rd-comparison')
  const pdf = reader(panel, ctx)
  body.append(panel)
  let chosen = ctx.template
  let version = 0
  const [res, config] = await Promise.all([api.compareTemplates(true), api.aiSettings()])
  if (signal.aborted) return
  const templates = res.templates
  if (!templates.some(t => t.id === chosen)) chosen = 'general'
  const glyphs = { general: 'matrix', synthesis: 'compare', electro: 'timeline', material: 'grid', recognition: 'search' }
  outline.replaceChildren(h('div.rd-outline-head', h('h3', '对比维度')))
  const buttons = []
  for (const t of [...templates].sort((a, b) => Number(b.id === 'general') - Number(a.id === 'general'))) {
    const pick = btn(t.name, () => {
      chosen = t.id
      ctx.setTemplate(chosen)
      ctx.hideRail()
      show()
    }, glyphs[t.id], '.rd-template', { title: t.desc })
    buttons.push([t.id, pick])
    outline.append(pick)
  }
  function show () {
    pdf.close()
    const ticket = ++version
    const template = templates.find(x => x.id === chosen)
    buttons.forEach(([id, b]) => b.setAttribute('aria-pressed', String(id === chosen)))
    const title = h('div', muted(papers.length + ' 篇文献 · ' + template.fields.length + ' 项指标'), h('h2', template.name))
    const actions = h('div.rd-line')
    const status = h('div.rd-line.rd-compare-status')
    const tableBox = h('div.rd-table-scroll')
    panel.replaceChildren(h('header.rd-title', title, actions), status, tableBox)
    if (papers.length < 2) {
      tableBox.append(h('div.rd-empty', icon('matrix', 32), h('h3', '再添加一篇文献'), muted(template.fields.join(' · ')),
        btn('选择文献', ctx.showPicker, 'plus', '.rd-solid')))
      return
    }
    const key = JSON.stringify(['compare', chosen, ...ids])
    const templateId = chosen
    const active = () => !signal.aborted && version === ticket
    async function load (generate) {
      if (generate) {
        status.replaceChildren(busy('正在按篇提取，完成后自动保存'))
        actions.replaceChildren()
      } else tableBox.replaceChildren(busy('正在检索本地原句'))
      try {
        const res = await (generate ? job(key, () => api.deskCompare(ids, templateId, true)) : api.deskCompare(ids, templateId, false, signal))
        if (!active()) return
        render(res.result)
      } catch (err) { if (active()) status.replaceChildren(problem(err, show)) }
    }
    function render ({ fields, columns }) {
      const missing = columns.filter(c => ['local', 'failed'].includes(c.mode)).length
      const failed = columns.filter(c => c.mode === 'failed').length
      const ready = !!config.ready?.ready
      const filters = h('details.rd-filter', h('summary', '筛选指标'))
      const checks = h('div')
      filters.append(checks)
      let visible = fields
      function value (c, key) {
        return c.values[key] || c.sources[key]?.snippet || ''
      }
      const tsv = () => [['对比指标', ...papers.map(p => p.title)],
        ...visible.map(f => [f.label, ...columns.map(c => {
          const page = c.sources[f.key]?.page
          return value(c, f.key).replaceAll('�', '〔缺字〕') + (page ? ' [相关原文 p.' + page + ']' : '')
        })])].map(row => row.map(s => String(s).replace(/[\t\r\n]+/g, ' ').replace(/^([=+@-])/, "'$1")).join('\t')).join('\r\n')
      actions.replaceChildren(filters, tool('复制表格', () => copy(tsv()), 'copy'),
        tool('导出 TSV 表格', () => save(template.name + '.tsv', '\uFEFF' + tsv()), 'save'))
      status.replaceChildren(muted(failed ? failed + ' 篇模型提取失败，已显示本地摘录。' :
        missing === columns.length ? '本地摘录 · 按关键词匹配原句，未调用模型' :
          (columns.length - missing) + ' 篇已有模型结果 · 页码链接指向本地匹配的相关原句'))
      if (missing) status.append(ready ? btn('AI 对比 · ' + missing + ' 篇', () => load(true), 'deep', '.rd-solid',
        { title: '仅发送尚未分析的文献文本、图注及已有解读。模型 ' + config.settings.model }) : setup())
      const table = h('table.rd-table')
      table.style.setProperty('--n', String(papers.length))
      const header = h('tr', h('th', { scope: 'col' }, '对比指标'))
      papers.forEach((p, index) => {
        const c = columns[index]
        header.append(h('th', { scope: 'col' }, h('div.rd-line', tag(index), muted(short(p)),
          tool('阅读此文', () => ctx.switchTo(p.id, 'deep'), 'jump')),
        h('button.rd-col-title', { title: p.title, onclick: () => ctx.switchTo(p.id, 'deep') }, p.title),
        muted(['cached', 'generated'].includes(c.mode) ? 'AI 提取 · 已保存' : '本地摘录')))
      })
      const rows = h('tbody')
      table.append(h('thead', header), rows)
      const enabled = new Set(fields.map(f => f.key))
      function paint () {
        visible = fields.filter(f => enabled.has(f.key))
        rows.replaceChildren(...visible.map(f => h('tr',
          h('th', { scope: 'row' }, f.label), columns.map((c, i) => {
            const src = c.sources[f.key]
            const text = value(c, f.key)
            return h('td', text && !/^未提及/.test(text) ? h('div.rd-cell', text.replaceAll('�', '〔缺字〕')) : muted('未检出'),
              text.includes('�') ? h('div.rd-caution', '原文有缺字，请核对 PDF') : null,
              src?.page ? btn((c.values[f.key] ? '相关原文 · ' : '') + '第 ' + src.page + ' 页',
                () => pdf.open(papers[i], src), 'jump', '.rd-link', { title: src.snippet }) : null)
          }))))
        for (const el of checks.querySelectorAll('input')) el.disabled = el.checked && enabled.size === 1
      }
      fields.forEach(f => checks.append(h('label', h('input', { type: 'checkbox', checked: true, onchange: e => {
        if (e.target.checked) enabled.add(f.key)
        else enabled.delete(f.key)
        paint()
      } }), f.label)))
      paint()
      tableBox.replaceChildren(table)
    }
    load(!!job(key))
  }
  show()
}
