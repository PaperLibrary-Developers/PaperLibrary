// CI only: attach to the *unpacked launcher's* WebView2. Never start or navigate a browser.
import { spawn, spawnSync } from 'node:child_process'
import { readFile, mkdir, writeFile } from 'node:fs/promises'
import { createHash } from 'node:crypto'
import { createServer } from 'node:net'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'

const base = 'http://127.0.0.1:4321'
const timeout = 1500

// Evaluated inside the page. A successful navigation, backend response, or the static splash
// is not a booted app. The routed view is only painted after its folder API request succeeds.
export function homeState () {
  return {
    url: location.href,
    native: !!globalThis.chrome?.webview && globalThis.paperlibraryNativeEndNotePicker === true,
    version: document.documentElement.dataset.uiVersion || '',
    shell: !!document.querySelector('#app:not([hidden]) #outlet') && !document.getElementById('boot'),
    home: !!document.querySelector('#outlet .start-title, #outlet .fld-home-title')
  }
}

export function homeReady (s, tag) {
  return !!s && [base + '/', base + '/#/'].includes(s.url) && s.native === true &&
    !!tag && s.version === tag && s.shell === true && s.home === true
}

function freePort (port) {
  return new Promise((resolve, reject) => {
    const socket = createServer().once('error', reject)
    socket.listen(port, '127.0.0.1', () => {
      const chosen = socket.address().port
      socket.close(err => err ? reject(err) : resolve(chosen))
    })
  })
}

async function json (url) {
  const res = await fetch(url, { signal: AbortSignal.timeout(timeout), redirect: 'error' })
  if (!res.ok) throw new Error(url + ': HTTP ' + res.status)
  return res.json()
}

export function debuggerForHome (targets, port) {
  for (const t of targets) {
    if (t.type !== 'page' || ![base + '/', base + '/#/'].includes(t.url)) continue
    const ws = URL.parse(t.webSocketDebuggerUrl)
    if (ws?.protocol === 'ws:' && ['localhost', '127.0.0.1'].includes(ws.hostname) &&
        ws.port === String(port) && ws.pathname.startsWith('/devtools/page/')) return ws.href
  }
  return null
}

export async function evaluateHome (url) {
  const ws = new WebSocket(url)
  try {
    return await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('WebView2 CDP evaluation timed out')), timeout)
      const finish = (cb, value) => { clearTimeout(timer); cb(value) }
      ws.onopen = () => ws.send(JSON.stringify({
        id: 1, method: 'Runtime.evaluate',
        params: { expression: '(' + homeState.toString() + ')()', returnByValue: true }
      }))
      ws.onmessage = ({ data }) => {
        try {
          const msg = JSON.parse(data)
          if (msg.id !== 1) return
          if (msg.error || msg.result?.exceptionDetails) throw new Error('CDP: ' + JSON.stringify(msg))
          finish(resolve, msg.result?.result?.value)
        } catch (err) { finish(reject, err) }
      }
      ws.onclose = ws.onerror = () => finish(reject, new Error('WebView2 CDP connection closed'))
    })
  } finally { ws.close() }
}

async function run (packageDir) {
  // Do not attach to, shut down or focus a user's service on a developer machine.
  if (process.platform !== 'win32' || process.env.GITHUB_ACTIONS !== 'true') {
    throw new Error('Only run the packaged launcher on an isolated Windows Actions runner')
  }
  const exe = path.join(packageDir, 'PaperLibrary.exe')
  const dataDir = path.join(packageDir, 'data')
  const { tag } = JSON.parse(await readFile(path.join(packageDir, 'version.json'), 'utf8'))
  await freePort(4321).catch(err => { throw new Error('Launcher requires unused port 4321: ' + err.message) })
  const port = await freePort(0)
  const child = spawn(exe, [], {
    cwd: packageDir, stdio: 'ignore', env: {
      ...process.env, LV_HOST: '127.0.0.1', LV_DATA_DIR: dataDir, PAPERLIB_SKIP_MIGRATE: '1',
      PAPERLIB_UPDATER_HOME: path.join(packageDir, 'smoke-updater'), PAPERLIB_WEBVIEW_DEBUG_PORT: String(port)
    }
  })
  let failure, last = 'starting launcher'
  child.on('error', err => { failure = err })
  try {
    const deadline = Date.now() + 60000
    let verified
    while (Date.now() < deadline) {
      if (failure) throw failure
      if (child.exitCode !== null || child.signalCode !== null) throw new Error('Launcher exited: ' + child.exitCode)
      try {
        const health = await json(base + '/api/health')
        if (!health.ok || health.app !== 'literature-vault' ||
            path.relative(dataDir, health.dataDir) !== '') throw new Error('Unexpected backend/data directory')
        const targets = await json('http://127.0.0.1:' + port + '/json/list')
        const ws = debuggerForHome(targets, port)
        if (!ws) throw new Error('No homepage CDP target; pages: ' + targets.map(t => t.url).join(', '))
        const state = await evaluateHome(ws)
        if (homeReady(state, tag)) {
          console.log('Packaged PaperLibrary.exe WebView2 homepage verified:', state)
          verified = { ws, state }
          break
        }
        last = JSON.stringify(state)
      } catch (err) { last = err.message }
      await delay(250)
    }
    if (verified) {
      if (process.env.PL_UI_SCREENSHOT_DIR) await captureEvidence(verified, path.resolve(process.env.PL_UI_SCREENSHOT_DIR))
      return
    }
    throw new Error('Packaged launcher did not boot its WebView2 homepage; last probe: ' + last)
  } catch (err) {
    const log = await readFile(path.join(dataDir, 'logs', 'launcher.log'), 'utf8').catch(() => '(not created)')
    console.error('Packaged launcher log (tail):\n' + log.slice(-6000))
    throw err
  } finally {
    // Only the child we started and its descendants; never kill by image name or shut down by port.
    if (child.pid && child.exitCode === null && child.signalCode === null) {
      const kill = spawnSync('taskkill.exe', ['/PID', String(child.pid), '/T', '/F'],
        { encoding: 'utf8', timeout: 10000, windowsHide: true })
      if (kill.status !== 0) throw new Error('Launcher tree cleanup failed: ' + (kill.error || kill.stderr || kill.stdout))
    }
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  run(path.resolve(process.argv[2])).catch(err => { console.error(err); process.exitCode = 1 })
}

// The optional evidence path runs only after the launcher's own native bridge, tag,
// routed homepage and exact isolated backend were positively identified above.
async function captureEvidence ({ ws: target, state }, dir) {
  if (process.platform !== 'win32' || process.env.GITHUB_ACTIONS !== 'true' ||
      process.env.RUNNER_OS !== 'Windows' || !process.env.RUNNER_TEMP) {
    throw new Error('Windows CI isolation is required for screenshots')
  }
  await mkdir(dir, { recursive: true })
  const ws = new WebSocket(target)
  const pending = new Map()
  let seq = 0
  const manifest = {
    platform: process.platform, runner: process.env.RUNNER_OS, tag: state.version,
    variant: process.env.PL_UI_VARIANT || null, sourceSha: process.env.PL_UI_SOURCE_SHA || null,
    workflowSha: process.env.GITHUB_SHA || null, run: process.env.GITHUB_RUN_ID || null,
    nativeBoot: state, evidence: 'Real WebView2 content surface in packaged PaperLibrary.exe; not Windows desktop chrome.',
    fixture: 'Two synthetic records, no PDFs, no generated summaries, no external search submitted.',
    captures: [], probes: {}
  }
  try {
    await new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('WebView2 connection timeout')), 5000)
      ws.onopen = () => { clearTimeout(t); resolve() }
      ws.onerror = () => { clearTimeout(t); reject(new Error('WebView2 connection error')) }
    })
    ws.onmessage = ({ data }) => {
      const m = JSON.parse(data)
      const p = pending.get(m.id)
      if (!p) return
      pending.delete(m.id)
      clearTimeout(p.t)
      if (m.error) p.reject(new Error(p.method + ': ' + m.error.message))
      else p.resolve(m.result)
    }
    function call (method, params = {}) {
      const id = ++seq
      return new Promise((resolve, reject) => {
        const t = setTimeout(() => { pending.delete(id); reject(new Error(method + ' timeout')) }, 14000)
        pending.set(id, { method, t, resolve, reject })
        ws.send(JSON.stringify({ id, method, params }))
      })
    }
    async function ev (expression) {
      const r = await call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text)
      return r.result.value
    }
    async function until (expression, label, ms = 10000) {
      const end = Date.now() + ms
      do { if (await ev(expression)) return; await delay(120) } while (Date.now() < end)
      throw new Error('Required UI state missing: ' + label)
    }
    async function go (route, condition) {
      await ev('location.hash = ' + JSON.stringify(route))
      await until(condition, route)
    }
    async function clickText (region, text) {
      await ev('(() => { const b = Array.from(document.querySelectorAll(' + JSON.stringify(region) +
        ')).find(el => el.textContent.trim() === ' + JSON.stringify(text) + ' && el.getClientRects().length);' +
        ' if (!b) throw new Error("visible button missing"); b.click(); })()')
    }
    async function snap (file, description) {
      await ev("document.querySelector('#notice-ok-btn')?.click()")
      await ev('document.fonts.ready.then(() => true)')
      await delay(300)
      const info = await ev('({ hash: location.hash, width: innerWidth, height: innerHeight, dpr: devicePixelRatio, native: !!chrome.webview && !!window.paperlibraryNativeEndNotePicker })')
      if (!info.native) throw new Error('Lost native WebView2 identity')
      const png = Buffer.from((await call('Page.captureScreenshot',
        { format: 'png', fromSurface: true, captureBeyondViewport: false })).data, 'base64')
      if (png.length < 1024 || png.subarray(0, 8).toString('hex') !== '89504e470d0a1a0a') throw new Error('Invalid capture: ' + file)
      info.pngWidth = png.readUInt32BE(16); info.pngHeight = png.readUInt32BE(20)
      await writeFile(path.join(dir, file), png)
      manifest.captures.push({ file, description, ...info, sha256: createHash('sha256').update(png).digest('hex') })
      console.log('Captured', file, info.pngWidth, info.pngHeight)
    }
    await call('Page.enable')
    await call('Network.enable')
    // Belt and suspenders: do not let this presentation test contact external search/AI APIs.
    await call('Network.setBlockedURLs', { urls: [base + '/api/external/search*', base + '/api/external/lookup*'] })
    await call('Emulation.setDeviceMetricsOverride', { width: 1360, height: 860, deviceScaleFactor: 1, mobile: false })
    await call('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'no-preference' }] })
    manifest.userAgent = await ev('navigator.userAgent')
    const existing = await json(base + '/api/papers?all=1')
    if (!Array.isArray(existing.items) || existing.items.length || Number(existing.total || 0)) {
      throw new Error('Refusing screenshots against a nonempty or unknown library')
    }
    async function seed (title, year, starred) {
      const res = await fetch(base + '/api/papers', {
        method: 'POST', headers: { 'Content-Type': 'application/json', Origin: base }, redirect: 'error', signal: AbortSignal.timeout(6000),
        body: JSON.stringify({ title, year, starred, authors: ['示例作者'], venue: '验收用合成样例', type: 'article',
          folder: '界面验收', tags: ['测试样本'], summary: '仅用于验证界面，不代表实际论文或科研结论。' })
      })
      if (res.status !== 201) throw new Error('Fixture create HTTP ' + res.status)
      const data = await res.json()
      if (!data.ok || !data.paper?.id) throw new Error('Missing fixture ID')
      return data.paper.id
    }
    const id = await seed('示例 A：紫精客体的选择性识别', 2025, true)
    await seed('示例 B：主体结构与识别对照', 2023, false)
    await go('#/timeline', "document.querySelectorAll('#outlet .tl-item').length === 2")
    await go('#/', "!!document.querySelector('#outlet .fld-home-title')")
    manifest.probes.glow = await ev("({ skin: document.documentElement.dataset.skin, animation: getComputedStyle(document.body,'::before').animationName, duration: getComputedStyle(document.body,'::before').animationDuration })")
    await snap('01-home.png', '文件夹主页；光晕是否移动以计算样式为准，单帧不能证明。')
    await go('#/paper/' + encodeURIComponent(id), "!!document.querySelector('#read-view-summary')")
    await ev("document.querySelector('#read-panel').scrollIntoView({block:'center',behavior:'instant'})")
    manifest.probes.summaryEmpty = await ev("({ dimensions: Array.from(document.querySelectorAll('#read-view-summary .sum-dim'), e => e.textContent), text: document.querySelector('#read-view-summary').innerText.slice(0,520) })")
    await snap('02-detail.png', '无 PDF、未运行模型的合成文献；AI 总结空状态。')
    await go('#/search', "!!document.querySelector('#search-tabs button')")
    await clickText('#search-tabs button', '🌐 网络检索')
    await clickText('#external-zone .ext-toolbar button', '筛选 ▾')
    await until("Array.from(document.querySelectorAll('#external-zone .ext-toolbar button')).some(b=>b.textContent.includes('收起筛选') && b.getClientRects().length)", 'opened online filters, empty query')
    manifest.probes.onlineFilters = await ev("({ placeholders: Array.from(document.querySelectorAll('#external-zone input'), e=>e.getClientRects().length?e.placeholder:null).filter(Boolean), applyVisible: Array.from(document.querySelectorAll('#external-zone button')).some(b=>b.textContent.trim()==='应用筛选' && b.getClientRects().length>0) })")
    await snap('03-search.png', '网络检索：空关键词，仅展开筛选；未提交外部检索。')
    await go('#/timeline', "document.querySelectorAll('#outlet .tl-item').length === 2")
    manifest.probes.timeline = await ev("(() => { const e=document.querySelector('#outlet .tl-item'); e.scrollIntoView({block:'center',behavior:'instant'}); e.focus(); return { tabIndex:e.tabIndex, role:e.getAttribute('role'), focus:document.activeElement===e }; })()")
    await snap('04-timeline.png', '时间线与首篇文献的焦点状态；Enter 导航结果见清单。')
    if (manifest.probes.timeline.focus) {
      for (const type of ['keyDown', 'keyUp']) await call('Input.dispatchKeyEvent', { type, key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 })
      const expected = '#/paper/' + encodeURIComponent(id)
      const end = Date.now() + 3500
      while ((await ev('location.hash')) !== expected && Date.now() < end) await delay(120)
      manifest.probes.timeline.enterOpensExpectedPaper = (await ev('location.hash')) === expected && await ev("!!document.querySelector('#read-view-summary') || !!document.querySelector('#outlet')")
    } else manifest.probes.timeline.enterOpensExpectedPaper = false
    manifest.complete = true
  } catch (err) {
    manifest.complete = false
    manifest.error = err.message
    throw err
  } finally {
    for (const p of pending.values()) clearTimeout(p.t)
    ws.close()
    manifest.recordedUTC = new Date().toISOString()
    await writeFile(path.join(dir, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n')
  }
}
