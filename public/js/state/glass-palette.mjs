// Stable stored IDs; labels are independent of both reader skin and light/dark mode.
export const GLASS_PALETTES = Object.freeze({
  mint: '薄荷青', mist: '海雾蓝', wisteria: '藤花紫',
  mono: '经典黑白', amber: '琥珀金', rose: '烟霞玫瑰', olive: '鼠尾草橄榄'
})
export const isGlassPalette = value => typeof value === 'string' && Object.hasOwn(GLASS_PALETTES, value)
export const glassPalette = value => isGlassPalette(value) ? value : 'mint'
