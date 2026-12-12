import { h, toast } from '../../util.mjs'
import { api } from '../../api.mjs'
import { btn, tool, modal, muted } from './ui.mjs'

export const imageUrl = f => api.figureImageUrl(f.id) + (f.location?.version ? '?crop=' + encodeURIComponent(f.location.version) : '')
export const label = f => f.location?.name || f.location?.number ||
  (f.caption || '').match(/^(?:fig(?:ure)?\.?|scheme|chart|table|图|表)\s*S?\d+(?:[.-]\d+)?[a-z]?/i)?.[0] || ('图像 ' + f.figIndex)

export function editCrop (ctx, paper, signal, url, region, original) {
  const replacing = original?.figureType === 'manual'
  const panel = modal(region ? '框选存图' : '编辑图片信息', signal, '.rd-region')
  const field = (name, value, maxlength) => h('input', { 'aria-label': name, placeholder: name, maxlength, value: value || '' })
  const loc = original?.location || {}
  const name = field('图片名称', loc.name, 150)
  const number = field('原文图号', loc.number, 60)
  const caption = h('textarea', { rows: 2, maxlength: 1000, placeholder: '例如 Fig. 3. …', 'aria-label': '选区图注' })
  caption.value = original?.caption || ''
  const note = h('textarea', { rows: 2, maxlength: 4000, 'aria-label': '个人备注', placeholder: '仅保存在本地' })
  note.value = loc.note || ''
  const status = muted('图号用于匹配正文。修改图片、图号或图注后，旧解读仅作参考。保存不会调用模型。')
  const actions = h('div.rd-line')
  async function submit (replace) {
    const body = { ...region, name: name.value, number: number.value, caption: caption.value, note: note.value }
    if (replace) Object.assign(body, { id: original.id, version: loc.version })
    const buttons = actions.querySelectorAll('button')
    buttons.forEach(b => { b.disabled = true })
    try {
      const { figure } = await api.saveFigureCrop(paper.id, body)
      if (signal.aborted || !panel.open) return
      panel.close()
      if (replace && region) delete ctx.view.images?.[original.id]
      ctx.switchTo(paper.id, 'figures', String(figure.id))
    } catch (err) { status.textContent = err.message; buttons.forEach(b => { b.disabled = false }) }
  }
  if (region && replacing) actions.append(btn('另存为新图片', () => submit(false), 'plus'))
  actions.append(btn(replacing ? (region ? '替换当前图片' : '保存修改') : '保存到图表',
    () => submit(replacing), 'save', '.rd-solid'))
  panel.append(h('div.rd-modal-content', h('div.rd-line',
    h('h2', (region ? '保存选区' : '编辑图片信息') + ' · 第 ' + (region || loc).page + ' 页'),
    tool('关闭', () => panel.close(), 'close')), h('img.rd-edit-preview', { src: url, alt: '选区预览' }),
  h('div.rd-line', h('label', '图片名称', name), h('label', '原文图号', number)),
  h('label', '图注', caption), h('label', '个人备注', note), status, actions))
  name.focus()
}

export function removeCrop (ctx, f) {
  const panel = modal('删除图片', ctx.signal)
  const status = muted('将从图表目录和画廊移除此图。保留 PDF 和已有解读缓存，删除后 10 秒内可撤销。')
  const remove = btn('确认删除', async () => {
    remove.disabled = true
    try {
      const { version, page, rect, name, number, note, pdfHash } = f.location
      await api.saveFigureCrop(ctx.paper.id, { id: f.id, version, action: 'delete' })
      if (ctx.signal.aborted) return
      panel.close()
      const undo = btn('撤销删除', async () => {
        undo.disabled = true
        try {
          const { figure } = await api.saveFigureCrop(ctx.paper.id, { page, rect, name, number, note, pdfHash, caption: f.caption })
          if (ctx.root.isConnected && ctx.root.dataset.mode === 'figures' && ctx.papers.some(p => p.id === ctx.paper.id)) ctx.switchTo(ctx.paper.id, 'figures', String(figure.id))
          banner.remove()
        } catch (err) { toast(err.message, 'warn'); undo.disabled = false }
      }, 'back', '.rd-link')
      const banner = h('div.rd-undo.rd-line', '已删除 ' + label(f), undo)
      ctx.root.append(banner)
      setTimeout(() => banner.remove(), 10000)
      ctx.switchTo(ctx.paper.id, 'figures')
    } catch (err) { status.textContent = err.message; remove.disabled = false }
  }, null, '.rd-danger')
  panel.append(h('div.rd-modal-content', h('h2', '删除「' + label(f) + '」？'), status,
    h('div.rd-line', btn('取消', () => panel.close()), remove)))
}

export function imageMenu (ctx, f, pdf, openSource, regenerate) {
  const menu = modal('图片操作', ctx.signal, '.rd-menu')
  const url = imageUrl(f)
  const content = h('div.rd-modal-content', h('div.rd-line', h('h2', label(f)), tool('关闭', () => menu.close(), 'close')))
  menu.append(content)
  function option (title, symbol, action, cls = '') {
    content.append(btn(title, async () => {
      menu.close()
      try { await action() } catch (err) { toast(err.message, 'warn') }
    }, symbol, cls))
  }
  const manual = f.figureType === 'manual'
  if (manual) option('编辑图片信息', 'edit', () => editCrop(ctx, ctx.paper, ctx.signal, url, null, f))
  if (ctx.paper.pdfExists) {
    option(manual ? '重新裁剪' : '另存修正版', 'crop', () => pdf.open(ctx.paper, f.location, f))
    option('定位原文', 'jump', openSource)
  }
  if (f.hasImage) {
    option('复制图片', 'copy', async () => {
      const img = await createImageBitmap(await (await fetch(url)).blob())
      const canvas = h('canvas', { width: img.width, height: img.height })
      canvas.getContext('2d').drawImage(img, 0, 0)
      img.close()
      const blob = await new Promise(resolve => canvas.toBlob(resolve))
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })])
      toast('图片已复制')
    })
    option('另存为图片', 'save', () => h('a', { href: url, download: label(f) + '.png' }).click())
  }
  if (regenerate) option('重新解读…', 'deep', regenerate)
  if (manual) option('删除图片', 'close', () => removeCrop(ctx, f), '.rd-danger')
}
