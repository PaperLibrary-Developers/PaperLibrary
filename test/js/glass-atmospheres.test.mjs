import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { GLASS_PALETTES } from '../../public/js/state/glass-palette.mjs'

const css = readFileSync(new URL('../../public/liquid-glass.css', import.meta.url), 'utf8')
const sceneBlocks = [...css.matchAll(/([^{}\n]+)\s*\{([^{}]*--air-motion:[^{}]+)\}/g)]
  .map(([, selector, declarations]) => [selector.trim(), declarations])
const glass = 'html[data-skin="glass"]'

test('every glass palette has its own scene geometry, motif, and slow motion', () => {
  const ids = Object.keys(GLASS_PALETTES)
  assert.equal(sceneBlocks.length, ids.length)
  const scenes = new Set()
  const motifs = new Set()
  for (const id of ids) {
    const selector = id === 'mint' ? glass : glass + '[data-glass-palette="' + id + '"]'
    const block = sceneBlocks.find(([sel]) => sel === selector)?.[1]
    assert.ok(block, id)
    const token = key => block.match(new RegExp('--air-' + key + ':\\s*([^;]+);'))?.[1]
    const duration = Number(token('period')?.replace(/s$/, ''))
    assert.ok(duration >= 45 && duration <= 90, id + ' period')
    assert.equal(token('motion'), 'glass-atmosphere-' + id)
    assert.ok(token('scene') && token('motif') && token('stencil'), id)
    scenes.add(token('scene').replace(/var\(--glow-\w+\)/g, 'G'))
    motifs.add(token('motif').replace(/var\(--glow-\w+\)/g, 'G'))
    const start = css.indexOf('@keyframes ' + token('motion') + ' {')
    assert.ok(start >= 0)
    const frames = css.slice(start, css.indexOf('\n  }', start))
    assert.match(frames, /0%, 100% \{ transform: none; \}/)
    assert.doesNotMatch(frames, /opacity:|filter:|background:/)
  }
  assert.equal(scenes.size, ids.length)
  assert.equal(motifs.size, ids.length)
})

test('reduced motion has no timeline; both layers are noninteractive and hidden for accessibility overrides', () => {
  assert.match(css, /body::before,\s*html\[data-skin="glass"\] body::after\s*\{[^}]*position: fixed;[^}]*pointer-events: none;/)
  assert.match(css, /@media \(prefers-reduced-motion: no-preference\) \{\s*html\[data-skin="glass"\] body::after \{\s*animation: var\(--air-motion\)/)
  assert.match(css, /@media \(prefers-reduced-transparency: reduce\), \(prefers-contrast: more\), \(forced-colors: active\) \{[\s\S]*?body::before,\s*html\[data-skin="glass"\] body::after \{ display: none; \}/)
})

test('artwork is bundled locally without runnable scripts or embedded animations', () => {
  const masks = [...css.matchAll(/--air-stencil: url\("\.\/(glass-[\w-]+\.svg)"\);/g)].map(([, name]) => name)
  assert.deepEqual(masks, ['glass-smoke-mask.svg', 'glass-veil-mask.svg'])
  for (const f of masks) {
    const svg = readFileSync(new URL('../../public/' + f, import.meta.url), 'utf8')
    assert.match(svg, /^<svg /)
    assert.match(svg, /<path /)
    assert.doesNotMatch(svg, /<script\b|<animate\b|\bhref=|\bonload=/i)
  }
})
