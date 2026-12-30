// Headless UI check: serves the built dist/ from memory (no HTTP server, no port) and injects a snapshot.
// Usage: node tests/ui-shots.cjs <snapshot.json> <out-prefix> [light|dark]
// All non-app requests are aborted and counted: the UI must not reach the network.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright')
const fs = require('node:fs')
const path = require('node:path')

const DIST = path.resolve(__dirname, '../dist')
const ORIGIN = 'http://tc.invalid'
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png' }
const SECTIONS = ['overview', 'sessions', 'spend', 'optimize', 'models', 'compare', 'plans', 'orkestra', 'subagents', 'settings']

;(async () => {
  const [snapPath, out, scheme = 'dark'] = process.argv.slice(2)
  const snap = fs.readFileSync(snapPath, 'utf8')
  const browser = await chromium.launch({ headless: true, channel: 'chrome' })
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 860 }, colorScheme: scheme, locale: 'tr-TR' })
  const blocked = [], errors = []
  await ctx.route('**/*', route => {
    const u = new URL(route.request().url())
    if (u.origin !== ORIGIN) { blocked.push(u.href); return route.abort() }
    const f = path.join(DIST, u.pathname === '/' ? 'index.html' : u.pathname)
    if (!f.startsWith(DIST) || !fs.existsSync(f)) return route.fulfill({ status: 404, body: '' })
    route.fulfill({ status: 200, contentType: TYPES[path.extname(f)] || 'application/octet-stream', body: fs.readFileSync(f) })
  })
  await ctx.addInitScript(s => {
    window.__TC_SNAPSHOT__ = JSON.parse(s)
    // the newest conversation has a lasting approval (badge on the Sessions page)
    const last = window.__TC_SNAPSHOT__.sessions.reduce((a, b) => (Date.parse(b.end) > Date.parse(a.end) ? b : a))
    window.__TC_RESUME__ = { mode: 'ask', threshold: 80, approvals: { [`${last.tool}:${last.id}`]: true }, notifyWaiting: true, notifyDone: false, reopenClaude: true }
  }, snap)
  const page = await ctx.newPage()
  page.on('pageerror', e => errors.push(e.message))
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
  for (const s of SECTIONS) {
    await page.goto(ORIGIN + '/')
    await page.evaluate(([sec, per]) => { localStorage.setItem('tc.section', sec); localStorage.setItem('tc.filters', 'on'); if (per) localStorage.setItem('tc.period', per) }, [s, process.env.TC_PERIOD || ''])
    await page.reload()
    await page.waitForSelector('.body', { timeout: 8000 })
    if (s === 'sessions') await page.click('tbody tr.click').catch(() => {})
    if (s === 'optimize') await page.click('.finding > button').catch(() => {})
    if (s === 'orkestra') { await page.click('.job .lane').catch(() => {}) }
    await page.waitForTimeout(250)
    await page.screenshot({ path: `${out}-${s}.png` })
    if (s === 'sessions') {       // column filter: project checklist, then a numeric range
      await page.click('tbody tr.click').catch(() => {})
      await page.locator('th .fbtn').first().click()
      await page.waitForTimeout(150)
      await page.screenshot({ path: `${out}-sessions-filter.png` })
      await page.locator('.fopt input').nth(1).click()
      await page.keyboard.press('Escape')
      await page.locator('th .fbtn').nth(5).click()
      await page.waitForTimeout(150)
      await page.screenshot({ path: `${out}-sessions-range.png` })
      await page.keyboard.press('Escape')
      await page.locator('th .thl').nth(6).click()
      await page.waitForTimeout(150)
      await page.screenshot({ path: `${out}-sessions-sorted.png` })
    }
  }
  // Menu-bar popover (#tray) with one session in every live state.
  const now = Date.now()
  const live = [
    { id: 'w', tool: 'claude', title: 'Plan the release', project: 'token-counter', state: 'waiting', updatedMs: now - 40e3, endedMs: null, waitingFor: 'AskUserQuestion', openable: true, appRead: null },
    { id: 'r', tool: 'codex', title: 'Fix flaky tests', project: 'api', state: 'running', autoResume: true, updatedMs: now - 5e3, endedMs: null, turnMs: now - 313e3, waitingFor: null, openable: true, appRead: null },
    // turn ended, but a background subagent and a lane still work: the conversation shows running, the busy ones stay open
    { id: 'a', tool: 'claude', title: 'PCB design (fork)', project: 'hardware', state: 'running', updatedMs: now - 8e3, endedMs: now - 60e3, waitingFor: null, openable: true, appRead: null,
      subs: [{ id: 'a1', tool: 'claude', title: 'Critical review of the divider', state: 'running', updatedMs: now - 8e3, kind: 'agent' },
             { id: 'a2', tool: 'codex', title: 'LTspice charge simulation', state: 'running', updatedMs: now - 20e3, kind: 'run' },
             { id: 'a3', tool: 'codex', title: 'BOM update', state: 'done', updatedMs: now - 600e3, kind: 'run' }] },
    { id: 'u', tool: 'claude', title: 'Review the landing page', project: 'site', state: 'done', updatedMs: now - 120e3, endedMs: now - 120e3, turnMs: now - 120e3 - 3900e3, waitingFor: null, openable: true, appRead: null,
      subs: [{ id: 'u1', tool: 'codex', title: '', state: 'done', updatedMs: now - 130e3, kind: 'run' },
             { id: 'u2', tool: 'claude', title: 'Review the landing page', state: 'idle', updatedMs: now - 86400e3, kind: 'copy' }] },
    { id: 'd', tool: 'codex', title: 'Old finished task', project: 'site', state: 'done', updatedMs: now - 5 * 86400e3, endedMs: now - 5 * 86400e3, waitingFor: null, openable: true, appRead: null },
    { id: 'i', tool: 'claude', title: 'Interrupted exploration', project: '~', state: 'idle', updatedMs: now - 3 * 3600e3, endedMs: null, waitingFor: null, openable: true, appRead: null },
    { id: 'n', tool: 'claude', title: 'A task with a rather long name that the connection cut off', project: 'site', state: 'done', updatedMs: now - 600e3, endedMs: now - 600e3, waitingFor: null, openable: true, appRead: null, autoResume: true,
      limit: { kind: 'net', atMs: now - 600e3, resetsMs: null, text: '' }, resume: { mode: 'ask', approved: true, dueMs: now - 540e3, status: 'waiting', detail: null, net: true } },
  ]
  await ctx.addInitScript(([l, base]) => { window.__TC_LIVE__ = l; window.__TC_ARROW__ = 210; localStorage.setItem('tc.readBaseline', String(base)) }, [live, now - 3600e3])
  await page.setViewportSize({ width: 380, height: 680 })
  await page.goto(ORIGIN + '/index.html#tray')
  // tray-on-desktop: a patterned page background shows that the window around the rounded panel is transparent
  await page.addStyleTag({ content: 'html{background:repeating-linear-gradient(45deg,#6a8 0 12px,#486 12px 24px)!important}' })
  await page.waitForSelector('.cb-hero', { timeout: 8000 })
  await page.waitForTimeout(400)
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${out}-tray.png` })          // Sessions chip (default)
  await page.click('.tray-subs-h').catch(() => {})   // a conversation's finished runs and copies
  await page.waitForTimeout(150)
  await page.screenshot({ path: `${out}-tray-subs.png`, clip: { x: 0, y: 200, width: 380, height: 420 } })
  await page.click('.tray-subs-h').catch(() => {})
  await page.mouse.wheel(0, 900)
  await page.waitForTimeout(200)
  await page.screenshot({ path: `${out}-tray-bottom.png` })
  for (const [i, name] of [[2, 'trend'], [3, 'calendar'], [4, 'forecast']]) {
    await page.mouse.wheel(0, -2000)
    await page.click(`.cb-chips button:nth-child(${i})`)
    await page.waitForTimeout(200)
    await page.screenshot({ path: `${out}-tray-${name}.png` })
  }
  const check = await page.evaluate(() => document.querySelectorAll('.panel').length)
  console.log(JSON.stringify({ panels: check, blocked, errors }))
  await browser.close()
  if (errors.length || blocked.length) process.exit(1)
})()
