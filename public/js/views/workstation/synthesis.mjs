import { api } from '../../api.mjs'
import { h } from '../../util.mjs'
import { render } from '../../markdown.mjs'
import { modal, btn, tool, copy, save, muted, busy, job, setup } from './ui.mjs'

export async function synthesis (ctx, columns, fields, template, config) {
  const ids = columns.map(c => c.paperId)
  const keys = fields.map(f => f.key)
  const panel = modal('综合分析', ctx.signal, '.rd-synthesis')
  const content = h('div.rd-modal-content')
  const result = h('div', busy('检查本地报告'))
  const titles = ids.map(id => ctx.papers.find(p => p.id === id).title)
  const key = JSON.stringify(['synthesis', ids, template, keys])
  content.append(h('div.rd-line', h('h2', '跨文献综合分析'), tool('关闭', () => panel.close(), 'close')),
    h('ol', titles.map(t => h('li', t))), muted(fields.map(f => f.label).join(' · ')), result)
  panel.append(content)
  async function load (generate) {
    if (generate) result.replaceChildren(busy('正在分析共同点、差异与可比性…'))
    try {
      const { report } = await (generate
        ? job(key, () => api.deskSynthesis(ids, template, keys, true))
        : api.deskSynthesis(ids, template, keys))
      if (!panel.open) return
      if (!report) {
        result.replaceChildren(muted('将发送以上标题、可见指标的已提取结果与相关原句。仅调用一次模型，不发送图片或个人备注。'),
          config.ready?.ready ? btn('生成综合分析', () => load(true), 'deep', '.rd-solid') : setup())
        return
      }
      const text = titles.map((t, i) => (i + 1) + '. ' + t).join('\n') + '\n\n' + report.text
      result.replaceChildren(h('div.rd-line', muted(report.model + ' · 模型推断，请核对原文'),
        tool('复制报告', () => copy(text), 'copy'), tool('导出报告', () => save('综合分析.md', text), 'save')),
      h('div.rd-answer', { html: render(report.text) }))
    } catch (err) { result.replaceChildren(muted(err.message)) }
  }
  await load(!!job(key))
}
