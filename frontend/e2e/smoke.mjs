/**
 * 端到端验收（真实后端，不打桩）
 *
 * 前置：
 *   1. 后端跑在 127.0.0.1:8010（前端 vite.config.ts 的 proxy 目标）
 *   2. 前端跑在 http://localhost:5173
 *   3. 本机有 Edge（默认自动探测，或用 EDGE_PATH 指定）
 *
 * 运行：npm run test:e2e
 * 截图落在 e2e/shots/（已 gitignore），失败时直接看现场。
 */

import { existsSync, mkdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import puppeteer from 'puppeteer-core'

const HERE = dirname(fileURLToPath(import.meta.url))
const OUT = join(HERE, 'shots')
const BASE = process.env.E2E_BASE ?? 'http://localhost:5173/'

const EDGE_CANDIDATES = [
  process.env.EDGE_PATH,
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
  '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
  '/usr/bin/microsoft-edge',
].filter(Boolean)

const ASK_DEPT = '统计上个月各科室门诊量，按人次降序'
const ASK_CARDIAC = '统计心电图室上个月的门诊量'

const results = []
function check(name, ok, detail = '') {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`)
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function clickByText(page, text) {
  return page.evaluate((label) => {
    const target = [...document.querySelectorAll('button')].find((el) =>
      (el.textContent || '').includes(label),
    )
    if (!target) return false
    target.click()
    return true
  }, text)
}

const bodyText = (page) => page.evaluate(() => document.body.innerText)

async function waitForText(page, text, timeout = 60_000) {
  const started = Date.now()
  while (Date.now() - started < timeout) {
    if ((await bodyText(page)).includes(text)) return true
    await sleep(400)
  }
  return false
}

const executablePath = EDGE_CANDIDATES.find((path) => existsSync(path))
if (!executablePath) {
  console.error('找不到 Edge，请用 EDGE_PATH 指定可执行文件路径')
  process.exit(2)
}
mkdirSync(OUT, { recursive: true })

const browser = await puppeteer.launch({
  executablePath,
  headless: true,
  defaultViewport: { width: 1440, height: 950, deviceScaleFactor: 1 },
  args: ['--disable-gpu', '--hide-scrollbars'],
})

try {
  const page = await browser.newPage()
  page.on('pageerror', (error) => check('无运行时异常', false, String(error)))
  page.on('console', (message) => {
    if (message.type() === 'error') check('无 console.error', false, message.text())
  })

  /* ---------- 用例 1：真实问数（成功态） ---------- */
  await page.goto(`${BASE}?ask=${encodeURIComponent(ASK_DEPT)}`, {
    waitUntil: 'domcontentloaded',
  })
  check('progress 事件驱动加载态', await waitForText(page, '正在', 8000))

  const gotChart = await page
    .waitForSelector('.bar-fill', { timeout: 90_000 })
    .then(() => true)
    .catch(() => false)
  check('result.rows 渲染出条形图', gotChart)

  const text = await bodyText(page)
  check('回答正文出现业务化结论', /按「科室」汇总|共查询到/.test(text))
  check('页面不含 SQL 代码', !/SELECT\s|FROM\s+dwd_|GROUP BY/i.test(text))
  check('页面不含字段名/事件名', !/result\.rows|row_count|request_id|warnings/.test(text))

  const kpiCount = await page.$$eval('dl > div', (nodes) => nodes.length)
  check('KPI 区块渲染', kpiCount >= 2, `kpi=${kpiCount}`)

  await sleep(1200)
  await page.screenshot({ path: join(OUT, '1-real.png') })

  /* ---------- 用例 2：折叠交互 ---------- */
  check('点击「查看明细数据」', await clickByText(page, '查看明细数据'))
  await page.waitForSelector('tbody tr', { timeout: 3000 }).catch(() => {})
  const tableRows = await page.$$eval('tbody tr', (rows) => rows.length)
  check('明细表展开后有数据行', tableRows > 0, `rows=${tableRows}`)
  check('按钮文案变为「收起明细」', (await bodyText(page)).includes('收起明细'))

  check('点击「查看数据口径」', await clickByText(page, '查看数据口径'))
  const caliberText = await bodyText(page)
  check('口径面板出现数据来源', caliberText.includes('数据来源'))
  check('口径面板出现统计口径', caliberText.includes('门诊量 = 按就诊人次统计'))
  check('口径面板出现更新时间', /查询于\s*\d{4}-\d{2}-\d{2}/.test(caliberText))
  check('口径面板不含 SQL 代码', !/SELECT\s|GROUP BY/i.test(caliberText))

  await sleep(800)
  await page.screenshot({ path: join(OUT, '2-panels.png') })

  /* ---------- 用例 3：会话历史（localStorage） ---------- */
  const stored = await page.evaluate(() => {
    const raw = window.localStorage.getItem('medq.history.v1')
    return raw ? JSON.parse(raw) : null
  })
  check('成功提问后写入 localStorage', Array.isArray(stored) && stored.length > 0)
  check(
    '历史条目字段为 id/question/timestamp',
    Boolean(stored?.every((item) => item.id && item.question && typeof item.timestamp === 'number')),
  )
  check(
    '历史里是刚问的那句',
    Boolean(stored?.some((item) => item.question === ASK_DEPT)),
    stored?.[0]?.question ?? '空',
  )

  await page.click('header button[aria-haspopup="dialog"]')
  await page.waitForSelector('[role="dialog"][aria-label="历史记录"]', { timeout: 3000 })
  check('历史记录下拉可打开', true)

  // 点条目 → 填回输入框（不清空当前会话）。
  // 注意：click() 之后 React 还没重渲染，同一帧里读 value 必然是空串。
  // 必须等值真正落到 textarea 上再断言，否则测的是 React 的调度时机而不是功能。
  await page.evaluate(() => {
    const dialog = document.querySelector('[role="dialog"][aria-label="历史记录"]')
    dialog?.querySelector('li button')?.click()
  })
  const picked = await page
    .waitForFunction(
      () => (document.getElementById('ask')?.value ?? '').length > 0,
      { timeout: 3000 },
    )
    .then(() => page.$eval('#ask', (element) => element.value))
    .catch(() => '')
  check('点历史条目填回输入框', picked === ASK_DEPT, picked || '未填入')

  const focused = await page.evaluate(() => document.activeElement?.id === 'ask')
  check('填回后光标落在输入框', focused)

  // 重开下拉，点右侧「重新提问」按钮
  await page.click('header button[aria-haspopup="dialog"]')
  await page.waitForSelector('[role="dialog"][aria-label="历史记录"]', { timeout: 3000 })
  const reasked = await page.evaluate(() => {
    const dialog = document.querySelector('[role="dialog"][aria-label="历史记录"]')
    const button = dialog?.querySelector('button[aria-label^="重新提问"]')
    if (!button) return false
    button.click()
    return true
  })
  check('历史条目支持一键重问', reasked)
  check('重问后重新进入加载态', await waitForText(page, '正在', 15_000))
  await page.waitForSelector('.bar-fill', { timeout: 90_000 }).catch(() => {})
  await sleep(800)

  const afterReask = await page.evaluate(() => {
    const raw = window.localStorage.getItem('medq.history.v1')
    const list = raw ? JSON.parse(raw) : []
    // 同问题去重：重问不该让列表里出现两条一模一样的
    return list.filter((item) => item.question === list[0]?.question).length
  })
  check('同问题重问不产生重复记录', afterReask === 1, `duplicated=${afterReask}`)

  /* ---------- 用例 4：主题 ---------- */
  const themeBefore = await page.evaluate(() => document.documentElement.dataset.theme)
  await page.click('header button[aria-label*="切换"]')
  const themeAfter = await page.evaluate(() => document.documentElement.dataset.theme)
  check('深浅色切换生效', themeBefore !== themeAfter, `${themeBefore} → ${themeAfter}`)
  await page.screenshot({ path: join(OUT, '3-dark.png') })

  /* ---------- 用例 5：告警 + 空结果 ---------- */
  await page.goto(`${BASE}?ask=${encodeURIComponent(ASK_CARDIAC)}`, {
    waitUntil: 'domcontentloaded',
  })
  check('warnings 映射为业务化黄条', await waitForText(page, '知识库中未找到', 90_000))

  // 告警与空状态虽然同属一帧，但结论段是随结果卡一起挂载的，比黄条晚一次 commit。
  // 同帧读 innerText 会拿到「只有黄条、还没有空状态」的中间态，必须等。
  const emptyOk = await waitForText(page, '没有查询到相关数据，请尝试放宽查询条件', 20_000)
  const cardiacText = await bodyText(page)
  check('空结果使用大白话', emptyOk, emptyOk ? '' : cardiacText.replace(/\s+/g, ' ').slice(0, 240))
  check('告警里保留原始取值名', cardiacText.includes('心电图室'))
  check('空结果页不含 row_count', !cardiacText.includes('row_count'))
  await page.screenshot({ path: join(OUT, '4-warning.png') })

  /* ---------- 用例 6：中途停止 ---------- */
  await page.goto(`${BASE}?ask=${encodeURIComponent(ASK_DEPT)}`, {
    waitUntil: 'domcontentloaded',
  })
  await page.waitForSelector('button[aria-label="停止生成"]', { timeout: 20_000 })
  check('流式进行中出现「停止」按钮', true)
  await page.click('button[aria-label="停止生成"]')
  await sleep(600)
  check(
    '停止后半截加载态被撤掉',
    !(await bodyText(page)).includes('正在理解你的问题'),
  )
} finally {
  await browser.close()
}

const failed = results.filter((item) => !item.ok)
console.log(`\n合计 ${results.length} 项，失败 ${failed.length} 项`)
process.exit(failed.length === 0 ? 0 : 1)
