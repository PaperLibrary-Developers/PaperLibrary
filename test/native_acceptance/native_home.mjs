// Observe an already-running packaged WebView2, never open an independent browser or fake its bridge.
import { setTimeout as delay } from 'node:timers/promises'
import { debuggerForHome, evaluateHome, homeReady } from '../ui-smoke/packaged-launcher.mjs'

const [port, tag] = process.argv.slice(2)
let last
const end = Date.now() + 65000
while (Date.now() < end) {
  try {
    const res = await fetch('http://127.0.0.1:' + Number(port) + '/json/list', {
      signal: AbortSignal.timeout(1500), redirect: 'error'
    })
    const target = debuggerForHome(await res.json(), Number(port))
    if (target) {
      const state = await evaluateHome(target)
      if (homeReady(state, tag)) {
        console.log('WebView2 home:', JSON.stringify(state))
        process.exit(0)
      }
      last = state
    }
  } catch (err) { last = err.message }
  await delay(250)
}
throw new Error('No native home ' + tag + ': ' + JSON.stringify(last))
