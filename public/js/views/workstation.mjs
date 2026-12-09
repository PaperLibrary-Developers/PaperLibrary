import { h } from '../util.mjs'
import { api } from '../api.mjs'
import { go } from '../shell/app-api.mjs'
import { paperPicker } from './paper-pick.mjs'
import { deepHandler } from './deep.mjs'
import { compareHandler } from './compare.mjs'

const modes = { figures: '图表解读', deep: '深度分析', compare: '横向对比' }
const recentKey = 'paperlibrary.workstation.last.v1'
const button = (label, run, cls = '', props = {}) => h('button.btn.sm' + cls, { type: 'button', onclick: run, ...props }, label)
const hint = text => h('p.hint', { text })
const figName = f => (f.caption || '').match(/^(?:fig(?:ure)?\.?|scheme|chart|table|图|表)\s*S?\d+(?:[.-]\d+)?[a-z]?/i)?.[0] || ('图像 ' + f.figIndex)
const openPaper = (id, params) => go('paper/' + encodeURIComponent(id), params)
function recall () {
  try { return JSON.parse(sessionStorage.getItem(recentKey)) || {} } catch { return {} }
}

export async function workstationHandler (ctx) {
  const { outlet, params, isStale, signal } = ctx
  const ids = [...new Set((params.get('ids') || '').split(',').filter(Boolean))].slice(0, 8)
  const active = ids.includes(params.get('active')) ? params.get('active') : ids[0]
  const tab = Object.hasOwn(modes, params.get('tab')) ? params.get('tab') : 'figures'
  const figure = params.get('figure') || ''
  const pdfPage = params.get('pdfPage') || ''
  const state = { ids: ids.join(','), active, tab, figure, pdfPage }
  const navigate = updates => go('workstation', { ...state, ...updates })
  const select = item => navigate({ ids: [...ids, item.id], active: tab === 'compare' ? active : item.id, figure: '', pdfPage: '' })
  const picker = paperPicker({ actionLabel: '加入工作站', isPicked: x => ids.includes(x.id), onPick: select, limit: 6 })
  const source = h('div.ws-context')
  const chooser = h('details.ws-picker', { open: !ids.length },
    h('summary', ids.length ? '＋ 添加文献' : '选择文献'), picker.el)
  chooser.addEventListener('toggle', () => { if (chooser.open && ids.length) picker.load('') })
  const body = h('div.ws-body')
  const head = h('header.ws-head',
    h('div', h('div.ws-kicker', 'PAPERLIBRARY  /  READING DESK'), h('h1', '文献工作站'),
      hint('在同一处读图、核对原文和比较文献。')),
    h('div.ws-count', h('strong', String(ids.length).padStart(2, '0')), h('span', '篇文献')))
  const root = h('div.content.ws', head, source, ids.length < 8 ? chooser : null,
    ids.length ? h('nav.ws-modes', { 'aria-label': '工作站工具' },
      Object.entries(modes).map(([key, name]) => button(name, () => navigate({ tab: key }), tab === key ? '.primary' : '.ghost',
        { 'aria-pressed': String(tab === key) }))) : null, body)
  outlet.replaceChildren(root)

  if (!active) {
    const last = recall()
    if (last.ids) source.append(button('继续上次阅读', () => go('workstation', last)))
    picker.load('')
    return
  }
  const papers = await Promise.all(ids.map(id => api.getPaper(id, signal).then(r => r.paper).catch(() => null)))
  if (isStale()) return
  try { if (papers.some(Boolean)) sessionStorage.setItem(recentKey, JSON.stringify(state)) } catch {}
  const chips = ids.map((id, i) => h('div.ws-chip' + (id === active ? '.current' : ''),
    button(papers[i]?.title || '无法读取的文献', () => navigate({ active: id, figure: '', pdfPage: '' }), '.ghost',
      { 'aria-pressed': String(active === id), title: papers[i]?.title || id }),
    button('×', () => navigate({ ids: ids.filter(x => x !== id), ...(active === id ? { active: '', pdfPage: '', figure: '' } : {}) }),
      '.ghost', { 'aria-label': '移除 ' + (papers[i]?.title || id) })))
  source.replaceChildren(...chips)
  const paper = papers[ids.indexOf(active)]
  if (!paper) { body.replaceChildren(hint('文献未找到，可以移除后重新选择。')); return }
  const subctx = { ...ctx, outlet: body, params: new URLSearchParams(state), routeParams: { id: active }, embedded: true }
  if (tab === 'deep') { deepHandler(subctx); return }
  if (tab === 'compare') { compareHandler(subctx); return }

  body.textContent = '正在读取本地图表…'
  let figs
  try { figs = (await api.paperFigures(active, signal)).figures || [] } catch (e) {
    if (!isStale()) body.replaceChildren(hint(e.message))
    return
  }
  if (isStale()) return
  const openSource = () => openPaper(active, { pdfPage })
  if (!figs.length) {
    const msg = hint('可以从原文 PDF 提取图表，也可进入阅读器手动框选。提取在本机完成。')
    const extract = button('提取本篇图表', async () => {
      extract.disabled = true
      try {
        const r = await api.extractFigures(active, {})
        if (isStale()) return
        if (r.figures?.length) navigate({ figure: String(r.figures[0].id) })
        else msg.textContent = '没有找到可提取的图表。请打开原文，用框选识图查看。'
      } catch (e) { msg.textContent = e.message } finally { extract.disabled = false }
    })
    body.replaceChildren(h('section.ws-empty', h('h2', '本篇暂无图表'), msg, extract, ' ', button('打开原文', openSource)))
    return
  }

  const selectedFigure = figs.find(x => String(x.id) === figure)
  const f = selectedFigure || figs.find(item => item.hasImage && item.caption) || figs[0]
  const imageUrl = api.figureImageUrl(f.id)
  const strip = h('div.ws-strip', { 'aria-label': '选择图表' }, figs.map(item =>
    h('button.ws-thumb' + (item.id === f.id ? '.current' : ''), {
      type: 'button', onclick: () => navigate({ figure: item.id }), title: item.caption || figName(item),
      'aria-pressed': String(item.id === f.id)
    }, item.hasImage ? h('img', { src: api.figureImageUrl(item.id), alt: '', loading: 'lazy' }) : null, figName(item))))
  const readBox = h('div.ws-reading', { 'aria-live': 'polite' })
  const evidence = h('div.ws-evidence')
  const stage = h('section.ws-panel',
    h('div.ws-panelhead', h('h2', figName(f)), button('图在原文的位置 ↗', () => openPaper(active, { figure: f.id }), '.ghost')),
    h('div.ws-stage', f.hasImage ? h('a', { href: imageUrl, target: '_blank', rel: 'noopener', title: '查看原尺寸裁图' },
      h('img', { src: imageUrl, alt: f.caption || figName(f) })) : hint('本地图像文件缺失')),
    h('div.ws-caption', h('div.ws-label', '原文图注'), h('p', f.caption || '没有图注。')),
    button(pdfPage ? '回到阅读位置 · 第 ' + pdfPage + ' 页' : '打开 PDF 阅读器', openSource, '.ghost'))
  const aside = h('aside.ws-aside', h('section.ws-panel', h('div.ws-panelhead', h('h2', '图表解读')), readBox),
    h('section.ws-panel', h('div.ws-panelhead', h('h2', '正文如何引用这张图')), evidence))
  body.replaceChildren(strip, h('div.ws-grid', stage, aside))
  if (figure && !selectedFigure) body.prepend(hint('原先选中的图已不存在，当前显示本篇的另一张图。'))
  const thumb = strip.querySelector('.current')
  if (thumb) strip.scrollLeft = Math.max(0, thumb.offsetLeft - strip.offsetLeft - strip.clientWidth / 2)
  readBox.textContent = '正在读取本地记录…'
  evidence.textContent = '正在查找图号…'
  try {
    const p = await api.figureReading(active, f.id, signal)
    if (isStale()) return
    evidence.replaceChildren(...(p.evidence.length ? p.evidence.map(x =>
      h('div.ws-quote', button('PDF 第 ' + x.page + ' 页 ↗', () => openPaper(active, { pdfPage: x.page }), '.ghost'),
        h('p', x.snippet))) : [hint('没有找到明确引用该图号的正文，可回到 PDF 核对。')]))
    const display = reading => readBox.replaceChildren(h('div.ws-label', '已保存 · ' + (reading.model || '视觉模型')),
      h('div.ws-answer', { text: reading.text }))
    if (p.reading) { display(p.reading); return }
    const status = hint(p.ready ? '将发送当前裁图、标题、图注和下方原句。解读保存后，再次打开不会调用模型。' :
      (p.reason || '请先配置支持图片的模型').replace(/[。！]$/, '') + '。仍可在本地核对图注和正文。')
    const run = button('解读这张图', async () => {
      run.disabled = true
      run.textContent = '正在解读…'
      try {
        const res = await api.readFigure(active, f.id, p.revision)
        if (!isStale()) display(res.reading)
      } catch (e) {
        status.textContent = e.message
        run.disabled = false
        run.textContent = '重新尝试'
      }
    }, '.primary')
    readBox.replaceChildren(h('div.ws-label', p.ready ? '按需调用 · ' + p.model : '本地预览'), status,
      p.ready ? run : button('配置模型', () => go('settings')))
  } catch (e) {
    if (!isStale()) { readBox.textContent = e.message; evidence.textContent = '暂无可用原句。' }
  }
}
