import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { GLASS_PALETTES, glassPalette, isGlassPalette } from '../../public/js/state/glass-palette.mjs'

test('stored glass pigment IDs round-trip; absent, invalid or inherited values fall back to mint', () => {
  for (const id of Object.keys(GLASS_PALETTES)) {
    assert.ok(isGlassPalette(id))
    assert.equal(glassPalette(id), id)
  }
  for (const id of [null, 0, {}, '', 'unknown', 'constructor', '__proto__']) {
    assert.equal(isGlassPalette(id), false)
    assert.equal(glassPalette(id), 'mint')
  }
})

const css = readFileSync(new URL('../../public/liquid-glass.css', import.meta.url), 'utf8')
const luminance = hex => {
  const [r, g, b] = hex.slice(1).match(/../g).map(x => parseInt(x, 16) / 255)
    .map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
  return .2126 * r + .7152 * g + .0722 * b
}

test('both appearance modes supply four glow colors and readable primary-button ink for every pigment', () => {
  for (const theme of ['', '[data-theme="night"]']) {
    const glows = new Set()
    for (const id of Object.keys(GLASS_PALETTES)) {
      const selector = 'html[data-skin="glass"]' + (id === 'mint' ? '' : '[data-glass-palette="' + id + '"]') + theme
      const block = css.split(selector + ' {').slice(1).map(s => s.split('}')[0]).find(s => s.includes('--lens-face:'))
      assert.ok(block, selector)
      const token = (name, size) => {
        const color = block.match(new RegExp('--' + name + ': (#[0-9a-f]{' + size + '});'))
        assert.ok(color, selector + ' needs ' + name)
        return color[1]
      }
      glows.add(['nw', 'ne', 'sw', 'se'].map(c => token('glow-' + c, 8)).join('/'))
      const ink = luminance(token('lens-ink', 6))
      for (const stop of ['lens-face', 'lens-foot']) {
        assert.ok((luminance(token(stop, 6)) + .05) / (ink + .05) >= 4.5, selector + ' needs readable ' + stop)
      }
    }
    assert.equal(glows.size, Object.keys(GLASS_PALETTES).length)
  }
})

test('the selector retains the original IDs first and labels monochrome as a glass pigment', () => {
  assert.deepEqual(Object.entries(GLASS_PALETTES), [
    ['mint', '薄荷青'], ['mist', '海雾蓝'], ['wisteria', '藤花紫'],
    ['mono', '经典黑白'], ['amber', '琥珀金'], ['rose', '烟霞玫瑰'], ['olive', '鼠尾草橄榄']
  ])
})

test('monochrome optics start with achromatic pigment and keep light sources distinct', () => {
  for (const theme of ['', '[data-theme="night"]']) {
    const selector = 'html[data-skin="glass"][data-glass-palette="mono"]' + theme
    const body = css.split(selector + ' {')[1].split('}')[0]
    const colors = [...body.matchAll(/#([\da-f]{2})([\da-f]{2})([\da-f]{2})(?:[\da-f]{2})?;/gi)]
    assert.equal(colors.length, 13)
    for (const [, r, g, b] of colors) assert.ok(r === g && g === b, selector)
    const sources = [...body.matchAll(/--glow-(?:nw|ne|sw|se): #(\w{6})/g)].map(m => m[1])
    assert.equal(new Set(sources).size, 4)
  }
})

test('new palette inks contrast on the neutral reading surface and active pill in both modes', () => {
  const ratio = (a, b) => (Math.max(a, b) + .05) / (Math.min(a, b) + .05)
  for (const [theme, surface] of [['', '#ffffff'], ['[data-theme="night"]', '#212121']]) {
    for (const id of ['mono', 'amber', 'rose', 'olive']) {
      const body = css.split('html[data-skin="glass"][data-glass-palette="' + id + '"]' + theme + ' {')[1].split('}')[0]
      const pigment = key => luminance(body.match(new RegExp('--' + key + ': (#[0-9a-f]{6});'))[1])
      assert.ok(ratio(pigment('accent-text'), pigment('accent-soft')) >= 4.5, id + ': active pill')
      assert.ok(ratio(pigment('accent'), luminance(surface)) >= 3, id + ': focus ring')
    }
  }
})
