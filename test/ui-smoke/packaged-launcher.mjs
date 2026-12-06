// CI only: attach to the *unpacked launcher's* WebView2. Never start or navigate a browser.
import { spawn, spawnSync } from 'node:child_process'
import { readFile } from 'node:fs/promises'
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
          return
        }
        last = JSON.stringify(state)
      } catch (err) { last = err.message }
      await delay(250)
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
