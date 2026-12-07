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
    async function snap (file, description, phaseMs = 0) {
      await ev("document.querySelector('#notice-ok-btn')?.click(); document.querySelector('#api-key-hint .api-key-hint-close')?.click()")
      await ev('document.fonts.ready.then(() => true)')
      await ev(`(async () => { for (const a of document.getAnimations()) if (a.animationName === 'glass-ambient-drift' || a.animationName?.startsWith('glass-atmosphere-')) { a.pause(); a.currentTime = ${phaseMs}; } await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return true })()`)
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
    manifest.probes.backdropSyntax = await ev(`CSS.supports('backdrop-filter','url(#probe)')`)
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
    await seed('示例 A：紫精客体的选择性识别', 2025, true)
    await seed('示例 B：主体结构与识别对照', 2023, false)
    await go('#/timeline', "document.querySelectorAll('#outlet .tl-item').length === 2")
    await go('#/', "!!document.querySelector('#outlet .fld-home-title')")
    manifest.probes.appearance = await ev("({ skin:document.documentElement.dataset.skin, theme:document.documentElement.dataset.theme, reducedMotion:matchMedia('(prefers-reduced-motion:reduce)').matches, glowName:getComputedStyle(document.body,'::before').animationName, glowDuration:getComputedStyle(document.body,'::before').animationDuration })")
    if (manifest.probes.appearance.skin !== 'glass' || manifest.probes.appearance.theme !== 'paper') throw new Error('Unexpected initial appearance')
    await snap('01-home-light.png', '浅色首页，同一合成文献库。')
    await go('#/search', "!!document.getElementById('search-page-input')")
    await ev("document.getElementById('search-page-input').focus()")
    if (!await ev("document.activeElement?.id === 'search-page-input'")) throw new Error('Local search is not focusable')
    await call('Input.insertText', { text: '紫精' })
    await until("document.getElementById('search-page-input')?.value === '紫精' && document.getElementById('outlet')?.innerText.includes('示例 A：紫精客体的选择性识别') && !document.getElementById('outlet')?.innerText.includes('示例 B：主体结构与识别对照')", 'local search matches only the fixture A')
    manifest.probes.localSearch = true
    manifest.probes.searchButtonBounds = await ev(`document.querySelector('.hero-search .btn.primary')?.getBoundingClientRect().toJSON()`)
    if (!manifest.probes.searchButtonBounds) throw new Error('Missing search primary button')

    await snap('02-search-light.png', '浅色本地检索：键入紫精，合成文献只保留匹配项。')
    await go('#/', "!!document.querySelector('#outlet .fld-home-title')")
    await ev("document.getElementById('theme-toggle').click()")
    await until("document.documentElement.dataset.theme === 'night'", 'dark theme')
    await delay(1650)
    await snap('03-home-dark.png', '深色首页，使用应用原有切换按钮。')
    {
      const rootPalette = "document.documentElement.dataset.glassPalette"
      const optionBase = '#appearance-palette input[name="glass-palette"]'
      const settingsReady = "!!document.querySelector(" + JSON.stringify(optionBase) + ")"
      const homeReady = "!!document.querySelector('#outlet .fld-home-title')"
      const settingRoute = '#/settings?panel=prefs'
      const getLook = () => ev(`(() => {
        const button = document.querySelector('#topbar .btn.primary')
        const glow = getComputedStyle(document.body,'::before')
        const veil = getComputedStyle(document.body,'::after')
        const ctrl = button && getComputedStyle(button)
        return { palette: ${rootPalette}, mode: document.documentElement.dataset.theme,
          glow: glow.backgroundImage, duration: glow.animationDuration,
          veil: veil.backgroundImage, motion: veil.animationName, period: veil.animationDuration,
          mask: veil.maskImage,
          veilDisplay: veil.display, glowDisplay: glow.display, veilTransform: veil.transform,
          button: ctrl?.backgroundImage, fill: ctrl?.backgroundColor, ink: ctrl?.color }
      })()`)
      await go(settingRoute, settingsReady)
      const choices = await ev(`Array.from(document.querySelectorAll(${JSON.stringify(optionBase)}), i=>({id:i.value,label:i.closest('label')?.innerText.trim()}))`)
      const legacy = ['mint','mist','wisteria']
      const expected = 7
      if (choices.length !== expected || new Set(choices.map(c=>c.id)).size !== expected ||
          !legacy.every(id => choices.some(c=>c.id===id)) ||
          choices.some(c=>!c.label || !/^[a-z][a-z0-9-]*$/.test(c.id))) throw new Error('Incorrect palette choices')
      if (manifest.variant === 'candidate' && !choices.some(c=>c.label.includes('黑白'))) throw new Error('Missing neutral palette')
      const firstNew = choices.find(c=>!legacy.includes(c.id))?.id ?? choices.at(-1).id
      manifest.probes.paletteChoices = choices
      manifest.probes.paletteModes = {}
      for (const mode of ['paper','night']) {
        const state = manifest.probes.paletteModes[mode] = {}
        await go(settingRoute, settingsReady)
        await ev("(() => { const e=document.querySelector('#appearance-theme'); e.value=" + JSON.stringify(mode) + "; e.dispatchEvent(new Event('change',{bubbles:true})); })()")
        await until("document.documentElement.dataset.theme === " + JSON.stringify(mode), 'selected theme ' + mode)
        for (const {id:key, label} of choices) {
          await go(settingRoute, settingsReady)
          const id = optionBase + '[value="' + key + '"]'
          await ev("document.querySelector(" + JSON.stringify(id) + ").click()")
          await until(rootPalette + " === " + JSON.stringify(key), 'visible palette ' + key)
          if (mode === 'paper' && key === firstNew) {
            let stored = null
            for (let i = 0; i < 25; ++i) {
              stored = (await json(base + '/api/prefs')).prefs?.glassPalette
              if (stored === key) break
              await delay(120)
            }
            if (stored !== key) throw new Error('Palette was not persisted by the packaged application')
            await call('Page.reload', { ignoreCache: true })
            await until(settingsReady + ' && ' + rootPalette + ' === ' + JSON.stringify(key), 'persisted palette after reload')
            if (!await ev('document.querySelector(' + JSON.stringify(id) + ').checked')) throw new Error('Persisted radio not checked')
            manifest.probes.paletteSavedAfterReload = true
            if (manifest.variant === 'candidate') await snap('palette-settings.png','设置中的扩展色系选择')
          }
          await go('#/', homeReady)
          await delay(450)
          const look = state[key] = await getLook()
          if (!look.glow.includes('gradient(') || !look.button || !look.fill) {
            throw new Error('Palette/glow tokens not applied: ' + key + '/' + mode)
          }
          if (manifest.variant === 'candidate') {
            if (!look.veil.includes('gradient(') || look.motion !== 'glass-atmosphere-' + key || look.veilDisplay === 'none') {
              throw new Error('Missing individual atmosphere layer: ' + key + '/' + mode + ': ' + JSON.stringify(look))
            }
            if (key === 'mono' || key === 'rose') {
              const opaque = /^url\("([^"]+)"\)$/.exec(look.mask)
              if (!opaque) throw new Error('SVG mask not applied: ' + key + ' ' + look.mask)
              const u = new URL(opaque[1], base)
              const expectedMask = key === 'mono' ? '/glass-smoke-mask.svg' : '/glass-veil-mask.svg'
              if (u.origin !== base || !u.pathname.endsWith(expectedMask)) throw new Error('Unexpected mask resource: ' + u.href)
              const resource = await fetch(u, { redirect: 'error', signal: AbortSignal.timeout(3000) })
              if (!resource.ok || !(await resource.text()).includes('<svg')) throw new Error('Missing packaged local mask: ' + key)
            }
            await snap(mode + '-' + key + '.png', label + ((mode === 'paper') ? '浅色' : '深色') + '首页')
            if (key === 'mono') {
              const first = await getLook()
              await snap(mode + '-mono-8s.png', label + '同一窗口 8 秒烟雾帧', 8000)
              const later = await getLook()
              if (first.veilTransform === later.veilTransform) throw new Error('Mono smoke did not move across sampled phases')
              ;(manifest.probes.monoPhases ||= {})[mode] = [first.veilTransform, later.veilTransform]
            }
          }
        }
        const looks = Object.values(state)
        if (manifest.variant === 'candidate' && new Set(looks.map(v=>v.motion)).size !== expected) throw new Error('Motion names are not unique')

        if (new Set(looks.map(v=>v.glow)).size !== expected || new Set(looks.map(v=>v.fill)).size !== expected) {
          throw new Error('Palette changes failed to recolor both glow and primary button: ' + mode)
        }
      }
    }
    if (manifest.variant === 'candidate') {
      await call('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] })
      await until("getComputedStyle(document.body, '::after').animationName === 'none' && getComputedStyle(document.body, '::after').display !== 'none'", 'reduced motion keeps a static atmosphere')
      manifest.probes.reducedMotionStatic = true
      await call('Emulation.setEmulatedMedia', { features: [{ name: 'forced-colors', value: 'active' }] })
      await until("getComputedStyle(document.body, '::before').display === 'none' && getComputedStyle(document.body, '::after').display === 'none'", 'forced colors hides decoration')
      manifest.probes.forcedColorsNoDecoration = true
    }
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
