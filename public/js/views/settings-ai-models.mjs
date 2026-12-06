/* 设置页 · 大模型：多服务商 / 多模型目录。
 *
 * 这一块对应「模型」页的交互：服务商列表（预设 + 自定义）、每个服务商下自己的模型目录、
 * 每个模型自己的上下文窗口 / 最大输出 / 输入类型 / 推理档位，以及「当前用哪个模型」。
 *
 * 后端把 providers 当成整体目录保存（PUT /api/ai/settings），activeModel 只是指针；
 * 所以这里的编辑都在内存草稿上做，点保存/创建时一次提交，取消不落盘。
 */
import * as util from '../util.mjs'
import { api } from '../api.mjs'

const { h, toast, confirmDialog } = util

const ID_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/
const LEVELS = ['off', 'minimal', 'low', 'medium', 'high', 'max']
const INPUT_TYPES = [['text', '文本'], ['image', '图片']]

function clone (value) {
  return JSON.parse(JSON.stringify(value == null ? null : value))
}

function defaultLevels (protocol) {
  const values = protocol === 'anthropic-messages' || protocol === 'gemini'
    ? { off: '0', low: '2048', medium: '8192', high: '16384' }
    : { off: 'none', low: 'low', medium: 'medium', high: 'high' }
  return ['off', 'low', 'medium', 'high'].map(level => ({ level, value: values[level] }))
}

function protocolLabel (protocols, id) {
  const found = (protocols || []).find(item => item.id === id)
  return found ? found.label : (id || '未知协议')
}

function reasoningSummary (model) {
  const reasoning = (model && model.reasoning) || {}
  if (!reasoning.enabled) return '推理已关闭'
  const level = String(reasoning.level || '')
  const picked = (reasoning.levels || []).find(item => item.level === level)
  if (!level) return '推理已开启'
  // 档位名就是用户认的那个词，参数值只在 tooltip 里补充
  return '推理 ' + level + (picked && picked.value ? '（' + picked.value + '）' : '')
}

/* 一个小 label + 控件的字段 */
function field (label, control, hint) {
  return h('div.field', h('label', label), control, hint || null)
}

/**
 * 解析上下文窗口 / 最大输出 token 简写（与后端 model_config.py 口径一致）：
 *   1M / 1m -> 1048576 (1024 * 1024)
 *   384K / 384k -> 393216 (384 * 1024)
 *   1.5M -> 1572864
 *   128,000 / 128000 -> 128000
 */
export function parseTokenShorthand (raw) {
  if (typeof raw === 'number') {
    return Number.isFinite(raw) && raw > 0 ? Math.round(raw) : 0
  }
  const cleaned = String(raw == null ? '' : raw).replace(/[,\s_]+/g, '').trim()
  if (!cleaned) return 0
  const match = /^(\d+(?:\.\d+)?|\.\d+)([kKmM])?(?:[bB]|tokens?)?$/i.exec(cleaned)
  if (!match) return 0
  const num = Number(match[1])
  if (!Number.isFinite(num) || num <= 0) return 0
  const unit = (match[2] || '').toLowerCase()
  const factor = unit === 'm' ? 1048576 : (unit === 'k' ? 1024 : 1)
  return Math.round(num * factor)
}

/* ---------------- 模型编辑器（服务商弹窗里再叠一层） ---------------- */

function openModelDialog ({ model, protocol, onSave, canRemove, signal }) {
  if (signal && signal.aborted) return { close () {}, isDone: () => false }
  const draft = clone(model) || { id: '', name: '', contextWindow: 0, maxOutput: 0, inputTypes: ['text'] }
  draft.reasoning = draft.reasoning || { enabled: false, levels: defaultLevels(protocol) }
  if (!Array.isArray(draft.reasoning.levels) || !draft.reasoning.levels.length) {
    draft.reasoning.levels = defaultLevels(protocol)
  }

  const fId = h('input.input', { type: 'text', value: draft.id || '', placeholder: 'deepseek-flash' })
  const fName = h('input.input', { type: 'text', value: draft.name || '', placeholder: '显示名称（可留空）' })
  const fCtx = h('input.input', { type: 'text', value: draft.contextWindow ? String(draft.contextWindow) : '', placeholder: '1M / 128000' })
  const fOut = h('input.input', { type: 'text', value: draft.maxOutput ? String(draft.maxOutput) : '', placeholder: '384K / 8192' })
  const typeBoxes = INPUT_TYPES.map(([value, label]) => {
    const box = h('input.check', { type: 'checkbox', checked: (draft.inputTypes || []).includes(value) })
    return { value, box, node: h('label.am-check', box, label) }
  })
  const reasonToggle = h('input.check', { type: 'checkbox', checked: !!draft.reasoning.enabled })
  draft.reasoning.level = draft.reasoning.level || 'high'
  const levelRows = h('div.am-levels')
  const currentLevel = h('select.select.am-current-level',
    draft.reasoning.levels.map(item =>
      h('option', { value: item.level, selected: item.level === draft.reasoning.level }, item.level)))
  currentLevel.addEventListener('change', () => { draft.reasoning.level = currentLevel.value })
  const levelBox = h('div.am-reasoning-body', { hidden: draft.reasoning.enabled ? null : '' },
    // 当前档位：这个模型自己记住的那一档，总结/问答/翻译都按它下发
    h('div.field.am-current',
      h('label', '当前档位'),
      h('div.am-current-row',
        currentLevel,
        h('div.hint', '总结、问答、翻译都按这一档下发；每个模型各记一份')
      )
    ),
    // 表头单独一行小标题：否则「档位」和上面的「当前档位」两个标签容易看成一回事
    h('div.am-level-title', '档位表'),
    h('div.am-level-head', h('span', '档位'), h('span', 'API 参数值'), h('span', '')),
    levelRows,
    h('button.btn.sm.ghost.am-add-level', {
      type: 'button',
      onclick: () => {
        draft.reasoning.levels.push({ level: 'medium', value: '' })
        paintLevels()
      }
    }, '+ 添加档位')
  )
  reasonToggle.addEventListener('change', () => {
    draft.reasoning.enabled = !!reasonToggle.checked
    levelBox.hidden = !draft.reasoning.enabled
  })

  /* 档位表变动后「当前档位」下拉要跟着重建：删掉正在用的档位时自动退到第一档 */
  function paintCurrentLevel () {
    const names = draft.reasoning.levels.map(item => item.level)
    if (!names.includes(draft.reasoning.level)) draft.reasoning.level = names[0] || 'off'
    currentLevel.replaceChildren(...names.map(name =>
      h('option', { value: name, selected: name === draft.reasoning.level }, name)))
  }

  function paintLevels () {
    levelRows.replaceChildren(...draft.reasoning.levels.map((item, index) => {
      const select = h('select.select.am-level-select', LEVELS.map(level =>
        h('option', { value: level, selected: item.level === level }, level)))
      select.addEventListener('change', () => {
        item.level = select.value
        paintCurrentLevel()
      })
      const value = h('input.input', { type: 'text', value: item.value || '', placeholder: '发给服务商的参数值' })
      value.addEventListener('input', () => { item.value = value.value })
      const remove = h('button.btn.sm.ghost.am-level-del', {
        type: 'button', title: '删除这一档', 'aria-label': '删除这一档',
        onclick: () => {
          draft.reasoning.levels.splice(index, 1)
          if (!draft.reasoning.levels.length) draft.reasoning.levels.push({ level: 'off', value: '' })
          paintLevels()
        }
      }, '✕')
      return h('div.am-level-row', select, value, remove)
    }))
    paintCurrentLevel()
  }
  paintLevels()

  const error = h('div.hint.am-error')
  let done = false

  function commit () {
    const id = fId.value.trim()
    if (!id) { error.textContent = '模型 ID 不能为空'; return }
    if (!/^[a-zA-Z0-9._:/-]+$/.test(id)) { error.textContent = '模型 ID 只能是字母、数字与 . _ : / -'; return }
    draft.id = id
    draft.name = fName.value.trim() || id
    draft.contextWindow = parseTokenShorthand(fCtx.value)
    draft.maxOutput = parseTokenShorthand(fOut.value)
    draft.inputTypes = typeBoxes.filter(item => item.box.checked).map(item => item.value)
    if (!draft.inputTypes.length) draft.inputTypes = ['text']
    draft.reasoning.enabled = !!reasonToggle.checked
    draft.reasoning.level = currentLevel.value || draft.reasoning.level
    done = true
    close()
    onSave(draft)
  }

  const dialog = h('div.modal-back.am-back', {
    onclick: ev => { if (ev.target === dialog) close() }
  },
    h('div.modal.am-modal', { role: 'dialog', 'aria-modal': 'true', 'aria-label': '编辑模型' },
      h('h3', model && model.id ? '编辑模型' : '添加模型'),
      h('div.am-form',
        h('div.form-grid.pair',
          field('模型 ID', fId),
          field('显示名称', fName)
        ),
        h('div.form-grid.pair',
          field('上下文窗口（token）', fCtx, h('div.hint', '只用于展示与预算提示；支持 1M、384K 这类写法')),
          field('最大输出 token 数', fOut, h('div.hint', '作为该模型的默认 max_tokens'))
        ),
        h('div.field', h('label', '输入类型'), h('div.am-checks', typeBoxes.map(item => item.node))),
        h('div.field.am-reasoning',
          h('div.am-reasoning-head',
            h('span', '推理等级'),
            h('span.am-help', { title: '模型支持推理时打开，并为每个档位填上该协议认识的参数值（OpenAI 系为 low/medium/high，Anthropic / Gemini 为思考预算 token 数）' }, '?'),
            h('label.am-switch', reasonToggle, h('span', '开启'))
          ),
          levelBox
        )
      ),
      error,
      h('div.actions',
        canRemove ? h('button.btn.sm.danger', {
          type: 'button',
          onclick: () => { done = true; close(); onSave(null) }
        }, '删除模型') : null,
        h('button.btn', { type: 'button', onclick: () => close() }, '取消'),
        h('button.btn.primary', { type: 'button', onclick: commit }, '保存模型')
      )
    )
  )

  function onKey (ev) {
    if (ev.key !== 'Escape') return
    const backs = document.querySelectorAll('.am-back')
    if (backs.length && backs[backs.length - 1] === dialog) { ev.stopPropagation(); close() }
  }
  function close () {
    if (!dialog.isConnected) return
    document.removeEventListener('keydown', onKey, true)
    if (signal) signal.removeEventListener('abort', close)
    dialog.remove()
  }
  document.addEventListener('keydown', onKey, true)
  if (signal) signal.addEventListener('abort', close, { once: true })
  document.body.appendChild(dialog)
  setTimeout(() => fId.focus(), 40)
  return { close, isDone: () => done }
}

/* ---------------- 可用模型选择器（获取可用模型之后） ---------------- */

function openModelPicker ({ items, existing, onPick, signal }) {
  if (signal && signal.aborted) return
  const chosen = new Set()
  const query = h('input.input.am-pick-search', { type: 'text', placeholder: '搜索模型' })
  const list = h('div.am-pick-list')
  const countHint = h('div.am-pick-count')

  const rows = items.map(item => {
    const box = h('input.check', { type: 'checkbox', disabled: existing.has(item.id) ? '' : null })
    const node = h('label.am-pick-row', { class: existing.has(item.id) ? 'is-existing' : '' },
      box,
      h('span.am-pick-main',
        h('span.am-pick-name', item.name && item.name !== item.id ? item.name : item.id),
        item.name && item.name !== item.id ? h('span.am-pick-id', item.id) : null
      ),
      existing.has(item.id) ? h('span.am-pick-badge', '已在目录') : null
    )
    box.addEventListener('change', () => {
      if (box.checked) chosen.add(item.id)
      else chosen.delete(item.id)
      paintCount()
    })
    node.addEventListener('click', ev => {
      if (existing.has(item.id)) { ev.preventDefault(); return }
    })
    return { item, node, box }
  })

  function paintCount () {
    const total = rows.filter(row => !existing.has(row.item.id)).length
    countHint.textContent = chosen.size
      ? '已选 ' + chosen.size + ' 个（共 ' + total + ' 个可添加）'
      : '共 ' + total + ' 个可添加'
  }

  let allBtn = null

  /* 全选只作用于「当前可见（搜索过滤后）且还不在目录里」的那些。
     按钮文案每次重新算：筛选变了、单个勾选变了，都要跟着变，否则会出现
     「文案写取消全选、点下去却是全选」这种反直觉行为。 */
  function paintAllBtn () {
    if (!allBtn) return
    const visible = rows.filter(row => !row.node.hidden && !existing.has(row.item.id))
    const allChosen = visible.length > 0 && visible.every(row => row.box.checked)
    allBtn.textContent = allChosen ? '取消全选' : '全选'
    allBtn.hidden = visible.length === 0
  }

  function filter () {
    const q = query.value.trim().toLowerCase()
    let shown = 0
    for (const row of rows) {
      const hit = !q || row.item.id.toLowerCase().includes(q) ||
        String(row.item.name || '').toLowerCase().includes(q)
      row.node.hidden = !hit
      if (hit) shown++
    }
    if (!shown) {
      emptyHint.hidden = false
      emptyHint.textContent = q ? '没有匹配「' + q + '」的模型' : '没有可用的模型'
    } else {
      emptyHint.hidden = true
    }
    paintAllBtn()
  }
  query.addEventListener('input', filter)

  const emptyHint = h('div.am-empty', { hidden: '' })
  list.replaceChildren(...rows.map(row => row.node), emptyHint)
  paintCount()
  // allBtn 还没建出来，等它挂上后再算文案
  queueMicrotask(() => { if (allBtn) paintAllBtn() })

  allBtn = h('button.am-pick-all', {
    type: 'button',
    onclick: () => {
      const visible = rows.filter(row => !row.node.hidden && !existing.has(row.item.id))
      const allChosen = visible.length > 0 && visible.every(row => row.box.checked)
      for (const row of visible) {
        row.box.checked = !allChosen
        if (allChosen) chosen.delete(row.item.id)
        else chosen.add(row.item.id)
      }
      paintCount()
      paintAllBtn()
    }
  }, '全选')

  const dialog = h('div.modal-back.am-back', {
    onclick: ev => { if (ev.target === dialog) close() }
  },
    h('div.modal.am-modal.am-pick-modal', { role: 'dialog', 'aria-modal': 'true', 'aria-label': '选择模型' },
      h('div.am-pick-head',
        h('h3', '选择模型'),
        h('button.am-pick-close', { type: 'button', 'aria-label': '关闭', onclick: () => close() }, '✕')
      ),
      h('div.am-pick-desc', '以下是模型提供商的可用模型，勾选的模型即为模型列表。'),
      h('div.am-pick-toolbar', query, allBtn),
      list,
      h('div.am-pick-foot',
        countHint,
        h('div.actions',
          h('button.btn', { type: 'button', onclick: () => close() }, '取消'),
          h('button.btn.primary', {
            type: 'button',
            onclick: () => {
              const picked = rows.filter(row => row.box.checked && !existing.has(row.item.id))
                .map(row => row.item)
              close()
              onPick(picked)
            }
          }, '更新列表')
        )
      )
    )
  )

  function onKey (ev) {
    if (ev.key !== 'Escape') return
    const backs = document.querySelectorAll('.am-back')
    if (backs.length && backs[backs.length - 1] === dialog) { ev.stopPropagation(); close() }
  }
  function close () {
    if (!dialog.isConnected) return
    document.removeEventListener('keydown', onKey, true)
    if (signal) signal.removeEventListener('abort', close)
    dialog.remove()
  }
  document.addEventListener('keydown', onKey, true)
  if (signal) signal.addEventListener('abort', close, { once: true })
  document.body.appendChild(dialog)
  setTimeout(() => query.focus(), 40)
}

/* ---------------- 服务商编辑器 ---------------- */

function openProviderDialog ({ provider, presets, protocols, existingIds, onSave, signal }) {
  if (signal && signal.aborted) return
  const isEdit = !!(provider && provider.id)
  const originalId = isEdit ? String(provider.id || '').toLowerCase() : ''
  const draft = isEdit
    ? clone(provider)
    : { id: '', name: '', preset: '', protocol: 'openai-chat', baseURL: '', apiKey: '', models: [] }

  let tab = isEdit ? 'custom' : 'preset'
  const bodyBox = h('div.am-body')
  const error = h('div.hint.am-error')

  const fId = h('input.input', { type: 'text', value: draft.id || '', placeholder: 'acme-gateway' })
  const fName = h('input.input', { type: 'text', value: draft.name || '', placeholder: '显示名称' })
  const fBase = h('input.input', { type: 'text', value: draft.baseURL || '', placeholder: 'https://gateway.example/v1' })
  const fKey = h('input.input', {
    type: 'password', value: '', autocomplete: 'off',
    placeholder: draft.hasKey ? '已保存，留空表示不修改' : '输入 API 密钥'
  })
  const protocolSelect = h('select.select.am-protocol',
    (protocols || []).map(item =>
      h('option', { value: item.id, selected: draft.protocol === item.id }, item.label)))
  protocolSelect.addEventListener('change', () => { draft.protocol = protocolSelect.value })

  const modelList = h('div.am-model-list')
  const discoverHint = h('div.hint.am-discover')
  let discovering = false

  function paintModels () {
    if (!draft.models.length) {
      modelList.replaceChildren(h('div.am-empty', '还没有模型。可以「获取可用模型」或手动「+ 添加模型」。'))
      return
    }
    modelList.replaceChildren(...draft.models.map((model, index) =>
      h('div.am-model',
        h('div.am-model-main',
          h('div.am-model-name', model.name || model.id),
          h('div.am-model-meta', model.id +
            (model.contextWindow ? ' · 上下文 ' + model.contextWindow : '') +
            (model.maxOutput ? ' · 输出 ' + model.maxOutput : '')),
          h('div.am-model-tags',
            h('span.am-tag', reasoningSummary(model)),
            ...(model.inputTypes || []).includes('image') ? [h('span.am-tag', '图片')] : []
          )
        ),
        h('div.am-model-actions',
          h('button.btn.sm', {
            type: 'button',
            onclick: () => {
              openModelDialog({
                model,
                protocol: draft.protocol,
                canRemove: true,
                signal,
                onSave: next => {
                  if (next === null) draft.models.splice(index, 1)
                  else draft.models[index] = next
                  paintModels()
                }
              })
            }
          }, '编辑'),
          h('button.btn.sm.ghost', {
            type: 'button',
            onclick: () => {
              openModelDialog({
                model: { ...clone(model), id: '', name: '' },   // 复制：带参数但不带 id/名称
                protocol: draft.protocol,
                canRemove: false,
                signal,
                onSave: next => { if (next) draft.models.push(next); paintModels() }
              })
            }
          }, '复制')
        )
      )))
  }

  /* 「获取可用模型」：先拉列表，再让用户勾选要哪几个，绝不直接把几十个模型灌进目录。 */
  async function discover () {
    if (discovering) return
    discovering = true
    discoverHint.textContent = '正在获取…'
    let items = []
    try {
      const res = await api.aiModels({
        providerId: draft.id,
        provider: { baseURL: fBase.value.trim(), protocol: protocolSelect.value, apiKey: fKey.value.trim() }
      })
      items = (res && res.models) || []
    } catch (err) {
      discoverHint.textContent = '获取失败：' + err.message
      discovering = false
      return
    }
    discovering = false
    if (!items.length) {
      discoverHint.textContent = '服务商没有返回任何模型'
      return
    }
    discoverHint.textContent = '共 ' + items.length + ' 个可用模型'
    openModelPicker({
      items,
      existing: new Set(draft.models.map(model => model.id)),
      protocol: protocolSelect.value,
      signal,
      onPick: picked => {
        let added = 0
        for (const item of picked) {
          if (draft.models.some(model => model.id === item.id)) continue
          draft.models.push({
            id: item.id, name: item.name || item.id,
            contextWindow: item.contextWindow || 0,
            maxOutput: item.maxOutput || 0,
            inputTypes: ['text'],
            reasoning: { enabled: false, level: 'high', levels: defaultLevels(protocolSelect.value) }
          })
          added++
        }
        paintModels()
        discoverHint.textContent = added ? '已添加 ' + added + ' 个模型' : '没有新增（都已在目录里）'
      }
    })
  }

  function syncInputs () {
    // 输入控件是复用的（切标签页时不重建，免得丢掉用户已经敲的内容），
    // 所以改动 draft 之后必须手动回填一次，否则界面还是旧值。
    fId.value = draft.id || ''
    fName.value = draft.name || ''
    fBase.value = draft.baseURL || ''
    protocolSelect.value = draft.protocol || 'openai-chat'
  }

  function paintPresetTab () {
    const cards = (presets || []).map(preset => {
      const meta = h('span.am-preset-meta', protocolLabel(protocols, preset.protocol))
      const node = h('button.am-preset', {
        type: 'button',
        onclick: () => {
          draft.preset = preset.id
          draft.name = preset.name
          draft.protocol = preset.protocol
          draft.baseURL = preset.baseURL
          if (!draft.id) draft.id = preset.id
          if (!draft.models.length) {
            draft.models = (preset.models || []).map(model => ({
              id: model.id,
              name: model.name || model.id,
              contextWindow: model.contextWindow || 0,
              maxOutput: model.maxOutput || 0,
              inputTypes: model.inputTypes || ['text'],
              reasoning: { enabled: false, levels: defaultLevels(preset.protocol) }
            }))
          }
          tab = 'custom'
          paint()
          syncInputs()
          paintModels()
          fId.focus()
        }
      }, h('span.am-preset-name', preset.name), meta)
      return node
    })
    bodyBox.replaceChildren(h('div.am-presets', cards))
  }

  function paintCustomTab () {
    bodyBox.replaceChildren(
      h('div.am-form',
        h('div.form-grid.pair',
          field('Provider ID', fId, h('div.hint', '以小写字母开头的唯一标识，用于派生凭据')),
          field('显示名称', fName)
        ),
        field('API 地址', fBase, h('div.hint', '不带 /chat/completions；本地 Ollama 填 http://127.0.0.1:11434/v1')),
        field('API 协议', protocolSelect),
        field('API 密钥', fKey),
        h('div.am-catalog',
          h('div.am-catalog-head',
            h('div', h('div.am-catalog-title', '模型目录'),
              h('div.hint', '每个模型可以有自己的上下文窗口、输出上限与推理档位')),
            h('div.am-catalog-actions',
              h('button.btn.sm.ghost', { type: 'button', onclick: discover }, '获取可用模型'),
              h('button.btn.sm', {
                type: 'button',
                onclick: () => openModelDialog({
                  model: null,
                  protocol: draft.protocol,
                  canRemove: false,
                  signal,
                  onSave: next => { if (next) draft.models.push(next); paintModels() }
                })
              }, '+ 添加模型')
            )
          ),
          modelList,
          discoverHint
        )
      )
    )
  }

  function paint () {
    tabs.querySelectorAll('button').forEach(btn => {
      const on = btn.dataset.tab === tab
      btn.classList.toggle('on', on)
      btn.setAttribute('aria-selected', on ? 'true' : 'false')
    })
    if (tab === 'preset') paintPresetTab()
    else paintCustomTab()
    okBtn.textContent = isEdit ? '保存提供商' : '创建提供商'
    okBtn.hidden = tab === 'preset'
  }

  const tabs = h('div.am-tabs', { role: 'tablist' },
    h('button.am-tab', { type: 'button', role: 'tab', 'data-tab': 'preset', onclick: () => { tab = 'preset'; paint() } }, '第三方模型提供商'),
    h('button.am-tab', { type: 'button', role: 'tab', 'data-tab': 'custom', onclick: () => { tab = 'custom'; paint() } }, '自定义模型 API')
  )

  function commit () {
    const id = fId.value.trim().toLowerCase()
    if (!ID_RE.test(id)) {
      error.textContent = 'Provider ID 只能用小写字母、数字和 . _ - ，且以小写字母或数字开头'
      return
    }
    const takenIds = (existingIds || []).map(x => String(x || '').toLowerCase()).filter(x => x !== originalId)
    if (takenIds.includes(id)) {
      error.textContent = '已经有同名的 Provider ID：' + id
      return
    }
    if (!fBase.value.trim()) { error.textContent = 'API 地址不能为空'; return }
    if (!draft.models.length) { error.textContent = '至少要有一个模型（点「+ 添加模型」或「获取可用模型」）'; return }
    draft.id = id
    draft.name = fName.value.trim() || id
    draft.baseURL = fBase.value.trim()
    draft.protocol = protocolSelect.value
    if (fKey.value.trim()) draft.apiKey = fKey.value.trim()
    close()
    onSave(draft)
  }

  const okBtn = h('button.btn.primary', { type: 'button', onclick: commit }, '创建提供商')
  const dialog = h('div.modal-back.am-back', {
    onclick: ev => { if (ev.target === dialog) close() }
  },
    h('div.modal.am-modal.am-provider-modal', { role: 'dialog', 'aria-modal': 'true', 'aria-label': '模型提供商' },
      h('h3', isEdit ? '编辑模型提供商' : '添加模型提供商'),
      tabs,
      bodyBox,
      error,
      h('div.actions',
        h('button.btn', { type: 'button', onclick: () => close() }, '取消'),
        okBtn
      )
    )
  )

  function onKey (ev) {
    if (ev.key !== 'Escape') return
    const backs = document.querySelectorAll('.am-back')
    if (backs.length && backs[backs.length - 1] === dialog) { ev.stopPropagation(); close() }
  }
  function close () {
    if (!dialog.isConnected) return
    document.removeEventListener('keydown', onKey, true)
    if (signal) signal.removeEventListener('abort', close)
    dialog.remove()
  }
  document.addEventListener('keydown', onKey, true)
  if (signal) signal.addEventListener('abort', close, { once: true })
  document.body.appendChild(dialog)
  paint()
  paintModels()
  setTimeout(() => (tab === 'custom' ? fId : tabs.querySelector('button')).focus(), 40)
}

/* ---------------- 面板主体 ---------------- */

export function createAiModelsSection ({ ai, onChange, signal }) {
  const state = {
    providers: clone(ai.providers) || [],
    active: clone(ai.activeModel) || { provider: '', model: '' },
    presets: ai.providerPresets || [],
    protocols: ai.protocols || []
  }

  const listBox = h('div.am-providers')
  const activeBtnText = h('span.am-active-name')
  const activeBtnHint = h('span.am-active-hint')
  const activeMenu = h('div.mu-menu.am-active-menu', { role: 'listbox', hidden: '' })
  const activeBtn = h('button.input.mu-select.am-active-btn', {
    type: 'button', 'aria-haspopup': 'listbox', 'aria-expanded': 'false',
    onclick: ev => { ev.stopPropagation(); setActiveMenu(activeMenu.hidden) }
  }, activeBtnText, activeBtnHint, h('span.mu-caret', { 'aria-hidden': 'true' }))

  const testResult = h('div.hint.am-test-result')
  const testBtn = h('button.btn.sm', {
    type: 'button',
    onclick: async ev => {
      const btn = ev.currentTarget
      btn.setAttribute('disabled', '')
      testResult.style.color = ''
      testResult.textContent = '正在测试…'
      try {
        const res = await api.aiTest({ providerId: state.active.provider, modelId: state.active.model })
        testResult.style.color = res.ok ? 'var(--accent-text)' : 'var(--danger)'
        testResult.textContent = (res.ok ? '✓ ' : '✗ ') + res.message
      } catch (err) {
        testResult.style.color = 'var(--danger)'
        testResult.textContent = '✗ ' + err.message
      } finally {
        btn.removeAttribute('disabled')
      }
    }
  }, '测试连接')

  let menuOutside = null

  function setActiveMenu (open) {
    activeMenu.hidden = !open
    activeBtn.setAttribute('aria-expanded', open ? 'true' : 'false')
    activeBtn.classList.toggle('is-open', !!open)
    if (open && !menuOutside) {
      menuOutside = ev => {
        if (activeMenu.contains(ev.target) || activeBtn.contains(ev.target)) return
        setActiveMenu(false)
      }
      document.addEventListener('click', menuOutside, signal ? { signal } : undefined)
    } else if (!open && menuOutside) {
      document.removeEventListener('click', menuOutside)
      menuOutside = null
    }
  }
  if (signal) signal.addEventListener('abort', () => setActiveMenu(false), { once: true })

  function allModels () {
    const rows = []
    for (const provider of state.providers) {
      for (const model of provider.models || []) {
        rows.push({ provider, model })
      }
    }
    return rows
  }

  function paintActive () {
    const current = allModels().find(row =>
      row.provider.id === state.active.provider && row.model.id === state.active.model)
    activeBtnText.textContent = current
      ? (current.provider.name + ' · ' + (current.model.name || current.model.id))
      : '还没有选择模型'
    activeBtnHint.textContent = current ? (current.model.id === current.model.name ? '' : current.model.id) : ''
    activeBtnHint.hidden = !current || current.model.id === current.model.name
    activeMenu.replaceChildren(...allModels().map(row => {
      const on = row.provider.id === state.active.provider && row.model.id === state.active.model
      return h('button.mu-option.am-active-option', {
        type: 'button', role: 'option', 'aria-selected': on ? 'true' : 'false',
        onclick: ev => {
          ev.stopPropagation()
          setActiveMenu(false)
          void switchActive(row.provider.id, row.model.id)
        }
      },
        h('span.mu-opt-name', row.model.name || row.model.id),
        h('span.mu-opt-hint', row.provider.name),
        h('span.mu-tick', { 'aria-hidden': 'true' }, on ? '✓' : '')
      )
    }))
    if (!allModels().length) {
      activeMenu.replaceChildren(h('div.am-empty', '还没有模型，先添加一个模型提供商'))
    }
  }

  async function switchActive (providerId, modelId) {
    try {
      const res = await api.aiSaveSettings({ activeModel: { provider: providerId, model: modelId } })
      state.active = { provider: providerId, model: modelId }
      if (res && res.settings) syncFrom(res.settings)
      paintActive()
      testResult.textContent = ''
      const row = allModels().find(item => item.provider.id === providerId && item.model.id === modelId)
      toast('已切换到 ' + (row ? (row.model.name || row.model.id) : modelId))
      onChange && onChange(res)
    } catch (err) {
      toast('切换失败：' + err.message, 'error')
    }
  }

  function syncFrom (settings) {
    if (!settings) return
    if (Array.isArray(settings.providers)) state.providers = clone(settings.providers)
    if (settings.activeModel) state.active = clone(settings.activeModel)
  }

  function providerConfigured (provider) {
    return !!provider.hasKey || !!provider.isLocal
  }

  function paintProviders () {
    if (!state.providers.length) {
      listBox.replaceChildren(h('div.am-empty', '还没有模型提供商'))
      return
    }
    listBox.replaceChildren(...state.providers.map(provider =>
      h('div.am-provider',
        h('div.am-provider-main',
          h('span.am-provider-dot', { 'data-ok': providerConfigured(provider) ? 'true' : 'false' }),
          h('span.am-provider-name', provider.name || provider.id),
          provider.preset ? null : h('span.am-badge', '自定义'),
          h('span.am-provider-meta', protocolLabel(state.protocols, provider.protocol) +
            ' · ' + (provider.models || []).length + ' 个模型')
        ),
        h('div.am-provider-actions',
          h('button.btn.sm', {
            type: 'button',
            onclick: () => openProviderDialog({
              provider: { ...provider, hasKey: provider.hasKey },
              presets: state.presets,
              protocols: state.protocols,
              existingIds: state.providers.map(item => item.id),
              signal,
              onSave: next => saveProvider(next, provider.id)
            })
          }, '编辑'),
          h('button.btn.sm.ghost', {
            type: 'button',
            disabled: state.providers.length <= 1 ? '' : null,
            title: state.providers.length <= 1 ? '至少要保留一个服务商' : '',
            onclick: async () => {
              const ok = await confirmDialog({
                title: '删除「' + (provider.name || provider.id) + '」？',
                body: '这个服务商下的模型会一起删掉。已经生成的总结和译文不受影响。',
                okText: '删除',
                danger: true,
                signal
              })
              if (!ok) return
              await saveProviders(state.providers.filter(item => item.id !== provider.id))
            }
          }, '删除')
        )
      )))
  }

  async function saveProvider (draft, originalId) {
    const next = state.providers.map(item => item.id === originalId ? draft : item)
    if (!state.providers.some(item => item.id === originalId)) next.push(draft)
    await saveProviders(next)
  }

  async function saveProviders (providers) {
    try {
      const res = await api.aiSaveSettings({ providers })
      if (res && res.settings) syncFrom(res.settings)
      paintProviders()
      paintActive()
      toast('模型配置已保存')
      onChange && onChange(res)
    } catch (err) {
      toast('保存失败：' + err.message, 'error')
    }
  }

  const addBtn = h('button.am-add-provider', {
    type: 'button',
    onclick: () => openProviderDialog({
      provider: null,
      presets: state.presets,
      protocols: state.protocols,
      existingIds: state.providers.map(item => item.id),
      signal,
      onSave: draft => saveProvider(draft, '')
    })
  }, '+ 添加模型提供商')

  paintProviders()
  paintActive()

  return {
    activeBox: h('div.am-active',
      h('div.am-active-row',
        h('div.am-active-field', activeBtn, activeMenu),
        testBtn
      ),
      testResult
    ),
    providersBox: h('div.am-providers-wrap', listBox, addBtn),
    refresh (settings) {
      syncFrom(settings)
      paintProviders()
      paintActive()
    }
  }
}
