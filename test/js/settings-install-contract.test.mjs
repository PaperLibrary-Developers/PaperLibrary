import test from 'node:test'
import { missingUpdatePrefs } from '../../public/js/update-auto.mjs'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const settings = readFileSync(join(here, '../../public/js/views/settings.mjs'), 'utf8')

test('settings offers an explicit restart only in the desktop host', () => {
  assert.match(settings, /isWebViewHost\(\) && updateInstallBtn/)
  assert.match(settings, /await restartUpdate\(\)/)
  assert.match(settings, /重启并更新/)
  assert.match(settings, /fallbackInstallMessage\(\)/)
})

test('auto-download remains optional and the control explains installation is manual', () => {
  assert.match(settings, /autoDownloadEnabled\(state.prefs\)/)
  assert.match(settings, /自动下载默认关闭/)
  assert.match(settings, /不会静默安装/)
})

test('a migrated profile respects saved updater choices and preserves explicit local settings', () => {
  assert.deepEqual(missingUpdatePrefs({ updateAutoDownload: false }, {
    updateAutoCheck: false, updateAutoDownload: true, updateLastCheckAt: 123, updateSkippedVersion: {}
  }), { updateAutoCheck: false, updateLastCheckAt: 123 })
})
