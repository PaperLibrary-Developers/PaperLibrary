import { api } from './api.mjs'
import { h, toast } from './util.mjs'
import { createUpdateRestart, isWebViewHost } from './update-install.mjs'

export const restartUpdate = createUpdateRestart(() => api.applyUpdate())
export const restartHint = '重启会中断正在进行的 AI 请求。文献库将保留，更新完成后应用会自动打开。'

export function mountUpdateNotice () {
  let card, timer, generation = 0, dismissed = '', offered = ''
  const remove = () => { card?.remove(); card = null }

  function offer (key, title, hint, label, action) {
    if (dismissed === key || (offered === key && card)) return
    remove()
    offered = key
    const primary = h('button.btn.primary', { type: 'button', onclick: async () => {
      primary.disabled = true
      try { await action() } catch (err) {
        primary.disabled = false
        toast(err.message || '更新失败，请稍后重试', 'error')
      }
    } }, label)
    card = h('aside.update-notice', { 'aria-label': '软件更新' },
      h('strong', { role: 'status' }, title), h('div.hint', hint),
      h('div.update-actions', primary, h('button.btn.ghost', { type: 'button', onclick: () => {
        dismissed = key
        remove()
      } }, '稍后')))
    document.body.appendChild(card)
  }

  async function watch (snapshot) {
    const current = ++generation
    clearTimeout(timer)
    try { snapshot = snapshot || await api.updateStatus() } catch { return }
    if (current !== generation) return
    if (snapshot.phase === 'ready') {
      const v = snapshot.stagingVersion || snapshot.version
      if (isWebViewHost()) offer('ready:' + v, '新版 v' + v + ' 已下载', restartHint,
        '重启并更新', async () => { await restartUpdate(); remove() })
    } else if (snapshot.running || ['checking', 'downloading', 'verifying', 'verified', 'extracting'].includes(snapshot.phase)) {
      remove()
      timer = setTimeout(() => watch(), 1500)
    } else if (snapshot.phase === 'failed' && snapshot.version && current > 1) {
      toast('更新未完成，可在设置中重试。', 'error')
    }
  }

  async function download () {
    const snapshot = await api.startUpdateDownload()
    remove()
    void watch(snapshot)
    return snapshot
  }

  void watch()
  document.addEventListener('update:download-started', ev => watch(ev.detail))
  return {
    download,
    available: latest => {
      // A daily check can rediscover the version already staged on disk.
      if (offered === 'ready:' + latest.version) return
      offer('available:' + latest.tag, '发现新版本 ' + latest.tag, '可以继续使用，下载完成后再决定何时更新。',
        '下载更新', download)
    }
  }
}
