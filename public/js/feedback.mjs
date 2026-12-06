import { h, toast } from './util.mjs'
import { render as renderMarkdown } from './markdown.mjs'

const ISSUE_URL = 'https://github.com/PaperLibrary-Developers/PaperLibrary/issues/new'
const FEEDBACK_URL = 'https://formspree.io/f/xzegpoyz'
const NEW_TAB_ICON = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3H4a1 1 0 0 0-1 1v8a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1V8M10 3h3v3m0-3L7 9"/></svg>'

export function openFeedback () {
  const heading = h('h2.fld-title#feedback-heading', '反馈')
  const close = h('button.fld-x', {
    type: 'button', 'aria-label': '关闭反馈', onclick: () => dialog.close()
  }, '×')
  const issue = h('a.btn', {
    href: ISSUE_URL, target: '_blank', rel: 'noopener noreferrer',
    'aria-label': 'Issues（在新标签页打开 GitHub）', autofocus: true
  }, 'Issues', h('img.feedback-github', { src: '/mark-github.svg', alt: '', width: 16, height: 16 }),
  h('span.feedback-icon', { html: NEW_TAB_ICON }))
  const writeFeedback = h('button.btn.primary', {
    type: 'button', onclick: () => {
      heading.textContent = '我要立即反馈！'
      dialog.classList.add('feedback-dialog--form')
      showFeedbackForm(dialog, body, close)
    }
  }, '我要立即反馈！')
  const body = h('div.feedback-body', h('div.feedback-options', issue, writeFeedback))
  const dialog = h('dialog.feedback-dialog', { 'aria-labelledby': heading.id },
    h('div.fld-head', heading, close), body)
  dialog.addEventListener('cancel', event => { if (close.disabled) event.preventDefault() })
  dialog.addEventListener('close', () => dialog.remove(), { once: true })
  document.body.appendChild(dialog)
  dialog.showModal()
}

function showFeedbackForm (dialog, body, close) {
  const title = h('input.input#feedback-title', { name: 'subject', required: true, maxlength: 160 })
  const description = h('textarea.textarea#feedback-description', {
    name: 'message', required: true, maxlength: 10000, rows: 8,
    placeholder: '请描述你遇到的问题或建议。'
  })
  const preview = h('div.feedback-preview.md', { hidden: true, tabindex: 0, 'aria-label': '描述预览' })
  const writeButton = h('button.btn.sm', {
    type: 'button', 'aria-pressed': 'true', onclick: () => setPreview(false)
  }, '编写')
  const previewButton = h('button.btn.sm', {
    type: 'button', 'aria-pressed': 'false', onclick: () => setPreview(true)
  }, '预览')
  function setPreview (show) {
    writeButton.setAttribute('aria-pressed', String(!show))
    previewButton.setAttribute('aria-pressed', String(show))
    description.hidden = show
    preview.hidden = !show
    if (show) {
      preview.innerHTML = renderMarkdown(description.value) || '<p class="hint">暂无内容可预览。</p>'
    }
  }

  const status = h('div.feedback-status', { role: 'status' })
  const submit = h('button.btn.primary', { type: 'submit' }, '确认提交')
  const fields = h('fieldset.feedback-fields',
    h('label.feedback-label', { for: title.id }, '标题'), title,
    h('label.feedback-label', { for: description.id }, '详细描述'),
    h('div.feedback-editor',
      h('div.feedback-modes', { role: 'group', 'aria-label': '描述编辑模式' }, writeButton, previewButton),
      description, preview),
    h('div.feedback-footer', h('p.hint', '标题与描述将通过 Formspree 发送给项目维护者。'), submit))
  const form = h('form.feedback-form', { novalidate: true }, fields, status)

  form.addEventListener('submit', async event => {
    event.preventDefault()
    if (fields.disabled) return
    const subject = title.value.trim()
    const message = description.value.trim()
    if (!subject || !message) {
      const missingField = subject ? description : title
      if (missingField === description) setPreview(false)
      missingField.focus()
      status.textContent = subject ? '请输入详细描述。' : '请输入标题。'
      return
    }

    fields.disabled = close.disabled = true
    status.textContent = '正在提交反馈…'
    const payload = new FormData()
    payload.set('subject', subject)
    payload.set('message', message)
    try {
      const response = await fetch(FEEDBACK_URL, {
        method: 'POST',
        headers: { Accept: 'application/json' },
        body: payload,
        signal: AbortSignal.timeout(15000),
        redirect: 'error'
      })
      if (response.status === 429) {
        status.textContent = '反馈提交过于频繁，请稍后再试。'
        return
      }
      const result = response.ok ? await response.json() : null
      if (result && !result.error && !result.errors &&
        (typeof result.next === 'string' || result.ok === true)) {
        dialog.close()
        toast('反馈已提交')
        return
      }
      status.textContent = '反馈服务未接受提交。内容已保留，请稍后再试。'
    } catch (error) {
      status.textContent = error.name === 'TimeoutError'
        ? '等待反馈服务响应超时。内容已保留。'
        : '无法确认反馈是否提交。内容已保留，请检查网络连接。'
    } finally {
      fields.disabled = close.disabled = false
      if (dialog.open) submit.focus()
    }
  })
  body.replaceChildren(form)
  title.focus()
}
