/* 统一单色线性 SVG 图标（仿 Apple SF Symbols 光学字重与圆角端帽）。
   使用 currentColor，深浅模式与 7 套液态玻璃色系自动协同，消除各系统 Emoji / Unicode 符号混杂的割裂感。 */

const PATHS = Object.freeze({
  home:
    '<path d="M3.6 10.6 12 3.8l8.4 6.8"/>' +
    '<path d="M5.8 9.2v9.1A1.7 1.7 0 0 0 7.5 20h9a1.7 1.7 0 0 0 1.7-1.7V9.2"/>' +
    '<path d="M10 20v-5.2a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1V20"/>',
  library:
    '<rect x="4.2" y="3.8" width="15.6" height="16.4" rx="2.6"/>' +
    '<path d="M8.2 8.6h7.6M8.2 12.2h7.6M8.2 15.8h4.8"/>',
  star:
    '<path d="M12 3.6l2.45 5.02 5.55.8-4.02 3.92.95 5.52L12 16.25l-4.93 2.61.95-5.52-4.02-3.92 5.55-.8z"/>',
  search:
    '<circle cx="10.8" cy="10.8" r="6.3"/>' +
    '<path d="m15.6 15.6 4.4 4.4"/>',
  timeline:
    '<circle cx="12" cy="12" r="8.2"/>' +
    '<path d="M12 7.4V12l3.1 2"/>',
  figures:
    '<rect x="3.6" y="4.8" width="16.8" height="14.4" rx="2.6"/>' +
    '<circle cx="8.8" cy="9.6" r="1.4"/>' +
    '<path d="m4.5 16.5 4.2-4.1a1.4 1.4 0 0 1 2 0l2.2 2.2 2-1.9a1.4 1.4 0 0 1 2 0l2.7 2.8"/>',
  compare:
    '<path d="M4.5 8.5h14.8M15.4 4.8l3.9 3.7-3.9 3.7M19.5 15.5H4.7M8.6 11.8l-3.9 3.7 3.9 3.7"/>',
  deep:
    '<path d="M11.6 3.5c.6 3.7 2.4 5.5 6.1 6.1-3.7.6-5.5 2.4-6.1 6.1-.6-3.7-2.4-5.5-6.1-6.1 3.7-.6 5.5-2.4 6.1-6.1z"/>' +
    '<path d="M18 15.2c.3 1.5 1 2.3 2.5 2.5-1.5.2-2.2 1-2.5 2.5-.3-1.5-1-2.3-2.5-2.5 1.5-.2 2.2-1 2.5-2.5z"/>',
  settings:
    '<circle cx="12" cy="12" r="3"/>' +
    '<path d="M19.2 12a7.2 7.2 0 0 0-.1-1.1l1.9-1.4-1.8-3.1-2.2.8a7.4 7.4 0 0 0-1.9-1.1l-.4-2.3h-3.4l-.4 2.3a7.4 7.4 0 0 0-1.9 1.1l-2.2-.8L3 9.5l1.9 1.4a7.2 7.2 0 0 0 0 2.2L3 14.5l1.8 3.1 2.2-.8a7.4 7.4 0 0 0 1.9 1.1l.4 2.3h3.4l.4-2.3a7.4 7.4 0 0 0 1.9-1.1l2.2.8 1.8-3.1-1.9-1.4c.1-.4.1-.7.1-1.1z"/>',
  copilot:
    '<path d="M5.6 18.8 4 20.2V7a2.8 2.8 0 0 1 2.8-2.8h10.4A2.8 2.8 0 0 1 20 7v7.6a2.8 2.8 0 0 1-2.8 2.8H7.8z"/>' +
    '<path d="M9 10.2h6M9 13.6h4"/>',
  guide:
    '<path d="M12 6.3c-1.8-1.3-4.6-1.6-7.6-1v12.5c3-.6 5.8-.3 7.6 1m0-12.5c1.8-1.3 4.6-1.6 7.6-1v12.5c-3-.6-5.8-.3-7.6 1m0-12.5v12.5"/>',
  feedback:
    '<path d="M12.2 5H6.6A2.6 2.6 0 0 0 4 7.6v9.8A2.6 2.6 0 0 0 6.6 20h9.8a2.6 2.6 0 0 0 2.6-2.6v-5.6"/>' +
    '<path d="M18.4 4.3a1.9 1.9 0 0 1 2.7 2.7l-7.9 7.9-3.4.8.8-3.4z"/>',
  sidebar:
    '<rect x="3.5" y="4.6" width="17" height="14.8" rx="2.8"/>' +
    '<path d="M9.3 4.6v14.8M6.2 8.6h.8M6.2 11.5h.8"/>',
  grid:
    '<rect x="4" y="4" width="6.5" height="6.5" rx="1.6"/>' +
    '<rect x="13.5" y="4" width="6.5" height="6.5" rx="1.6"/>' +
    '<rect x="4" y="13.5" width="6.5" height="6.5" rx="1.6"/>' +
    '<rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.6"/>',
  rows:
    '<path d="M8.8 6.8h10.7M8.8 12h10.7M8.8 17.2h10.7"/>' +
    '<circle cx="5.2" cy="6.8" r="1.1" fill="currentColor" stroke="none"/>' +
    '<circle cx="5.2" cy="12" r="1.1" fill="currentColor" stroke="none"/>' +
    '<circle cx="5.2" cy="17.2" r="1.1" fill="currentColor" stroke="none"/>',
  sun:
    '<circle cx="12" cy="12" r="4"/>' +
    '<path d="M12 3.4v2M12 18.6v2M5.9 5.9l1.4 1.4M16.7 16.7l1.4 1.4M3.4 12h2M18.6 12h2M5.9 18.1l1.4-1.4M16.7 7.3l1.4-1.4"/>',
  moon:
    '<path d="M19.4 14.8A7.6 7.6 0 0 1 9.2 4.6a7.6 7.6 0 1 0 10.2 10.2z"/>',
  plus:
    '<path d="M12 5v14M5 12h14"/>',
  local:
    '<path d="M3.6 7.2A2.2 2.2 0 0 1 5.8 5h4.1l1.9 2.2h6.4A2.2 2.2 0 0 1 20.4 9.4v7.4A2.2 2.2 0 0 1 18.2 19H5.8a2.2 2.2 0 0 1-2.2-2.2z"/>',
  web:
    '<circle cx="12" cy="12" r="8.2"/>' +
    '<path d="M3.9 12h16.2M12 3.8c2.4 2.2 3.7 5.1 3.7 8.2s-1.3 6-3.7 8.2c-2.4-2.2-3.7-5.1-3.7-8.2s1.3-6 3.7-8.2z"/>',
  quote:
    '<path d="M10.2 7.6H6.4a2 2 0 0 0-2 2v3a2 2 0 0 0 2 2h2.2v1.3a2.6 2.6 0 0 1-2.6 2.6M19.6 7.6h-3.8a2 2 0 0 0-2 2v3a2 2 0 0 0 2 2H18v1.3a2.6 2.6 0 0 1-2.6 2.6"/>',
  pdf:
    '<path d="M6.2 3.8h7.4l4.2 4.2v12.2a1.8 1.8 0 0 1-1.8 1.8H6.2a1.8 1.8 0 0 1-1.8-1.8V5.6a1.8 1.8 0 0 1 1.8-1.8z"/>' +
    '<path d="M13.4 3.8v4.4h4.4M8.4 13h7.2M8.4 16.4h4.8"/>'
})

export function svgIcon (name, size = 17, strokeWidth = 1.72) {
  const body = PATHS[name]
  if (!body) return ''
  return (
    `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" ` +
    `stroke-width="${strokeWidth}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${body}</svg>`
  )
}

/* macOS 26 Tahoe Finder 风格多层柔和液态玻璃文件夹图标（纯矢量、无重复 gradient ID、随色系自动换色） */
export function tahoeFolderSvg () {
  return (
    '<svg class="fld-svg-tahoe" viewBox="0 0 48 40" width="46" height="38" fill="none" aria-hidden="true" focusable="false">' +
    // Back tab plate
    '<path d="M4 9.5C4 6.5 6.4 4 9.4 4h9.2c1.6 0 3.1.7 4.1 1.9l1.8 2.1H38.6C41.6 8 44 10.4 44 13.4V31c0 3-2.4 5.4-5.4 5.4H9.4C6.4 36.4 4 34 4 31V9.5z" fill="var(--fld-tint-bot)" opacity="0.82"/>' +
    // Crisp white paper sheet peeking from inside
    '<rect x="7.5" y="10.2" width="33" height="10" rx="2.8" fill="rgba(255,255,255,0.88)"/>' +
    // Front translucent Tahoe glass body
    '<rect x="3.5" y="13.2" width="41" height="23.3" rx="6.2" fill="var(--fld-tint-top)" opacity="0.92"/>' +
    '<rect x="3.5" y="13.2" width="41" height="23.3" rx="6.2" fill="var(--fld-tint-bot)" opacity="0.34"/>' +
    // Top specular glass highlight arc
    '<path d="M9.6 14.3h28.8c2.7 0 4.8 2 5 4.6-.4-1.8-2.2-3.2-4.6-3.2H9.2c-2.4 0-4.2 1.4-4.6 3.2.2-2.6 2.3-4.6 5-4.6z" fill="rgba(255,255,255,0.62)"/>' +
    // Subtle inner rim
    '<rect x="4" y="13.7" width="40" height="22.3" rx="5.7" stroke="rgba(255,255,255,0.48)" stroke-width="1"/>' +
    '</svg>'
  )
}
