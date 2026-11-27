// README screenshots from a demo snapshot (see tools/demo-snapshot.py). Headless, no server, no network:
// the built app/dist is served from memory, every other request is aborted.
//
//   cd app && pnpm build
//   node ../tools/readme-shots.cjs demo.json ../docs/screenshots
//
// Needs Playwright (PLAYWRIGHT_MODULE=/path/to/playwright if it is not installed next to the app) and Chrome.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright')
const fs = require('node:fs')
const path = require('node:path')

const DIST = path.resolve(__dirname, '../app/dist')
const ORIGIN = 'http://tc.invalid'
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png' }

;(async () => {
  const [snapPath, outDir] = process.argv.slice(2)
  if (!snapPath || !outDir) { console.error('usage: readme-shots.cjs <demo.json> <out-dir>'); process.exit(2) }
  fs.mkdirSync(outDir, { recursive: true })
  const snap = fs.readFileSync(snapPath, 'utf8')
  const browser = await chromium.launch({ headless: true, channel: 'chrome' })
  const blocked = [], errors = []
  const context = async (scheme, viewport) => {
    const ctx = await browser.newContext({ viewport, deviceScaleFactor: 2, colorScheme: scheme, locale: 'en-US' })
    await ctx.route('**/*', route => {
      const u = new URL(route.request().url())
      if (u.origin !== ORIGIN) { blocked.push(u.href); return route.abort() }
      const f = path.join(DIST, u.pathname === '/' ? 'index.html' : u.pathname)
      if (!f.startsWith(DIST) || !fs.existsSync(f)) return route.fulfill({ status: 404, body: '' })
      route.fulfill({ status: 200, contentType: TYPES[path.extname(f)] || 'application/octet-stream', body: fs.readFileSync(f) })
    })
    await ctx.addInitScript(s => { window.__TC_SNAPSHOT__ = JSON.parse(s) }, snap)
    return ctx
  }

  // Main window: one shot per section, in both themes for the hero.
  const shots = [
    ['overview', 'dark', null], ['overview', 'light', null], ['sessions', 'dark', 'detail'], ['spend', 'dark', null],
    ['optimize', 'dark', 'finding'], ['models', 'dark', null], ['plans', 'dark', null], ['orkestra', 'dark', 'lane'],
  ]
  for (const [section, scheme, action] of shots) {
    const ctx = await context(scheme, { width: 1360, height: 860 })
    const page = await ctx.newPage()
    page.on('pageerror', e => errors.push(e.message))
    await page.goto(ORIGIN + '/')
    await page.evaluate(([sec, sch]) => {
      localStorage.setItem('tc.section', sec); localStorage.setItem('tc.lang', 'en')
      localStorage.setItem('tc.theme', sch); localStorage.setItem('tc.period', '30d')
    }, [section, scheme])
    await page.reload()
    await page.waitForSelector('.body', { timeout: 8000 })
    if (action === 'detail') await page.click('tbody tr.click').catch(() => {})
    if (action === 'finding') await page.click('.finding > button').catch(() => {})
    if (action === 'lane') await page.click('.job .lane').catch(() => {})
    await page.waitForTimeout(400)
    await page.screenshot({ path: path.join(outDir, `${section}-${scheme}.png`) })
    await ctx.close()
  }

  // Menu-bar popover with conversations in every live state and one stopped on the usage limit.
  const now = Date.now()
  const live = [
    { id: 'w', tool: 'claude', title: 'Plan the 2.3 release', project: 'web-store', state: 'waiting', updatedMs: now - 40e3, endedMs: null, waitingFor: 'AskUserQuestion', openable: true, appRead: null },
    { id: 'r', tool: 'codex', title: 'Fix flaky integration tests', project: 'api-gateway', state: 'running', updatedMs: now - 5e3, endedMs: null, waitingFor: null, openable: true, appRead: null },
    { id: 'a', tool: 'claude', title: 'Refactor the auth middleware', project: 'auth-service', state: 'running', updatedMs: now - 8e3, endedMs: now - 60e3, waitingFor: null, openable: true, appRead: null,
      subs: [{ id: 'a1', tool: 'claude', title: 'Security review', state: 'running', updatedMs: now - 8e3, kind: 'agent' },
             { id: 'a2', tool: 'codex', title: 'Write the tests', state: 'running', updatedMs: now - 20e3, kind: 'run' }] },
    { id: 'l', tool: 'codex', title: 'Migrate the database schema', project: 'billing', state: 'idle', updatedMs: now - 50 * 60e3, endedMs: now - 50 * 60e3, waitingFor: null, openable: true, appRead: null,
      limit: { atMs: now - 50 * 60e3, resetsMs: now + 70 * 60e3, text: 'You have hit your usage limit.' },
      resume: { mode: 'always', approved: null, dueMs: now + 72 * 60e3, status: 'waiting', detail: null } },
    { id: 'u', tool: 'claude', title: 'Review the landing page copy', project: 'docs-site', state: 'done', updatedMs: now - 120e3, endedMs: now - 120e3, waitingFor: null, openable: true, appRead: null },
    { id: 'd', tool: 'codex', title: 'Add CSV export to the reports', project: 'analytics', state: 'done', updatedMs: now - 5 * 3600e3, endedMs: now - 5 * 3600e3, waitingFor: null, openable: true, appRead: null },
  ]
  for (const scheme of ['dark', 'light']) {
    const ctx = await context(scheme, { width: 380, height: 720 })
    await ctx.addInitScript(([l, base, sch]) => {
      window.__TC_LIVE__ = l; window.__TC_RESUME__ = { mode: 'always', threshold: 80, approvals: {} }
      localStorage.setItem('tc.readBaseline', String(base)); localStorage.setItem('tc.lang', 'en'); localStorage.setItem('tc.theme', sch)
    }, [live, now - 3600e3, scheme])
    const page = await ctx.newPage()
    page.on('pageerror', e => errors.push(e.message))
    await page.goto(ORIGIN + '/index.html#tray')
    await page.addStyleTag({ content: `html{background:${scheme === 'dark' ? '#1d2230' : '#dfe5ee'}!important}` })
    await page.waitForSelector('.cb-hero', { timeout: 8000 })
    await page.waitForTimeout(500)
    await page.screenshot({ path: path.join(outDir, `tray-${scheme}.png`) })
    await ctx.close()
  }
  await browser.close()
  console.log(JSON.stringify({ blocked: blocked.length, errors }))
  if (errors.length || blocked.length) process.exit(1)
})()
