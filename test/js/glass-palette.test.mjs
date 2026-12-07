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
