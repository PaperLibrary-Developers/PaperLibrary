import { h, toast } from '../../util.mjs'
import { api } from '../../api.mjs'
import { go } from '../../shell/app-api.mjs'
import { btn, tool, modal, muted, icon } from './ui.mjs'

const modes = { figures: ['图表解读', 'figures'], deep: ['深度分析', 'deep'], compare: ['横向对比', 'matrix'] }
const date = time => new Date(time).toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })
function resume (entry) {
  const { ids, tab, active, figure, template, workspace } = entry
  go('workstation', { ids, tab, active, figure, template, workspace })
}
export function projectDialog (signal, project, action, snapshot, changed) {
  const deleting = action === 'delete'
  const title = deleting ? '移除工作区' : action === 'rename' ? '重命名工作区' : '保存工作区'
  const dialog = modal(title, signal)
  const name = h('input.rd-name', { 'aria-label': '工作区名称', placeholder: '例如 主客体识别 · 组会研读',
    value: project?.name || '', maxlength: 100 })
  const status = muted(deleting ? '移除「' + project.name + '」的阅读快照。原文献、图片和分析记录都会保留。'
    : action === 'rename' ? '只修改工作区名称。'
      : '保存 ' + snapshot.ids.length + ' 篇文献的引用、阅读位置和对比设置，不复制 PDF。')
  const buttons = h('div.rd-line')
  async function submit (overwrite) {
    if (!deleting && !name.value.trim()) { name.focus(); return }
    const target = overwrite ? project : null
    buttons.querySelectorAll('button').forEach(b => { b.disabled = true })
    try {
      const result = await api.changeProject({ action, id: target?.id, revision: target?.revision, name: name.value.trim(), snapshot })
      if (signal.aborted) return
      dialog.close()
      changed(result.projects)
      toast(deleting ? '工作区已移除' : '工作区已保存')
    } catch (err) {
      status.textContent = err.message
      buttons.querySelectorAll('button').forEach(b => { b.disabled = false })
    }
  }
  buttons.append(btn('取消', () => dialog.close()))
  if (project && action === 'save') buttons.append(btn('另存为新工作区', () => submit(false), 'plus'))
  buttons.append(btn(deleting ? '确认移除' : action === 'rename' ? '确认重命名' : project ? '更新工作区' : '保存',
    () => submit(true), null, deleting ? '.rd-danger' : '.rd-solid'))
  dialog.append(h('div.rd-modal-content', h('h2', title), !deleting && name, status, buttons))
  if (!deleting) { name.focus(); name.select() }
}

export function home (ctx) {
  const { body, state, projects, signal, tab, picker, changed } = ctx
  const landing = h('div.rd-landing')
  const shelf = h('div.rd-home')
  const hero = h('header.rd-home-head', h('div', h('div.rd-byline', '文献工作站'), h('h2', '继续研读')),
    muted('已保存 ' + projects.length + ' 个工作区'))
  const cards = h('div.rd-home-cards')
  const last = state.last
  if (last?.ids) cards.append(h('button.rd-recent.rd-last', { onclick: () => resume(last) },
    h('div.rd-line', h('strong', icon(modes[last.tab][1]), '继续上次工作'), icon('right')),
    h('p', last.title), muted(modes[last.tab][0] + ' · ' + last.ids.split(',').length + ' 篇文献')))
  for (const project of projects) {
    const { snapshot } = project
    const open = () => go('workstation', { project: project.id })
    cards.append(h('article.rd-recent',
      h('div.rd-line', h('strong', icon(modes[snapshot.tab][1]), modes[snapshot.tab][0]),
        h('div.rd-line', tool('重命名 ' + project.name, () => projectDialog(signal, project, 'rename', null, changed), 'edit'),
          tool('移除 ' + project.name, () => projectDialog(signal, project, 'delete', null, changed), 'close'))),
      h('button.rd-open-project', { title: project.name, onclick: open }, project.name),
      muted(snapshot.ids.length + ' 篇文献 · ' + date(project.updatedAt))))
  }
  const library = h('a.rd-library-link', { href: '#/', title: '前往主页，在文件夹中勾选文献后打开工作站' },
    icon('home'), '从文献库打开', icon('jump', 14))
  const pickerBox = h('section.rd-home-panel', h('h3', library), picker)
  const recent = h('section.rd-home-panel', h('h3', icon('book'), '最近研读'))
  const tabs = h('div.rd-segments')
  const rows = h('div.rd-recent-list')
  function show (mode) {
    for (const b of tabs.children) b.setAttribute('aria-pressed', String(b.dataset.mode === mode))
    const entries = state.recent.filter(entry => entry.tab === mode).slice(0, 8)
    rows.replaceChildren(...entries.map(entry => h('button.rd-result', { onclick: () => resume(entry) },
      icon(modes[mode][1]), h('div', h('strong', entry.title),
        muted([entry.subtitle, date(entry.time)].filter(Boolean).join(' · '))))))
    if (!entries.length) rows.append(muted('暂无' + modes[mode][0] + '记录'))
  }
  for (const [mode, [label]] of Object.entries(modes)) tabs.append(btn(label, () => show(mode), null, '', { 'data-mode': mode }))
  show(tab)
  recent.append(tabs, rows)
  shelf.append(hero)
  if (cards.childElementCount) shelf.append(cards)
  else hero.querySelector('h2').textContent = '从一篇文献开始'
  shelf.append(h('div.rd-home-columns', pickerBox, recent))
  landing.append(shelf)
  body.append(landing)
}
