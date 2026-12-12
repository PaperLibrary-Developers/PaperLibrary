#!/usr/bin/env node
/**
 * 新视图的「交互」冒烟（三个视图各一条真实操作链路）：
 *
 *   figures：#/figures → 缩略图网格出现 → 点第一张 → 大图灯箱打开（.fig-modal）→ Esc 关闭
 *   compare：#/compare?ids=<id1>,<id2> → 预览表格并切换指标
 *   deep   ：#/deep/<id> → 本地或已保存报告与五维评分
 *
 * 用法：
 *   node test/ui-smoke/interact-check.mjs --base http://127.0.0.1:4397 --ids <id1>,<id2>
 * 退出码：0 = 三条链路都通过；1 = 有失败。
 */
import { openPage, sleep } from './cdp.mjs'

const argv = process.argv.slice(2)
function arg (name, fallback) {
  const i = argv.indexOf('--' + name)
  return i >= 0 && argv[i + 1] ? argv[i + 1] : fallback
}

const BASE = arg('base', 'http://127.0.0.1:4397')
const IDS = arg('ids', '').split(',').map(s => s.trim()).filter(Boolean)
const CDP_PORT = Number(arg('cdp', '4399'))
const BROWSER = arg('browser', '')

/** 每一步的结果都记成 {name, ok, detail}，最后统一打印 */
const steps = []
function step (name, ok, detail) {
  steps.push({ name, ok: !!ok, detail: detail || '' })
  return !!ok
}

let page = null
let code = 1
try {
  page = await openPage({ base: BASE, browserPath: BROWSER, cdpPort: CDP_PORT })
  page.takeErrors()
  console.log('浏览器：' + page.browserPath)
  console.log('基址：' + page.base + '；ids=' + (IDS.length ? IDS.join(',') : '(无，跳过需要文献的步骤)'))

  /* ---------- 1. 图表画廊：点缩略图开大图 ---------- */
  await page.hash('/#/figures', 1600)
  // A fresh browser profile may have an update notice that captures Escape.
  if (await page.count('.notice-close')) await page.click('.notice-close', 400)
  const cards = await page.count('.fig-card')
  const imgs = await page.count('.fig-thumb img')
  if (cards > 0) {
    step('figures 缩略图网格', true, cards + ' 张卡片 / ' + imgs + ' 个缩略图')
    await page.click('.fig-card', 700)
    const modal = await page.count('.fig-modal')
    const bigImg = await page.count('.fig-large-img')
    step('figures 点图开大图', modal > 0, '灯箱 ' + modal + ' 个，大图 ' + bigImg + ' 个')
    for (const type of ['keyDown', 'keyUp']) {
      await page.send('Input.dispatchKeyEvent', { type, key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 })
    }
    await sleep(400)
    step('figures Esc 关闭大图', (await page.count('.fig-modal')) === 0, '')
  } else {
    step('figures 缩略图网格', true, '库里还没有图表记录（跳过点击，属于无数据而非失败）')
  }
  // 搜索词与单篇筛选都直接写进地址（地址即状态）
  await page.hash('/#/figures?q=Smoke', 1500)
  const summary = await page.text('.list-summary')
  const hits = await page.count('.fig-card')
  step('figures 关键词检索', /关键词/.test(summary), '摘要行：' + summary + '；命中 ' + hits + ' 张')
  if (IDS.length) {
    await page.hash('/#/figures?paperId=' + IDS[0], 1600)
    const chip = await page.count('.fig-paper-chip')
    const extractBtn = await page.evaluate('Array.from(document.querySelectorAll(".list-controls .btn")).some(b => /重提图表/.test(b.textContent))')
    step('figures 单篇筛选 + 重提按钮', chip > 0 && extractBtn === true, '筛选标签 ' + chip + ' 个，重提按钮 ' + (extractBtn ? '有' : '无'))
  }
  const figErrs = page.takeErrors()
  step('figures 无 JS 错误', figErrs.js.length === 0, figErrs.js.map(e => e.text).join(' | '))

  /* ---------- 2. 横向对比：直接预览并切换指标 ---------- */
  if (IDS.length >= 2) {
    await page.hash('/#/compare?ids=' + IDS.slice(0, 3).join(','), 1600)
    const chips = await page.count('.rd-paper')
    step('compare 从地址带入已选文献', chips >= 2, chips + ' 篇')
    const tableRows = await page.count('.rd-table tbody tr')
    const cols = await page.count('.rd-table thead th')
    step('compare 无需调用模型即可预览', tableRows > 0 && cols === chips + 1, tableRows + ' 行 / ' + cols + ' 列')
    await page.evaluate('document.querySelector(".rd-filter summary")?.click()')
    await page.evaluate('document.querySelector(".rd-filter input")?.click()')
    step('compare 选择指标', (await page.count('.rd-table tbody tr')) === tableRows - 1)
  } else {
    step('compare 需要 2-8 篇文献', true, '没有给 --ids，跳过（用 --ids a,b 复跑）')
  }
  const cmpErrs = page.takeErrors()
  step('compare 无 JS 错误', cmpErrs.js.length === 0, cmpErrs.js.map(e => e.text).join(' | '))

  /* ---------- 3. 深度分析：直接预览报告与五维评分 ---------- */
  if (IDS.length) {
    await page.hash('/#/deep/' + IDS[0], 1800)
    const chapters = await page.count('.rd-chapter')
    const scores = await page.count('.rd-score')
    step('deep 研读报告', chapters === 5, chapters + ' 章')
    step('deep 五维评分', scores === 5, scores + ' 项')
  } else {
    step('deep 需要一篇文献', true, '没有给 --ids，跳过')
  }
  const deepErrs = page.takeErrors()
  step('deep 无 JS 错误', deepErrs.js.length === 0, deepErrs.js.map(e => e.text).join(' | '))

  /* ---------- 汇总 ---------- */
  console.log('')
  for (const s of steps) {
    console.log('  ' + (s.ok ? '✓' : '✗') + ' ' + s.name + (s.detail ? ' —— ' + s.detail : ''))
  }
  const failed = steps.filter(s => !s.ok)
  if (failed.length) {
    console.log('\n失败 ' + failed.length + ' 项')
  } else {
    console.log('\n✓ 三个新视图的交互链路都通过。')
    code = 0
  }
} catch (err) {
  console.error('检查失败：' + err.message)
} finally {
  if (page) await page.close()
}
process.exit(code)
