/* 可复用界面组件：文献卡片、列表行、标签输入、星级评分、引用工具条
   （ESM：原 IIFE 脚本平移而来，保留原缩进便于与历史版本逐行对照） */
import * as util from './util.mjs'
import { api } from './api.mjs'
import { filterByTag, refreshMeta } from './shell/app-api.mjs'
import { go } from './shell/app-api.mjs'

const { h, typeLabel, authorsText, starsHtml, toast, copyText, escapeHtml } = util

  /** 文件夹小图标：行内 SVG，比 emoji 在深浅主题下都稳，尺寸也能压到跟导航图标一致 */
  function folderGlyph (cls) {
    return h('span' + (cls ? '.' + cls : ''), {
      html: '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" ' +
        'stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<path d="M1.9 4.4A1.4 1.4 0 0 1 3.3 3h2.9l1.4 1.7h4.5a1.4 1.4 0 0 1 1.4 1.4v5.5a1.4 1.4 0 0 1-1.4 1.4H3.3a1.4 1.4 0 0 1-1.4-1.4z"/></svg>'
    })
  }

  /** 路径只显示最后一段（卡片上放不下 'A/B/C'） */
  function folderLabel (path) {
    const text = String(path || '')
    return text ? text.split('/').pop() : '未分类'
  }

  /** 单篇文献的「改分类」按钮：卡片与紧凑行共用同一套判定与提示文案 */
  function folderButton (paper, onFolder, kind) {
    const path = String(paper.folder || '')
    const tips = '分类：' + (path || '未分类') + '（点击更改）'
    const cls = kind === 'row' ? 'row-folder' : 'card-folder'
    return h('button.' + cls + (path ? '.has' : ''), {
      type: 'button',
      title: tips,
      'aria-label': '更改《' + (paper.title || '') + '》的分类文件夹，当前：' + (path || '未分类'),
      onclick: ev => {
        // 卡片/整行本身就是「打开详情」的热区，这里必须拦住冒泡
        ev.stopPropagation()
        ev.preventDefault()
        onFolder(paper)
      },
      onkeydown: ev => ev.stopPropagation()
    },
      folderGlyph(kind === 'row' ? 'row-folder-ico' : 'card-folder-ico'),
      kind === 'card' ? h('span.card-folder-t', folderLabel(path)) : null
    )
  }

  function tagNodes (tags, options) {
    const opts = options || {}
    const nodes = (tags || []).slice(0, opts.max || 6).map(tag =>
      h('button.tag' + (opts.clickable ? '.clickable' : ''), {
        type: 'button',
        title: '按标签筛选',
        onclick: ev => {
          ev.stopPropagation()
          // 标签筛选统一走搜索栏（#标签），不再有单独的标签看板页面
          if (opts.onTag) opts.onTag(tag)
          else filterByTag(tag)
        }
      }, tag)
    )
    if ((tags || []).length > (opts.max || 6)) {
      nodes.push(h('span.tag', '+' + ((tags || []).length - (opts.max || 6))))
    }
    return nodes
  }

  function starsNode (rating, options) {
    const opts = options || {}
    if (!opts.interactive) {
      // 只读星级：0 分时显示 5 颗空心星（不是实心），一眼能看出「还没评分」
      const value = Math.max(0, Math.min(5, Number(rating) || 0))
      const title = opts.title || (value ? '我的评分：' + value + ' / 5（在详情页打分）' : '还没评分（在详情页打分）')
      return h('span.stars', { title: title, html: starsHtml(value) })
    }
    let current = Math.max(0, Math.min(5, Number(rating) || 0))
    const wrap = h('span.stars.interactive', { role: 'group', 'aria-label': '文献评分', title: '点击打分（再点一次清除）' })
    // 点完就地重画：星星不必靠调用方 render() 整个页面（那会丢掉滚动位置）
    const paintStars = value => {
      Array.from(wrap.children).forEach((btn, idx) => {
        const n = idx + 1
        btn.textContent = n <= value ? '★' : '☆'
        const active = value === n
        btn.setAttribute('aria-pressed', active ? 'true' : 'false')
        btn.setAttribute('aria-label', active ? `清除 ${n} 星评分` : `打 ${n} 分`)
      })
    }
    for (let i = 1; i <= 5; i++) {
      wrap.appendChild(h('button.star-rate-btn', {
        type: 'button',
        'aria-label': current === i ? `清除 ${i} 星评分` : `打 ${i} 分`,
        'aria-pressed': current === i ? 'true' : 'false',
        onclick: ev => {
          ev.stopPropagation()
          const next = current === i ? 0 : i
          current = next
          paintStars(next)
          opts.onChange(next)
        },
        onkeydown: ev => ev.stopPropagation()
      }, i <= current ? '★' : '☆'))
    }
    return wrap
  }

  /**
   * 收藏星标：一键切换。
   * 注意「收藏」和 1-5 星的「评分」是两回事——收藏 = 这篇对我有用，评分 = 这篇质量如何。
   * 两个字形（空星/实星）都在 DOM 里，靠 .on 这个 class 决定显示哪个：
   * 这样「点亮」完全由 class 驱动，不依赖改文字，任何主题下都不会出现「已收藏还是空心」。
   */
  function starButton (paper, options) {
    const opts = options || {}
    const btn = h('button.star-btn' + (paper.starred ? '.on' : ''), {
      type: 'button',
      title: paper.starred ? '取消收藏' : '加入收藏',
      'aria-label': paper.starred ? '取消收藏' : '加入收藏',
      'aria-pressed': paper.starred ? 'true' : 'false'
    }, h('span.star-glyph-off', '☆'), h('span.star-glyph-on', '★'))
    btn.addEventListener('click', async ev => {
      ev.stopPropagation()
      ev.preventDefault()
      if (btn.disabled) return
      btn.disabled = true
      const next = !paper.starred
      try {
        const res = await api.updatePaper(paper.id, { starred: next })
        const saved = res && res.paper ? res.paper : { starred: next }
        paper.starred = !!saved.starred
        paper.starredAt = saved.starredAt || ''
        btn.classList.toggle('on', paper.starred)
        btn.title = paper.starred ? '取消收藏' : '加入收藏'
        btn.setAttribute('aria-pressed', paper.starred ? 'true' : 'false')
        if (opts.onChange) opts.onChange(paper.starred)
        refreshMeta()
      } catch (err) {
        util.toast(err.message || '操作失败', 'error')
      } finally {
        btn.disabled = false
      }
    })
    return btn
  }

  function paperLink (paper) {
    const goDetail = () => { go('#/paper/' + encodeURIComponent(paper.id)) }
    return {
      role: 'link',
      tabindex: '0',
      onclick: ev => {
        if (!ev.target.closest('button, a, input, label')) goDetail()
      },
      onkeydown: ev => {
        if (ev.target !== ev.currentTarget || ev.key !== 'Enter') return
        ev.preventDefault()
        goDetail()
      }
    }
  }

  function paperCheckbox (paper, opts) {
    let lastShift = false
    return h('label.paper-select', {
      title: '选择文献（按住 Shift 点击可连选）',
      onclick: ev => ev.stopPropagation()
    },
      h('input.check', {
        type: 'checkbox', checked: opts.selected,
        'data-paper-check': paper.id,
        'aria-label': `选择《${paper.title}》`,
        onclick: ev => {
          lastShift = !!ev.shiftKey
          ev.stopPropagation()
        },
        onchange: ev => {
          const shiftKey = lastShift || !!ev.shiftKey
          lastShift = false
          opts.onSelect(paper.id, ev.target.checked, { shiftKey })
        }
      }))
  }

  /** 卡片视图里的单条文献 */
  function paperCard (paper, options) {
    const opts = options || {}
    const card = h('article.card' + (opts.selected ? '.selected' : ''), paperLink(paper))
    const title = h('h3.card-title', { text: paper.title })
    card.appendChild(opts.onSelect ? h('div.card-title-row', paperCheckbox(paper, opts), title) : title)
    card.appendChild(h('div.card-meta',
      h('span', { text: authorsText(paper.authors, 3) }),
      paper.year ? h('span', '·') : null,
      paper.year ? h('span', { text: paper.year }) : null,
      paper.venue ? h('span', '·') : null,
      paper.venue ? h('span', { text: paper.venue, title: paper.venue }) : null
    ))

    if (paper.summary) card.appendChild(h('p.card-summary', { text: paper.summary }))
    if ((paper.tags || []).length) card.appendChild(h('div.card-tags', tagNodes(paper.tags, { onTag: opts.onTag })))

    card.appendChild(h('div.card-foot',
      starButton(paper),
      h('span.badge.type', { text: typeLabel(paper.type) }),
      paper.hasPdf ? h('span.badge.pdf', { text: 'PDF' }) : null,
      paper.endnote ? h('span.badge', { title: '来源：' + paper.endnote }, 'EndNote') : null,
      // 分类：常显「当前在哪个文件夹」，点一下就换（不然只能在编辑页里翻）
      opts.onFolder ? folderButton(paper, opts.onFolder, 'card') : null,
      h('span.right',
        starsNode(paper.rating),
        h('span', { text: util.relTime(paper.updatedAt) })
      )
    ))
    return card
  }

  /** 表格/紧凑视图里的一行 */
  function paperRow (paper, options) {
    const opts = options || {}
    return h('div.row-item' + (opts.onSelect ? '.has-selection' : '') + (opts.selected ? '.selected' : ''), paperLink(paper),
      h('div.row-lead',
        opts.onSelect ? paperCheckbox(paper, opts) : null,
        starButton(paper),
        opts.onFolder ? folderButton(paper, opts.onFolder, 'row') : null
      ),
      h('div', { style: { minWidth: 0 } },
        h('div.row-title', { text: paper.title }),
        // 副标题：作者 · 期刊，末尾补一个 PDF 标记。
        // 反馈 #15：紧凑视图原来没有「是否关联 PDF」这一条（卡片视图有），这里补上；
        // 放在这一行而不是新起一行，行高不变。
        h('div.row-sub', { style: { display: 'flex', alignItems: 'center', gap: '6px', minWidth: 0 } },
          h('span', {
            text: authorsText(paper.authors, 3) + (paper.venue ? ' · ' + paper.venue : ''),
            style: { minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }
          }),
          paper.hasPdf
            ? h('span.badge.pdf', { title: '已关联 PDF 原文', style: { flex: '0 0 auto' } }, 'PDF')
            : null,
          paper.endnote ? h('span.badge', { title: '来源：' + paper.endnote }, 'EndNote') : null
        )
      ),
      h('div.row-hide', h('span.badge.type', { text: typeLabel(paper.type) })),
      // 注意别用内联 display：窄屏靠 .row-item .row-hide { display:none } 收掉这一列，
      // 内联样式优先级更高，会让它占着第 3 列（0 宽）把年份挤到下一行
      h('div.row-hide.row-tags',
        (paper.tags || []).slice(0, 2).map(t => h('span.tag', { text: t }))),
      h('div', { style: { textAlign: 'right' } },
        h('div', { text: paper.year || '—' }),
        // 星级在这里只做展示（紧凑列表不做打分），所以套上 .stars 容器，
        // 让「空心星」的样式生效——以前漏了这个类，5 颗永远是实心，看着像装饰
        starsNode(paper.rating)
      )
    )
  }

  /** 标签输入：回车/逗号添加（支持一次粘贴多个），可点建议 */
  function tagInput (initial, options) {
    const opts = options || {}
    let tags = (initial || []).slice()
    const box = h('div.chips-input')
    const input = h('input', {
      type: 'text',
      placeholder: opts.placeholder || '输入标签后按回车；粘贴「a, b, c」会一次加三个',
      onkeydown: ev => {
        if (ev.key === 'Enter') {
          ev.preventDefault()
          // 一次可以贴多个：按逗号/顿号/分号切开
          util.splitTagInput(input.value).forEach(add)
          input.value = ''
        } else if (ev.key === 'Backspace' && !input.value && tags.length) {
          tags.pop()
          renderChips()
          if (opts.onChange) opts.onChange(tags.slice())
        }
      },
      onblur: () => {
        if (input.value.trim()) {
          util.splitTagInput(input.value).forEach(add)
          input.value = ''
        }
      }
    })
    const chipWrap = h('div', { style: { display: 'contents' } })

    function add (raw) {
      const value = util.normalizeTagInput(raw)
      if (!value) return
      if (tags.some(t => t.toLowerCase() === value.toLowerCase())) return
      tags.push(value)
      renderChips()
      if (opts.onChange) opts.onChange(tags.slice())
    }
    function remove (tag) {
      tags = tags.filter(t => t !== tag)
      renderChips()
      if (opts.onChange) opts.onChange(tags.slice())
    }
    function renderChips () {
      chipWrap.replaceChildren(...tags.map(tag =>
        h('span.chip', tag, h('button', { type: 'button', title: '移除', onclick: () => remove(tag) }, '×'))
      ))
      box.replaceChildren(chipWrap, input)
    }
    renderChips()

    const wrap = h('div', box)
    if (opts.suggestions && opts.suggestions.length) {
      const suggest = h('div.suggest', opts.suggestions.slice(0, 14).map(s =>
        h('button.tag-chip', { type: 'button', onclick: () => add(s.name || s) }, (s.name || s) + (s.count ? ' ' + s.count : ''))
      ))
      wrap.appendChild(suggest)
    }
    wrap.getTags = () => {
      if (input.value && input.value.trim()) {
        util.splitTagInput(input.value).forEach(add)
        input.value = ''
      }
      return tags.slice()
    }
    return wrap
  }

  /** 引用格式工具条：切换格式 + 一键复制 */
  const CITE_LABELS = { gb: 'GB/T 7714', apa: 'APA 7', mla: 'MLA 9', bibtex: 'BibTeX', markdown: 'Markdown' }
  function citePanel (paperId, options) {
    const opts = options || {}
    const textEl = h('div.cite-text', { text: '加载中…' })
    let current = opts.initial || 'gb'
    const buttons = {}
    const row = h('div.cite-format-row')
    for (const [key, label] of Object.entries(CITE_LABELS)) {
      const btn = h('button.btn.sm', {
        type: 'button',
        onclick: () => { current = key; sync(); load() }
      }, label)
      buttons[key] = btn
      row.appendChild(btn)
    }
    function sync () {
      for (const [key, btn] of Object.entries(buttons)) btn.classList.toggle('primary', key === current)
    }
    sync()

    let loadSeq = 0
    async function load () {
      const seq = ++loadSeq
      textEl.textContent = '加载中…'
      try {
        const res = await api.cite(paperId, current)
        if (seq !== loadSeq) return
        textEl.textContent = res.text
      } catch (err) {
        if (seq !== loadSeq) return
        textEl.textContent = '生成失败：' + err.message
      }
    }
    load()

    const panel = h('section.panel',
      h('div.panel-head', '引用格式',
        h('div.right',
          h('button.btn.sm', {
            type: 'button',
            onclick: async () => {
              const ok = await copyText(textEl.textContent)
              toast(ok ? '已复制到剪贴板' : '复制失败，请手动选择文本', ok ? '' : 'error')
            }
          }, '复制')
        )
      ),
      h('div.panel-body', h('div.cite-box', row, textEl))
    )
    return panel
  }

  const HERO_TONES = new Set(['blue', 'red', 'yellow', 'green'])

  /**
   * Hero 区：仿 Google 首页的多色字标（移植自素材 frontend-assets/gallery/components/hero-google.html）
   * 字标用逐字母上色，颜色固定 Google 四色，不跟主题 --accent 走（深浅两套主题下都清晰）。
   *
   * options:
   *   letters  必填，[[字符, 'blue'|'red'|'yellow'|'green'], …]，顺序即视觉顺序
   *   sub      可选，字标右侧的圆角胶囊副标文案
   *   subTone  可选，胶囊底色：'blue'（默认）/ 'emerald'
   *   tagline  可选，字标下方一行灰色说明
   * 纯 DOM 构造，零交互零请求，放哪个视图都能直接用。
   */
  function hero (options) {
    const opts = options || {}
    const logo = h('div.pl-hero__logo',
      (opts.letters || []).map(([ch, tone]) => h('span.pl-g--' + (HERO_TONES.has(tone) ? tone : 'blue'), String(ch)))
    )
    if (opts.sub) {
      logo.appendChild(h(
        'span.pl-hero__logo-sub' + (opts.subTone === 'emerald' ? '.pl-hero__logo-sub--emerald' : ''),
        String(opts.sub)
      ))
    }
    return h('div.pl-hero',
      logo,
      opts.tagline ? h('div.pl-hero__tagline', String(opts.tagline)) : null
    )
  }

  export { paperCard, paperRow, tagNodes, starsNode, starButton, folderButton, folderGlyph, tagInput, citePanel, hero, CITE_LABELS }
  export default { paperCard, paperRow, tagNodes, starsNode, starButton, folderButton, folderGlyph, tagInput, citePanel, hero, CITE_LABELS }
