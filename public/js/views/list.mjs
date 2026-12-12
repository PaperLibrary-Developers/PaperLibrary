/* 书库主页（文件夹卡片网格）与文献列表页（子文件夹卡片 / 全部文献 / 我的收藏） */
import * as util from '../util.mjs'
import * as components from '../components.mjs'
import { api } from '../api.mjs'
import { getState } from '../state/store.mjs'
import { applyQueryFromUrl, effectiveQuery, filterByTag, go, queryToParams, refreshMeta, rememberTitles, setHash } from '../shell/app-api.mjs'
import * as foldersUi from '../folders.mjs'
import { collectionHeader, endnoteExportButton, refreshCollections } from '../endnote.mjs'
import { svgIcon, tahoeFolderSvg } from '../icons.mjs'

  const { h, toast, confirmDialog } = util
  const { paperCard, paperRow } = components

  /**
   * 文献勾选状态。
   * 放在模块级：切视图、改筛选、翻页都不会清，只在真的离开书库面板时由 resetListBatch 清空。
   */
  let selectedPapers = new Set()

  /** 大号文件夹 / 未分类 SVG 图标（用于文件夹主页卡片） */
  function bigFolderSvg (kind) {
    if (kind === 'folder') {
      const classic =
        '<svg class="fld-svg-classic" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" ' +
        'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<path d="M3 6.5A2.2 2.2 0 0 1 5.2 4.3h4.2l2.1 2.5h7.3A2.2 2.2 0 0 1 21 9v8.8a2.2 2.2 0 0 1-2.2 2.2H5.2A2.2 2.2 0 0 1 3 17.8z"/></svg>'
      return h('span.fld-home-ico-svg', { html: classic + tahoeFolderSvg() })
    }
    const body = kind === 'stack'
      ? '<rect x="4.5" y="4" width="15" height="4" rx="1.4"/>' +
        '<rect x="3.5" y="10" width="17" height="4" rx="1.4"/>' +
        '<rect x="2.5" y="16" width="19" height="4.5" rx="1.4"/>'
      : '<path d="M12 5v14M5 12h14"/>'
    return h('span.fld-home-ico-svg', {
      html: '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" ' +
        'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + body + '</svg>'
    })
  }

  function findNodeByPath (nodes, targetPath) {
    for (const node of nodes || []) {
      if (node.path === targetPath) return node
      if (node.children && node.children.length) {
        const found = findNodeByPath(node.children, targetPath)
        if (found) return found
      }
    }
    return null
  }

  /**
   * 「空库」的起步板：三条真实可用的入库路径，点整张卡片就能去对应页面。
   */
  function emptyStart () {
    const way = (icon, no, title, desc, goText, onclick) => h('button.start-way', {
      type: 'button',
      onclick
    },
      h('div.start-way-ico', icon),
      h('div.start-way-h', h('span.n', no + ' '), title),
      h('div.start-way-d', desc),
      h('div.start-go', goText + ' →')
    )

    const cap = (icon, title, desc) => h('div.start-cap',
      h('span.start-cap-ico', icon),
      h('span.start-cap-t', title),
      h('span.start-cap-d', desc)
    )

    return h('div.start',
      h('div.start-mark', h('img', { src: '/paperlibrary-mark.png', alt: '', draggable: 'false' })),
      h('h2.start-title', '欢迎使用 PaperLibrary'),
      h('p.start-sub', '当前文献库还没有文献。挑一种方式开始，半分钟就能建好第一条：'),
      h('div.start-ways',
        way('📥', '方式一', '直接拖入 PDF',
          '把下载好的 PDF 拖进新建页的虚线框，题录与正文自动解析，一次可以拖多篇。',
          '去新建页', () => go('#/new')),
        way('🗂', '方式二', '放进文件夹后扫描',
          '把已分类的 PDF 放进 data/article/papers/ 下的子文件夹，重新扫描后按目录入库。直接放在根目录的 PDF 归入未分类。',
          '打开扫描', () => go('#/settings?panel=assets-pdf')),
        way('🔗', '方式三', '粘贴 DOI 抓题录',
          '还没下载原文也行：粘一个 DOI 回车，标题、作者、期刊、摘要自动补齐。',
          '去粘贴 DOI', () => go('#/new'))
      ),
      h('div.start-caps',
        cap('🔍', '题录 + 全文检索', '中英混搜、#标签、字段与布尔'),
        cap('🤖', 'AI 总结与对话', '配了模型即可用'),
        cap('🖼', '图表画廊', '按图注跨文献找图'),
        cap('📊', '横向对比', '2–8 篇按模板出表')
      )
    )
  }

  /** 离开列表页时清掉（app.js 里的页面切换会调），免得勾选跟着跑到别的页面 */
  function resetListBatch () {
    selectedPapers = new Set()
  }

  /** 新建文件夹弹窗（可指定父目录） */
  async function promptCreateFolder (parent) {
    const name = await foldersUi.askName({
      title: parent ? '在「' + foldersUi.labelOf(parent) + '」下新建子文件夹' : '新建文件夹',
      label: '文件夹名',
      placeholder: parent ? '例如：自旋与磁场' : '例如：电催化'
    })
    if (!name) return null
    return foldersUi.createFolder(parent || '', name)
  }

  /* ==================== 文件夹主页（#/ 默认视图） ==================== */

  function renderFolderHomeView (ctx) {
    const { outlet, isStale, signal } = ctx
    const host = h('div.content')
    outlet.replaceChildren(host)
    let latestLoad = 0

    async function paint () {
      const request = ++latestLoad
      let data
      try {
        data = await foldersUi.load()
      } catch (err) {
        if (isStale() || request !== latestLoad) return
        host.replaceChildren(h('div.empty',
          h('div.big', '读取文件夹失败'),
          h('p', { text: err.message }),
          h('button.btn', { type: 'button', onclick: paint }, '重试')))
        return
      }
      if (isStale() || request !== latestLoad) return

      const nodes = foldersUi.buildTree(data)
      const total = data.total || 0
      const rootCount = data.rootCount || 0

      // 真正的空库（0 篇文献且 0 个文件夹）：仍展示新手起步板
      if (total === 0 && nodes.length === 0) {
        host.replaceChildren(emptyStart())
        return
      }

      const subText = nodes.length
        ? `选择一个分类文件夹进入查看文献 · 共 ${nodes.length} 个一级分类，${total} 篇文献`
        : `还没有建立分类文件夹 · 共 ${total} 篇文献在未分类中，可先新建分类或点下方卡片整理`

      const head = h('div.fld-home-head',
        h('div.fld-home-heading',
          h('h1.fld-home-title', '主页'),
          h('p.fld-home-sub', subText)
        ),
        h('div.fld-home-actions',
          h('button.btn.sm', {
            type: 'button',
            onclick: async () => { await promptCreateFolder('') }
          }, h('span.btn-ico.is-svg', { html: svgIcon('plus', 14, 2) }), '新建文件夹'),
          h('button.btn.sm', {
            type: 'button',
            onclick: () => foldersUi.openFolderManager()
          }, h('span.btn-ico.is-svg', { html: svgIcon('settings', 14, 1.75) }), '管理文件夹')
        )
      )

      const cards = nodes.map(node => {
        const kids = node.children || []
        const previewKids = kids.slice(0, 4).map(k => h('span.fld-home-kid', { title: k.name }, k.name))
        if (kids.length > 4) previewKids.push(h('span.fld-home-kid.is-more', `+${kids.length - 4}`))
        return h('button.fld-home-card', {
          type: 'button',
          title: `进入「${node.name}」`,
          onclick: () => foldersUi.navTo(node.path)
        },
          h('div.fld-home-card-top',
            h('div.fld-home-ico', bigFolderSvg('folder')),
            h('span.fld-home-count', `${node.countDeep} 篇`)
          ),
          kids.length
            ? h('div.fld-home-name', node.name)
            : h('div.fld-home-name-row',
              h('div.fld-home-name', node.name),
              h('span.fld-home-enter', '进入 →')
            ),
          kids.length
            ? h('div.fld-home-meta',
              h('span', `含 ${kids.length} 个子文件夹`),
              h('span.fld-home-enter', '进入 →')
            )
            : null,
          kids.length ? h('div.fld-home-kids', previewKids) : null
        )
      })

      // 只要有未分类文献就默认展示独立虚线样式的「未分类」卡片
      if (rootCount > 0) {
        cards.push(h('button.fld-home-card.fld-home-card--uncat', {
          type: 'button',
          title: '查看尚未归入文件夹的文献，可批量移动整理',
          onclick: () => foldersUi.navTo('')
        },
          h('div.fld-home-card-top',
            h('div.fld-home-ico.is-muted', bigFolderSvg('stack')),
            h('span.fld-home-count.is-muted', `${rootCount} 篇`)
          ),
          h('div.fld-home-name', foldersUi.ROOT_LABEL),
          h('div.fld-home-meta',
            h('span', '尚未归入文件夹，点进可批量归类'),
            h('span.fld-home-enter', '整理 →')
          )
        ))
      }

      // 还没有任何分类文件夹时，附带一张温和的新建入口卡，避免页面只孤零零留一张未分类
      if (!nodes.length) {
        cards.push(h('button.fld-home-card.fld-home-card--new', {
          type: 'button',
          onclick: async () => { await promptCreateFolder('') }
        },
          h('div.fld-home-card-top',
            h('div.fld-home-ico', bigFolderSvg('plus'))
          ),
          h('div.fld-home-name', '新建第一个分类文件夹'),
          h('div.fld-home-meta',
            h('span', '按课题、方向或项目建立目录，支持多级子文件夹'),
            h('span.fld-home-enter', '新建 →')
          )
        ))
      }

      host.replaceChildren(head, h('div.fld-home-grid', cards))
    }

    const onChanged = () => { if (!isStale()) paint() }
    document.addEventListener('folders:changed', onChanged, { signal })
    paint()
  }

  /* ==================== 主路由处理器 ==================== */

  function listHandler (ctx) {
    const { outlet, params, isStale, signal } = ctx
    applyQueryFromUrl(params)
    const state = getState()
    const listRoute = ctx.path === '/all' ? 'all' : (ctx.path === '/starred' ? 'starred' : '')
    // 「我的收藏」是一个独立地址（#/starred），进来自动只看收藏
    if (ctx.path === '/starred') state.query.starred = true
    if (ctx.path === '/all') {
      state.query.folder = null
      state.query.deep = false
    }

    /** 判断当前有没有任何筛选条件（关键词、标签、类型、收藏、目录） */
    function hasAnyFilter (q) {
      const query = q || state.query
      return !!(query.q || (query.tags || []).length || (query.extraTags || []).length ||
        (query.type && query.type !== 'all') || query.starred || query.folder != null || query.collection)
    }

    /** 除文件夹本身之外的额外筛选条件 */
    function hasExtraFilter (q) {
      const query = q || state.query
      return !!(query.q || (query.tags || []).length || (query.extraTags || []).length ||
        (query.type && query.type !== 'all') || query.starred)
    }

    // 主页（#/）且无任何筛选/目录参数 → 展示「文件夹主页」卡片网格
    if (ctx.path === '/' && !hasAnyFilter(state.query)) {
      renderFolderHomeView(ctx)
      return
    }

    const folderBar = h('div', { id: 'list-folder', hidden: true })
    const collectionBar = h('div')
    const childrenBox = h('section.fld-children', { hidden: true, 'aria-label': '子文件夹' })
    const bar = h('div', { id: 'list-bar', style: { marginBottom: '14px', display: 'grid', gap: '10px' } })
    const selectionBar = h('div.bulkbar', { role: 'group', 'aria-label': '文献选择', tabindex: '-1' })
    const results = h('div', { id: 'list-results' })
    const pager = h('div', { id: 'list-pager' })
    const content = h('div.content', collectionBar, folderBar, childrenBox, bar, selectionBar, results, pager)
    outlet.replaceChildren(content)

    let items = []
    let lastSelectedId = null
    let loading = false
    let folderNode = null
    const selected = selectedPapers
    function clearSelected () {
      selected.clear()
      lastSelectedId = null
    }
    const selectAll = h('button.seg-part', { type: 'button', disabled: true, onclick: () => {
      for (const item of items) selected.add(item.id)
      updateSelection()
    } }, '全选')
    const clearSelection = h('button.seg-part', { type: 'button', title: '取消所有已勾选文献', disabled: true, onclick: () => {
      clearSelected()
      updateSelection()
    } }, '全不选')
    const selectionStatus = h('span.bulk-count', { role: 'status' })
    const selectionActions = h('div.bulk-actions')
    selectionBar.replaceChildren(h('div.seg-btn', { role: 'group', 'aria-label': '全选或全不选' }, selectAll, clearSelection),
      selectionStatus, selectionActions)

    function renderFolderChrome () {
      const current = state.query.folder
      if (current == null) return

      const segments = current ? current.split('/') : [foldersUi.ROOT_LABEL]
      const crumbs = [
        h('button.fld-crumb', { type: 'button', title: '回到主页', onclick: () => go('') }, '主页')
      ]
      segments.forEach((name, idx) => {
        crumbs.push(h('span.fld-crumb-sep', '/'))
        if (idx === segments.length - 1) {
          crumbs.push(h('span.fld-crumb.current', { 'aria-current': 'location', title: name }, name))
        } else {
          const path = segments.slice(0, idx + 1).join('/')
          crumbs.push(h('button.fld-crumb', { type: 'button', title: name, onclick: () => foldersUi.navTo(path) }, name))
        }
      })

      const children = folderNode?.children || []
      const deepToggle = current && (children.length || state.query.deep)
        ? h('label.fld-deep', h('input', {
          type: 'checkbox',
          checked: state.query.deep,
          onchange: ev => {
            state.query.deep = ev.target.checked
            state.query.page = 1
            setHash(listRoute, queryToParams())
          }
        }), '含子文件夹')
        : null
      const rightAction = current
        ? h('button.btn.sm.ghost', {
          type: 'button',
          title: '在当前目录下新建子文件夹',
          onclick: () => promptCreateFolder(current)
        }, '＋ 新建子文件夹')
        : h('span.fld-crumbs-tip', '勾选下方文献后可批量移入文件夹')

      folderBar.hidden = false
      folderBar.replaceChildren(h('div.fld-crumbs',
        h('button.btn.sm.fld-back-btn', {
          type: 'button', title: '返回主页', onclick: () => go('')
        }, '← 主页'),
        h('span.fld-crumbs-div', { 'aria-hidden': 'true' }, '|'),
        h('span.fld-crumbs-ico', { 'aria-hidden': 'true' }, '📂'),
        ...crumbs,
        h('span', { style: { flex: '1 1 auto' } }),
        deepToggle,
        rightAction
      ))

      childrenBox.hidden = children.length === 0
      if (!children.length) {
        childrenBox.replaceChildren()
        return
      }
      childrenBox.replaceChildren(
        h('div.fld-children-title', '子文件夹'),
        h('div.fld-children-grid', children.map(folder => h('button.fld-child', {
          type: 'button', title: folder.path, 'data-path': folder.path,
          onclick: () => foldersUi.navTo(folder.path)
        },
          components.folderGlyph('fld-child-icon'),
          h('span.fld-name', folder.name),
          h('span.fld-count', folder.countDeep + ' 篇')
        )))
      )
    }

    /* ---------- 顶部筛选条 ---------- */

    function renderBar (info) {
      const q = state.query
      const typeSelect = h('select.select', {
        title: '按类型筛选',
        onchange: ev => { state.query.type = ev.target.value; state.query.page = 1; setHash(listRoute, queryToParams()) }
      },
        h('option', { value: 'all', selected: q.type === 'all' }, '全部类型'),
        ...Object.entries(util.TYPE_LABELS).map(([key, label]) =>
          h('option', { value: key, selected: q.type === key }, label))
      )
      const collectionQuery = q.collection ? h('input.input', {
        type: 'search', 'aria-label': '在此列表中检索', placeholder: '在此列表中检索', value: q.qRaw || ''
      }) : null
      const collectionSearch = collectionQuery ? h('form.endnote-form', { onsubmit: event => {
        event.preventDefault()
        const next = queryToParams()
        setHash(listRoute, { ...next, q: collectionQuery.value, page: '' })
      } }, collectionQuery, h('button.btn.sm', { type: 'submit' }, '检索')) : null
      const starToggle = h('button.btn.sm' + (q.starred ? '.primary' : ''), {
        type: 'button',
        title: q.starred ? '取消只看收藏' : '只看我收藏的',
        onclick: () => {
          state.query.starred = !state.query.starred
          state.query.page = 1
          const nextRoute = q.collection ? 'all' : (state.query.starred ? 'starred' : (state.query.folder != null ? '' : 'all'))
          setHash(nextRoute, queryToParams())
        }
      }, (q.starred ? '★' : '☆') + ' 收藏')

      const tagChips = q.tags.map(tag => h('button.tag-chip.active', {
        type: 'button',
        title: '移除该筛选',
        onclick: () => {
          state.query.tags = state.query.tags.filter(t => t !== tag)
          state.query.page = 1
          setHash(listRoute, queryToParams())
        }
      }, tag, h('span.n', '×')))

      const summary = []
      const showCount = hasAnyFilter(q) || ctx.path === '/all'
      if (!info) {
        summary.push('正在读取…')
      } else if (showCount) {
        if (ctx.path === '/all' && !q.collection && !hasExtraFilter(q)) summary.push(`全部文献 · 共 ${info.total} 条`)
        else summary.push(`${info.total} 条结果`)
        if (q.q) summary.push(`关键词「${q.q}」`)
        if (info.pageCount > 1) summary.push(`第 ${info.page} / ${info.pageCount} 页`)
      }

      const showReset = state.query.folder != null || q.collection ? hasExtraFilter(q) : hasAnyFilter(q)
      const resetBtn = showReset
        ? h('button.btn.sm.ghost', {
          type: 'button',
          onclick: () => {
            const keepFolder = state.query.folder
            const keepDeep = state.query.deep
            state.query = {
              q: '', qRaw: '', tags: [], extraTags: [], type: 'all', starred: false,
              sort: state.query.sort, page: 1,
              folder: keepFolder, deep: keepDeep, collection: q.collection
            }
            const nextRoute = keepFolder != null ? '' : (ctx.path === '/all' || ctx.path === '/starred' ? 'all' : '')
            setHash(nextRoute, queryToParams())
          }
        }, '清空筛选')
        : null

      if (info && info.total === 0 && !hasAnyFilter(q) && !q.q && ctx.path !== '/all') {
        util.replace(bar)
        bar.style.display = 'none'
        return
      }
      bar.style.display = ''
      util.replace(bar,
        collectionSearch,
        h('div.list-bar',
          h('span.list-summary', { text: summary.join(' · ') }),
          h('span', { style: { flex: '1 1 auto' } }),
          h('div.list-controls', typeSelect, starToggle, resetBtn)
        ),
        tagChips.length ? h('div', { style: { display: 'flex', gap: '5px', flexWrap: 'wrap', alignItems: 'center' } },
          h('span', { style: { fontSize: '12.5px', color: 'var(--faint)' } }, '标签筛选：'), tagChips) : null
      )
    }

    /* ---------- 结果区 ---------- */

    function renderResults () {
      renderBulkBar()
      if (loading) {
        results.replaceChildren(h('div.empty', h('div.big', '正在检索…')))
        return
      }
      if (!items.length) {
        const q = state.query
        if (!hasAnyFilter(q)) {
          results.replaceChildren(emptyStart())
          return
        }
        // 目录「仅当前目录直属」下无直属文献，但子文件夹里有文献 → 给出友好引导
        if (q.folder && !q.deep && !hasExtraFilter(q)) {
          const curNode = folderNode
          if (curNode && curNode.countDeep > 0) {
            results.replaceChildren(h('div.empty.fld-empty-result',
              h('div.big.fld-empty-heading',
                h('span.fld-name', { title: curNode.name }, `「${curNode.name}」`),
                h('span', '当前目录暂无直属文献')),
              h('p', { text: `它的子文件夹中共有 ${curNode.countDeep} 篇文献，可点上方子文件夹卡片查看，或展开当前目录的全部文献。` }),
              h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap', justifyContent: 'center' } },
                h('button.btn.primary', {
                  type: 'button',
                  onclick: () => foldersUi.navTo(q.folder, { deep: true })
                }, `查看全部（含子目录 ${curNode.countDeep} 篇）`),
                h('button.btn', { type: 'button', onclick: () => go('#/new') }, '＋ 新增文献')
              )
            ))
            return
          }
        }
        if (q.collection && !hasExtraFilter(q)) {
          results.replaceChildren(h('div.empty', h('div.big', '这个分组里还没有文献')))
          return
        }
        results.replaceChildren(h('div.empty',
          h('div.big', q.folder != null && !hasExtraFilter(q) ? '这个文件夹里还没有文献' : '没有匹配的文献'),
          h('p', { text: q.folder != null && !hasExtraFilter(q) ? '可以新增文献导入到这里，或把其他文献移动到此文件夹。' : '试试换个关键词，或清空筛选条件。' }),
          h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap', justifyContent: 'center' } },
            h('button.btn.primary', { type: 'button', onclick: () => { go('#/new') } }, '＋ 新增文献'),
            hasExtraFilter(q) ? h('button.btn', {
              type: 'button',
              onclick: () => {
                const keepFolder = state.query.folder
                const keepDeep = state.query.deep
                state.query = {
                  q: '', qRaw: '', tags: [], extraTags: [], type: 'all', starred: false,
                  sort: state.query.sort, page: 1, folder: keepFolder, deep: keepDeep, collection: q.collection
                }
                setHash(keepFolder != null ? '' : (ctx.path === '/all' || ctx.path === '/starred' ? 'all' : ''), queryToParams())
              }
            }, '清空筛选') : null
          )
        ))
        return
      }
      const common = {
        onTag: tag => {
          if (filterByTag) filterByTag(tag, { resetType: true, resetStarred: true })
        },
        onFolder: paper => changeFolder(paper),
        onSelect: (id, checked, meta) => {
          const shift = !!(meta && meta.shiftKey)
          if (shift && lastSelectedId && lastSelectedId !== id) {
            const ids = items.map(item => item.id)
            const a = ids.indexOf(lastSelectedId)
            const b = ids.indexOf(id)
            if (a >= 0 && b >= 0) {
              const [start, end] = a < b ? [a, b] : [b, a]
              for (let idx = start; idx <= end; idx++) {
                if (checked) selected.add(ids[idx])
                else selected.delete(ids[idx])
              }
              lastSelectedId = id
              updateSelection()
              return
            }
          }
          if (checked) selected.add(id)
          else selected.delete(id)
          lastSelectedId = id
          updateSelection()
        }
      }
      if (state.prefs.view === 'rows') {
        results.replaceChildren(h('div.rows', items.map(item =>
          paperRow(item, Object.assign({}, common, { selected: selected.has(item.id) })))))
      } else {
        results.replaceChildren(h('div.cards', items.map(item =>
          paperCard(item, Object.assign({}, common, { selected: selected.has(item.id) })))))
      }
    }

    function changeFolder (paper) {
      foldersUi.openFolderPicker({
        current: paper.folder || '',
        onPick: async path => {
          if ((paper.folder || '') === path) {
            toast('分类没有变化')
            return
          }
          try {
            await api.movePapers([paper.id], path)
            foldersUi.notifyChanged()
            toast('已移到「' + (path ? path.split('/').pop() : foldersUi.ROOT_LABEL) + '」')
            load()
          } catch (err) {
            toast('移动失败：' + (err && err.message ? err.message : err))
          }
        }
      })
    }

    function moveSelectedToFolder () {
      const ids = [...selected]
      if (!ids.length) return
      const refresh = () => { renderBar(lastInfo); renderResults() }
      foldersUi.openFolderPicker({
        current: getState().query.folder || '',
        onPick: async path => {
          const where = path ? path.split('/').pop() : foldersUi.ROOT_LABEL
          const known = items.filter(i => selected.has(i.id))
          if (known.length === ids.length && known.every(i => (i.folder || '') === path)) {
            toast('这些文献已经在「' + where + '」里，没有移动', 'warn')
            clearSelected()
            refresh()
            return
          }
          try {
            const res = await api.movePapers(ids, path)
            const moved = res && typeof res.moved === 'number' ? res.moved : ids.length
            if (!moved) {
              toast('这些文献已经在「' + where + '」里，没有移动', 'warn')
              clearSelected()
              refresh()
              return
            }
            toast('已把 ' + moved + ' 篇移到「' + where + '」')
            clearSelected()
            foldersUi.notifyChanged()
            refreshMeta().then(() => load()).catch(() => load())
          } catch (err) {
            toast('移动失败：' + (err && err.message ? err.message : err), 'error')
          }
        }
      })
    }

    function openBulkTagDialog (opener) {
      const targetIds = [...selected]
      if (!targetIds.length) return
      const tagControl = components.tagInput([], {
        placeholder: '输入标签后按回车；粘贴「a, b, c」会一次加三个',
        suggestions: (getState().tags || []).slice(0, 16)
      })
      const input = tagControl.querySelector('input')
      input.setAttribute('aria-label', '要添加的标签')
      input.autofocus = true
      const status = h('p.hint.bulk-tag-status', { role: 'status' })
      let submitting = false

      const focusList = () => {
        if (signal?.aborted || isStale()) return
        // 加标签后（或后台刷新列表时）原按钮可能已被重绘。
        const target = opener.isConnected ? opener
          : selectionActions.querySelector('[data-bulk-tags]') || (!selectAll.disabled ? selectAll : selectionBar)
        target.focus({ preventScroll: true })
      }
      const close = () => {
        if (!dialog.open) return
        dialog.close()
        dialog.remove()
        signal?.removeEventListener('abort', close)
        focusList()
      }
      const cancelBtn = h('button.btn', { type: 'button', onclick: close }, '取消')
      const okBtn = h('button.btn.primary', {
        type: 'button',
        onclick: async () => {
          if (submitting) return
          const tags = tagControl.getTags()
          if (!tags.length) {
            status.textContent = '请先输入或选择至少一个标签'
            input.focus()
            return
          }
          submitting = true
          okBtn.disabled = tagControl.inert = true
          cancelBtn.textContent = '关闭'
          cancelBtn.focus()
          status.textContent = '正在添加标签，关闭窗口不会撤销已提交的操作。'
          try {
            await api.bulk(targetIds, { tags })
            if (isStale()) return
            const focusInActions = selectionActions.contains(document.activeElement)
            for (const id of targetIds) selected.delete(id)
            updateSelection()
            if (dialog.open) close()
            else if (focusInActions) focusList()
            toast(`已为 ${targetIds.length} 篇文献添加标签`)
            refreshMeta()
            load({ background: true })
          } catch (err) {
            submitting = false
            okBtn.disabled = tagControl.inert = false
            cancelBtn.textContent = '取消'
            status.textContent = err.message || '添加失败，请重试'
            if (!dialog.open && !isStale()) toast(status.textContent, 'error')
          }
        }
      }, '添加标签')
      const dialog = h('dialog.modal.bulk-tag-dialog', {
        'aria-label': '批量添加标签',
        oncancel: ev => { ev.preventDefault(); close() },
        onclick: ev => {
          // 原生 ::backdrop 的点击目标是 dialog 本身；留白区域不应关闭编辑器。
          if (ev.target === dialog && !submitting) {
            const r = dialog.getBoundingClientRect()
            if (ev.clientX < r.left || ev.clientX >= r.right || ev.clientY < r.top || ev.clientY >= r.bottom) close()
          } else if (dialog.open && !dialog.contains(document.activeElement)) {
            // 当前焦点所在的标签移除按钮被删掉了。
            input.focus()
          }
        },
        onkeydown: ev => {
          // 原生模态使背景元素 inert，但键盘事件仍会冒泡至文档级快捷键。
          ev.stopPropagation()
          if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') ev.preventDefault()
          if (ev.key !== 'Tab') return
          const controls = [...dialog.querySelectorAll('input:enabled, button:enabled')].filter(el => !el.closest('[inert]'))
          const first = controls[0], last = controls[controls.length - 1]
          if (ev.shiftKey ? document.activeElement === first : document.activeElement === last) {
            ev.preventDefault()
            const next = ev.shiftKey ? last : first
            next.focus()
          }
        }
      },
        h('h3', `给选中的 ${targetIds.length} 篇文献添加标签`),
        h('div.hint', '新标签会并入每篇文献已有的标签，不会覆盖原有标签。'),
        tagControl, status,
        h('div.actions', cancelBtn, okBtn)
      )
      document.body.appendChild(dialog)
      dialog.showModal()
      signal?.addEventListener('abort', close, { once: true })
    }

    function updateSelection () {
      if (!selected.size) lastSelectedId = null
      for (const checkbox of results.querySelectorAll('input[data-paper-check]')) {
        checkbox.checked = selected.has(checkbox.dataset.paperCheck)
        checkbox.closest('.card, .row-item').classList.toggle('selected', checkbox.checked)
      }
      renderBulkBar()
    }

    function renderBulkBar () {
      const pageIds = loading ? [] : items.map(i => i.id)
      const offPage = selected.size - pageIds.filter(id => selected.has(id)).length
      selectAll.disabled = pageIds.every(id => selected.has(id))
      selectAll.title = pageIds.length ? `全选本页 ${pageIds.length} 条` : '本页没有文献'
      clearSelection.disabled = !selected.size
      selectionStatus.textContent = selected.size
        ? `已选 ${selected.size} 条` + (offPage ? `（${offPage} 条不在本页）` : '') : ''
      if (!selected.size) {
        selectionActions.replaceChildren()
        return
      }
      const action = (label, opts) => h('button.btn.sm' + (opts.danger ? '.danger' : ''), {
        type: 'button',
        title: opts.title || label,
        ...opts.attrs,
        onclick: opts.run
      }, label)

      const overLimit = selected.size > 8
      selectionActions.replaceChildren(
        h('button.btn.sm.primary', {
          type: 'button', disabled: overLimit,
          title: overLimit ? '工作站一次最多打开 8 篇文献' : '在文献工作站打开所选文献',
          onclick: () => go('workstation', { ids: [...selected] })
        }, h('span.btn-ico.is-svg', { html: svgIcon('grid', 14) }), overLimit ? '文献工作站（最多 8 篇）' : '文献工作站'),
        endnoteExportButton([...selected]),
        ...(selected.size >= 2 && selected.size <= 8
          ? [action('⇄ 横向对比', {
            title: '把选中的 2–8 篇文献带进横向对比',
            run: () => go('workstation', { ids: [...selected], tab: 'compare' })
          })]
          : []),
        action('加标签', {
          title: '给选中的文献批量添加标签',
          attrs: { 'data-bulk-tags': true },
          run: ev => openBulkTagDialog(ev.currentTarget)
        }),
        action('★ 收藏', {
          title: '把选中的文献加入收藏（再点一次可取消）',
          run: async () => {
            try {
              const onPage = items.filter(i => selected.has(i.id))
              const allStarred = onPage.length === selected.size && onPage.every(i => i.starred)
              await api.bulk([...selected], { starred: !allStarred })
              toast(allStarred ? '已取消收藏' : '已加入收藏')
              clearSelected()
              load()
              refreshMeta()
            } catch (err) { toast(err.message, 'error') }
          }
        }),
        action('移动到目录', {
          title: '把选中的文献一起移到某个分类文件夹',
          run: () => moveSelectedToFolder()
        }),
        action('复制引用', {
          title: `复制选中的全部 ${selected.size} 条文献的 GB/T 7714 引用`,
          run: async () => {
            const ids = [...selected]
            if (!ids.length) return
            try {
              const citations = []
              for (let start = 0; start < ids.length; start += 8) {
                const results = await Promise.all(ids.slice(start, start + 8).map(id => api.cite(id, 'gb', signal)))
                for (const result of results) {
                  if (!result.text?.trim()) throw new Error('有文献缺少引用文本')
                  citations.push(result.text.trim())
                }
              }
              if (isStale()) return
              const ok = await util.copyText(citations.join('\n'))
              toast(ok ? `已复制 ${ids.length} 条文献的 GB/T 7714 引用` : '复制失败', ok ? '' : 'error')
            } catch (err) { toast(err.message, 'error') }
          }
        }),
        action('删除', {
          danger: true,
          title: '删除选中的文献',
          run: async () => {
            const ok = await confirmDialog({
              title: '删除选中的文献？',
              body: `将删除 ${selected.size} 条文献记录，其中关联的 PDF 文件也会一起删除。此操作不可撤销。`,
              okText: '确认删除',
              danger: true
            })
            if (!ok) return
            try {
              for (const id of [...selected]) await api.deletePaper(id)
              toast('已删除 ' + selected.size + ' 条')
              clearSelected()
              foldersUi.notifyChanged()
              load()
              refreshMeta()
            } catch (err) { toast(err.message, 'error') }
          }
        })
      )
    }

    /* ---------- 分页 ---------- */

    function renderPager (info) {
      if (!info || info.pageCount <= 1) {
        pager.replaceChildren()
        return
      }
      const goPage = page => {
        state.query.page = Math.min(Math.max(1, page), info.pageCount)
        setHash(listRoute, queryToParams())
      }
      pager.replaceChildren(h('div.pager',
        h('button.btn.sm', { type: 'button', disabled: info.page <= 1, onclick: () => goPage(info.page - 1) }, '← 上一页'),
        h('span', `第 ${info.page} / ${info.pageCount} 页 · 共 ${info.total} 条`),
        h('button.btn.sm', { type: 'button', disabled: info.page >= info.pageCount, onclick: () => goPage(info.page + 1) }, '下一页 →')
      ))
    }

    /* ---------- 数据加载 ---------- */

    let lastInfo = null
    let latestLoad = 0
    async function load ({ background = false } = {}) {
      const request = ++latestLoad
      if (!background) {
        loading = true
        renderResults()
      }
      const queryParams = effectiveQuery()
      try {
        const [res, folderData] = await Promise.all([
          api.listPapers(queryParams),
          state.query.folder != null ? foldersUi.load().catch(() => foldersUi.getCache()) : Promise.resolve(null)
        ])
        if (isStale() || request !== latestLoad) return
        if (folderData && state.query.folder) {
          folderNode = findNodeByPath(foldersUi.buildTree(folderData), state.query.folder)
        }
        items = res.items || []
        lastInfo = res
        rememberTitles(items)
      } catch (err) {
        if (isStale() || request !== latestLoad) return
        loading = false
        if (background && lastInfo) return
        items = []
        results.replaceChildren(h('div.empty',
          h('div.big', '读取失败'),
          h('p', { text: err.message }),
          h('button.btn', { type: 'button', onclick: load }, '重试')))
        bar.replaceChildren()
        pager.replaceChildren()
        renderBulkBar()
        return
      }
      loading = false
      renderFolderChrome()
      renderBar(lastInfo)
      renderResults()
      renderPager(lastInfo)
    }

    // 文件夹增删改（如在当前目录新建子文件夹、侧栏改名等）时同步刷新子文件夹卡片与列表
    const onFoldersChanged = ev => {
      if (isStale() || state.query.folder == null || ev.detail?.fromEndNote) return
      load().catch(() => {})
    }
    const updateCollection = () => {
      if (isStale() || !state.query.collection) return
      const header = collectionHeader(state.query.collection)
      collectionBar.replaceChildren(...(header ? [header] : []))
    }
    document.addEventListener('collections:changed', ev => {
      updateCollection()
      if (!isStale() && ev.detail?.papersChanged) load({ background: true }).catch(() => {})
    }, { signal })
    if (state.query.collection) refreshCollections().then(updateCollection).catch(() => {})
    document.addEventListener('folders:changed', onFoldersChanged, { signal })

    load().catch(err => {
      console.error('[list] 读取失败：', err)
      loading = false
      if (!isStale()) {
        results.replaceChildren(h('div.empty',
          h('div.big', '读取失败'),
          h('p', { text: err.message }),
          h('button.btn', { type: 'button', onclick: () => load() }, '重试')))
      }
    })
  }

  export { listHandler, resetListBatch }
