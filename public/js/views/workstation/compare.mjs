import { h } from '../../util.mjs'
import { api } from '../../api.mjs'
import { btn, tool, busy, muted, tag, short, setup, job, save, copy, icon, problem } from './ui.mjs'
import { reader } from './reader.mjs'
import { separator } from './layout.mjs'
import { synthesis } from './synthesis.mjs'

function value (column, key) {
  return column.values[key] || column.sources[key]?.snippet || ''
}
function differs (columns, key) {
  return new Set(columns.map(c => value(c, key).trim().replace(/\s+/g, ' '))).size > 1
}
function cellLabel (column, key) {
  const text = column.values[key]
  if (text) {
    if (/未报告|未提及|未说明/.test(text)) return '模型标为未报告 · 待核实'
    if (/推断|推测|可能/.test(text)) return '模型推断'
    return '模型提取'
  }
  return column.sources[key] ? '本地原句' : '未提取到'
}
function sheet (columns, visible, paper) {
  return [['对比指标', ...columns.map(c => paper(c).title)],
    ...visible.map(f => [f.label, ...columns.map(c => {
      const page = c.sources[f.key]?.page
      return value(c, f.key).replaceAll('�', '〔缺字〕') + ' [' + cellLabel(c, f.key) +
        (page ? ' · 相关原文 p.' + page : '') + ']'
    })])].map(row => row.map(s => String(s).replace(/[\t\r\n]+/g, ' ').replace(/^(\s*[=+@-])/, "'$1")).join('\t')).join('\r\n')
}
function filter (text, cls) {
  const checks = h('div')
  const box = h('details.rd-filter.' + cls, h('summary', text), checks)
  box.ontoggle = () => {
    if (box.open) for (const other of box.parentNode?.querySelectorAll('.rd-filter') || []) if (other !== box) other.open = false
  }
  return { box, checks }
}

export async function compare (ctx) {
  const { papers, signal, body, state } = ctx
  const ids = papers.map(p => p.id)
  const panel = h('section.rd-comparison')
  const pdf = reader(panel, ctx)
  body.append(panel)
  const [res, config] = await Promise.all([api.compareTemplates(true), api.aiSettings()])
  if (signal.aborted) return
  const chosen = res.templates.find(t => t.id === ctx.template) || res.templates.find(t => t.id === 'general')
  const template = chosen.id
  ctx.visit(chosen.name + ' · ' + ids.length + ' 篇文献')
  const prefs = state.compare[template] ||= { exclude: [], hidden: [], widths: {} }
  const paper = c => papers[ids.indexOf(c.paperId)]
  const selector = h('select.rd-select', { 'aria-label': '对比模板', title: chosen.desc,
    onchange: () => { ctx.setTemplate(selector.value); ctx.switchTo(ctx.paper.id, 'compare') } },
  res.templates.map(t => h('option', { value: t.id, selected: t.id === template }, t.name)))
  const actions = h('div.rd-line.rd-matrix-actions')
  const status = h('div.rd-line.rd-compare-status')
  const tableBox = h('div.rd-table-scroll')
  panel.append(h('header.rd-title', selector, actions), status, tableBox)
  if (papers.length < 2) {
    tableBox.append(h('div.rd-empty', icon('matrix', 32), h('h3', '再添加一篇文献'), muted(chosen.fields.join(' · ')),
      btn('选择文献', ctx.showPicker, 'plus', '.rd-solid')))
    return
  }
  const key = JSON.stringify(['compare', template, ...ids])
  async function load (generate, targets) {
    if (generate) {
      status.replaceChildren(busy('正在按篇提取，完成后自动保存'))
      actions.replaceChildren()
    } else tableBox.replaceChildren(busy('正在检索本地原句'))
    try {
      const res = await (generate ? job(key, () => api.deskCompare(ids, template, true, undefined, targets)) : api.deskCompare(ids, template, false, signal))
      if (!signal.aborted) render(res.result)
    } catch (err) { if (!signal.aborted) status.replaceChildren(problem(err, () => load(false))) }
  }
  let resizeColumns
  const observer = new ResizeObserver(() => resizeColumns?.())
  observer.observe(tableBox)
  signal.addEventListener('abort', () => observer.disconnect(), { once: true })
  function render ({ fields, columns }) {
    const enabled = new Set(fields.filter(f => !prefs.exclude.includes(f.key)).map(f => f.key))
    const hidden = new Set(prefs.hidden.filter(id => ids.includes(id)))
    if (ids.length - hidden.size < 2) hidden.clear()
    if (!enabled.size) enabled.add(fields[0].key)
    const rows = filter('筛选指标', 'rd-fields')
    const cols = filter('显示文献', 'rd-columns')
    const diff = btn('仅看差异', () => { prefs.only = !prefs.only; paint() }, null, '.rd-light',
      { title: '按文本差异筛选，不判断统计显著性' })
    let visible, shown
    const summarize = btn('综合分析', () => synthesis(ctx, shown, visible, template, config), 'deep', '.rd-light')
    const tsv = () => sheet(shown, visible, paper)
    actions.replaceChildren(rows.box, cols.box, diff, summarize,
      tool('复制表格', () => copy(tsv()), 'copy'), tool('导出 TSV 表格', () => save(chosen.name + '.tsv', '\uFEFF' + tsv()), 'save'))
    const info = muted('')
    const warning = h('div.rd-caution')
    status.replaceChildren(h('div', info, warning))
    fields.forEach(f => rows.checks.append(h('label', h('input', { type: 'checkbox', checked: enabled.has(f.key), onchange: e => {
      if (e.target.checked) enabled.add(f.key)
      else enabled.delete(f.key)
      paint()
    } }), f.label)))
    columns.forEach((c, i) => cols.checks.append(h('label', h('input', { type: 'checkbox', checked: !hidden.has(c.paperId), onchange: e => {
      if (e.target.checked) hidden.delete(c.paperId)
      else { hidden.add(c.paperId); if (prefs.pin === c.paperId) delete prefs.pin }
      paint()
    } }), tag(i), paper(c).title)))
    function paint () {
      shown = columns.filter(c => !hidden.has(c.paperId)).sort((a, b) =>
        Number(b.paperId === prefs.pin) - Number(a.paperId === prefs.pin))
      visible = fields.filter(f => enabled.has(f.key) && (!prefs.only || differs(shown, f.key)))
      prefs.hidden = [...hidden]
      prefs.exclude = fields.filter(f => !enabled.has(f.key)).map(f => f.key)
      ctx.save()
      diff.setAttribute('aria-pressed', String(!!prefs.only))
      summarize.disabled = !visible.length
      for (const el of rows.checks.querySelectorAll('input')) el.disabled = el.checked && enabled.size === 1
      for (const el of cols.checks.querySelectorAll('input')) el.disabled = el.checked && shown.length === 2
      const missingIds = shown.filter(c => ['local', 'failed'].includes(c.mode)).map(c => c.paperId)
      const missing = missingIds.length
      const failed = shown.filter(c => c.mode === 'failed').length
      status.querySelector('button')?.remove()
      if (missing) status.append(config.ready?.ready ? btn('AI 对比 · ' + missing + ' 篇', () => load(true, missingIds), 'deep', '.rd-solid',
        { title: '仅发送可见且尚未分析的文献文本、图注及已有解读。模型 ' + config.settings.model }) : setup())
      info.textContent = shown.length + ' 篇 · ' + visible.length + ' 项 · ' +
        (failed ? failed + ' 篇提取失败，回退到本地原句' : missing === shown.length ? '本地摘录' : '模型结果与本地线索') +
        ' · 底色标出与首列不同的文本，页码指向相关原句'
      const checks = fields.filter(f => ['medium', 'conditions', 'electrolyte', 'method', 'synthesis'].includes(f.key))
      warning.textContent = checks.some(f => differs(shown, f.key) || shown.some(c => !value(c, f.key) || /未报告|未提及/.test(value(c, f.key))))
        ? '方法或条件的描述有差异或缺失，请核对单位、介质和测试方法后再比较。' : ''
      const table = h('table.rd-table')
      table.style.minWidth = '0'
      const group = h('colgroup', h('col.rd-metrics'))
      const header = h('tr', h('th', { scope: 'col' }, '对比指标'))
      const pins = shown.length && shown[0].paperId === prefs.pin
      table.classList.toggle('rd-pinned', !!pins)
      const foldButtons = []
      function size () {
        let width = innerWidth <= 800 ? 90 : 128
        const rest = shown.filter(c => !prefs.widths[c.paperId]).length
        const fixed = shown.reduce((sum, c) => sum + (prefs.widths[c.paperId] || 0), 0)
        const auto = Math.max(260, (tableBox.clientWidth - width - fixed) / (rest || 1))
        shown.forEach((c, i) => {
          const w = prefs.widths[c.paperId] || auto
          group.children[i + 1].style.width = w + 'px'
          width += w
        })
        table.style.width = width + 'px'
        for (const [box, toggle] of foldButtons) toggle.hidden = box.classList.contains('clamped') && box.scrollHeight <= box.clientHeight + 1
      }
      for (const c of shown) {
        const p = paper(c)
        const pin = prefs.pin === p.id
        group.append(h('col'))
        const th = h('th', { scope: 'col' },
          h('div.rd-line', tag(ids.indexOf(p.id)), muted(short(p)),
            btn(pin ? '取消基准' : '设为基准', () => {
              if (pin) delete prefs.pin
              else prefs.pin = p.id
              paint()
              tableBox.scrollLeft = 0
            }, null, '.rd-link', { 'aria-pressed': String(pin) })),
          h('button.rd-col-title', { title: p.title, onclick: () => ctx.switchTo(p.id, 'deep') }, p.title),
          muted(['cached', 'generated'].includes(c.mode) ? 'AI 提取 · 已保存' : '本地摘录'))
        th.append(separator('调整列宽 ' + p.title, () => th.offsetWidth, w => {
          prefs.widths[p.id] = Math.round(Math.max(230, Math.min(880, w)))
          size()
          ctx.save()
        }, () => { delete prefs.widths[p.id]; size(); ctx.save() }))
        header.append(th)
      }
      const tbody = h('tbody')
      for (const f of visible) {
        const row = h('tr', h('th', { scope: 'row' }, f.label))
        for (const [i, c] of shown.entries()) {
          const src = c.sources[f.key]
          const text = value(c, f.key)
          const box = h('div.rd-cell', text.replaceAll('�', '〔缺字〕'))
          const cell = h('td', muted(cellLabel(c, f.key)), box)
          if (text.length > 140) {
            box.classList.add('clamped')
            const toggle = btn('展开', e => {
              e.currentTarget.textContent = box.classList.toggle('clamped') ? '展开' : '收起'
            }, null, '.rd-link')
            cell.append(toggle)
            foldButtons.push([box, toggle])
          }
          if (i && differs([shown[0], c], f.key)) cell.classList.add('rd-different')
          if (text.includes('�')) cell.append(h('div.rd-caution', '原文有缺字，请核对 PDF'))
          if (src?.page) cell.append(btn('相关原文 · 第 ' + src.page + ' 页',
            () => pdf.open(paper(c), src), 'jump', '.rd-link', { title: src.snippet }))
          row.append(cell)
        }
        tbody.append(row)
      }
      table.append(group, h('thead', header), tbody)
      tableBox.replaceChildren(table)
      if (!visible.length) tableBox.append(h('div.rd-empty', '当前指标没有文本差异'))
      resizeColumns = size
      size()
    }
    paint()
  }
  load(!!job(key))
  pdf.restore()
}
