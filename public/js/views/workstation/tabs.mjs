import { h } from '../../util.mjs'
import { tag, tool, short } from './ui.mjs'

export function paperTabs (host, papers, current, select, close, reorder, add) {
  host.hidden = !papers.length
  host.classList.toggle('single', papers.length === 1)
  const strip = h('div.rd-strip')
  strip.onwheel = e => {
    if (!e.deltaX && strip.scrollWidth > strip.clientWidth) { e.preventDefault(); strip.scrollLeft += e.deltaY }
  }
  const menu = h('select', { 'aria-label': '所有打开的文献', onchange: e => select(e.target.value) })
  let dragged
  for (const [i, p] of papers.entries()) {
    const title = [p.title, (p.authors || []).join(', '), short(p), p.doi].filter(Boolean).join('\n')
    const item = h('div.rd-paper' + (p.id === current ? '.is-active' : ''), {
      draggable: 'true', ondragstart: e => { dragged = p.id; e.dataTransfer.setData('text/plain', p.id) },
      ondragover: e => { if (dragged) { e.preventDefault(); item.classList.add('over') } },
      ondragleave: () => item.classList.remove('over'),
      ondragend: () => { dragged = null; item.classList.remove('over') },
      ondrop: e => { e.preventDefault(); item.classList.remove('over'); if (dragged) reorder(dragged, p.id) },
      onauxclick: e => { if (e.button === 1) close(p.id) },
      onmousedown: e => { if (e.button === 1) e.preventDefault() }
    }, h('button.rd-pick', { title, 'aria-pressed': String(current === p.id), onclick: () => select(p.id),
      onkeydown: e => {
        if (e.altKey && ['ArrowLeft', 'ArrowRight'].includes(e.key)) {
          e.preventDefault()
          const to = papers[i + (e.key === 'ArrowLeft' ? -1 : 1)]
          if (to) { reorder(p.id, to.id); host.querySelector('.is-active .rd-pick')?.focus() }
        }
      } }, tag(i), h('strong', p.title)),
    tool('从工作站移除 ' + p.title, () => close(p.id), 'close', '.rd-remove'))
    strip.append(item)
    menu.append(h('option', { value: p.id, selected: p.id === current }, p.title))
  }
  const plus = tool('添加文献', add, 'plus', '.rd-add')
  plus.disabled = papers.length >= 8
  host.replaceChildren(strip, plus, h('label.rd-all', papers.length + ' / 8  ▾', menu))
  strip.querySelector('.is-active')?.scrollIntoView({ inline: 'nearest', block: 'nearest' })
}
