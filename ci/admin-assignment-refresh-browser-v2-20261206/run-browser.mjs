import { lstat, readFile } from 'node:fs/promises'
import { writeSync } from 'node:fs'
import { chromium } from 'playwright-core'
const API = 'http://127.0.0.1:8918', DASH = 'http://127.0.0.1:4175', AGENT = '40000000-0000-4000-8000-000000000004'
const FONT_URL = 'https://fonts.googleapis.com/css2?family=Fraunces:ital,opsz,wght@0,9..144,400;0,9..144,700;0,9..144,800;1,9..144,400&family=Inter:wght@400;500;600;700&display=swap'
const blockedKinds = { gsi: 0, google_fonts_stylesheet: 0, unknown: 0 }
const contexts = [], closed = new Set(), journeys = [], geometries = []
let browser, facts, stage = 'fixture', watchdog, failed = false, unexpected = 0, blocked = 0, pageErrors = 0
class Failure extends Error {}
const check = (value, reason) => { if (!value) throw new Failure(reason) }
function fail(error) {
  if (failed) return; failed = true
  const reason = error instanceof Failure && /^[A-Z][A-Z0-9_]{0,70}$/.test(error.message) ? error.message : error?.name === 'TimeoutError' ? 'TIMEOUT' : 'PROCESS_ERROR'
  writeSync(1, 'ACCOUNT_ASSIGNMENT_BROWSER_FAILURE ' + JSON.stringify({ stage, reason }) + '\n'); process.exit(1)
}
function advance(value) { check(value === 'fixture' || value === 'final' || /^(en|es)_(readback|read_failure|late_target)$/.test(value), 'FINITE_STAGE_REQUIRED'); stage = value; clearTimeout(watchdog); watchdog = setTimeout(() => fail(new Failure('STAGE_TIMEOUT')), 60000) }
process.on('uncaughtException', fail); process.on('unhandledRejection', fail)
const button = (scope, name) => scope.getByRole('button', { name, exact: true })
async function control(action) {
  const response = await fetch(API + '/__ci/control', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Owned-Fixture': facts.nonce }, body: JSON.stringify({ action }) })
  check(response.status === 200, 'OWNED_CONTROL_REQUIRED'); return response.json()
}
async function ledger() { const response = await fetch(API + '/__ci/ledger', { headers: { 'X-Owned-Fixture': facts.nonce } }); check(response.status === 200, 'OWNED_LEDGER_REQUIRED'); return response.json() }
async function pageFor(locale) {
  const owner = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, serviceWorkers: 'block', timezoneId: 'UTC' })
  contexts.push(owner); owner.setDefaultTimeout(15000); owner.setDefaultNavigationTimeout(20000)
  owner.on('page', page => page.on('pageerror', () => pageErrors++))
  owner.on('request', request => {
    const url = new URL(request.url())
    if (url.origin === API && !['GET', 'OPTIONS'].includes(request.method())
      && !(request.method() === 'PUT' && /^\/admin\/users\/[a-f0-9-]{36}\/assign-realtor$/.test(url.pathname))) unexpected++
  })
  await owner.route('**/*', route => {
    const request = route.request(), url = new URL(request.url())
    if (![API, DASH].includes(url.origin)) {
      if (request.method() === 'GET' && url.origin === 'https://accounts.google.com' && url.pathname === '/gsi/client' && !url.search && !url.hash) blockedKinds.gsi++
      else if (request.method() === 'GET' && request.url() === FONT_URL) blockedKinds.google_fonts_stylesheet++
      else { blockedKinds.unknown++; unexpected++ }
      blocked++; return route.abort('blockedbyclient')
    }
    return route.continue()
  })
  await owner.addInitScript(({ locale, api, dash }) => {
    if (location.origin !== dash) return
    localStorage.setItem('ildr_lang', locale)
    const state = { ignoreAbort: false, reads: 0, completedLate: 0 }
    Object.defineProperty(window, '__ownedAssignment', { value: state })
    const original = window.fetch.bind(window)
    window.fetch = (input, init) => {
      if (state.ignoreAbort && String(input) === api + '/admin/users') {
        const first = ++state.reads === 1
        return original(input, { ...init, signal: undefined }).then(response => { if (first) state.completedLate++; return response })
      }
      return original(input, init)
    }
  }, { locale, api: API, dash: DASH })
  const page = await owner.newPage(); await page.goto(DASH + '/users?workspace=admin', { waitUntil: 'domcontentloaded' }); await page.bringToFront()
  await page.getByText('Owned Buyer A', { exact: true }).last().waitFor({ state: 'visible' }); await page.waitForLoadState('networkidle')
  return { owner, page }
}
const panel = page => page.locator('div.fixed.inset-y-0.right-0')
async function open(page, copy, name = 'Owned Buyer A') {
  await page.getByText(name, { exact: true }).last().click()
  const region = page.getByRole('region', { name: copy.agent_choices.assigned_agent, exact: true })
  await region.getByText(copy.assignment_refresh.ready, { exact: true }).waitFor({ state: 'visible' })
  return region
}
async function close(page) { await panel(page).locator('button.absolute').first().click(); await panel(page).waitFor({ state: 'detached' }) }
async function choose(region, copy) { await region.getByLabel(copy.agent_choices.assigned_agent, { exact: true }).selectOption(AGENT); await button(region, copy.agent_choices.assign).click() }
async function geometry(page, region, locale) {
  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 844 }); await region.scrollIntoViewIfNeeded()
    const value = await region.evaluate(node => {
      const r = node.getBoundingClientRect(), controls = Array.from(node.querySelectorAll('button,select')).filter(item => item.getClientRects().length)
      return { width: innerWidth, inside: r.left >= -1 && r.right <= innerWidth + 1,
        controls: controls.length, controls_inside: controls.every(item => { const a = item.getBoundingClientRect(); return a.width > 0 && a.left >= r.left - 1 && a.right <= r.right + 1 }) }
    })
    check(value.width === width && value.inside && value.controls > 0 && value.controls_inside, 'ASSIGNMENT_GEOMETRY_REQUIRED')
    geometries.push(locale + '_' + width)
  }
}
async function done(e, locale, name) { await e.owner.close(); closed.add(e.owner); journeys.push(locale + '_' + name) }
async function localeRun(locale) {
  const copy = JSON.parse(await readFile(new URL('./' + locale + '.json', import.meta.url), 'utf8')).admin
  advance(locale + '_readback'); await control('reset'); let e = await pageFor(locale), region = await open(e.page, copy)
  let before = await ledger(); await choose(region, copy)
  await region.getByText(copy.assignment_refresh.saved, { exact: true }).waitFor({ state: 'visible' })
  check(await region.locator('p.font-semibold').textContent() === 'Owned Realtor', 'AUTHORITATIVE_CURRENT_AGENT_REQUIRED')
  check(await button(region, copy.agent_choices.assign).isDisabled(), 'SAME_CURRENT_CHOICE_DISABLED_REQUIRED')
  let after = await ledger(); check(after.writes === before.writes + 1 && after.reads === before.reads + 1, 'ONE_PUT_THEN_FRESH_READ_REQUIRED')
  await close(e.page); region = await open(e.page, copy)
  check(await region.locator('p.font-semibold').textContent() === 'Owned Realtor', 'REOPEN_CURRENT_DETAILS_REQUIRED')
  await geometry(e.page, region, locale); await done(e, locale, 'readback')

  advance(locale + '_read_failure'); await control('reset'); e = await pageFor(locale); region = await open(e.page, copy)
  before = await ledger(); await control('fail_after_write'); await choose(region, copy)
  await region.getByText(copy.assignment_refresh.saved_unverified, { exact: true }).waitFor({ state: 'visible' })
  check(await region.locator('p.font-semibold').count() === 0 && await region.locator('select').isDisabled()
    && await button(region, copy.agent_choices.assign).isDisabled(), 'UNVERIFIED_CURRENT_HIDDEN_AND_LOCKED_REQUIRED')
  await button(region, copy.assignment_refresh.refresh).click()
  await region.getByText(copy.assignment_refresh.saved, { exact: true }).waitFor({ state: 'visible' })
  after = await ledger(); check(after.writes === before.writes + 1 && after.reads === before.reads + 2, 'RECOVERY_ONLY_RETRIES_READ_REQUIRED')
  check(await region.locator('p.font-semibold').textContent() === 'Owned Realtor', 'RECOVERED_CURRENT_REQUIRED')
  await done(e, locale, 'read_failure')

  advance(locale + '_late_target'); await control('reset'); e = await pageFor(locale); region = await open(e.page, copy)
  await control('hold_after_write'); await e.page.evaluate(() => { window.__ownedAssignment.ignoreAbort = true }); await choose(region, copy)
  for (let i = 0; !(await ledger()).held && i < 60; i++) await new Promise(resolve => setTimeout(resolve, 50))
  check((await ledger()).held, 'HELD_POSTSAVE_READ_REQUIRED')
  await close(e.page); region = await open(e.page, copy, 'Owned Buyer B')
  check(await region.locator('p.font-semibold').textContent() === copy.agent_choices.none, 'NEW_TARGET_INITIAL_CURRENT_REQUIRED')
  await control('release'); await e.page.waitForFunction(() => window.__ownedAssignment.completedLate === 1)
  await e.page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  check(await region.locator('p.font-semibold').textContent() === copy.agent_choices.none
    && await region.locator('select').inputValue() === '' && await panel(e.page).getByText('Owned Buyer B', { exact: true }).count() === 1, 'LATE_OLD_TARGET_CANNOT_REPLACE_NEW_REQUIRED')
  await done(e, locale, 'late_target')
}
async function run() {
  advance('fixture'); const info = await lstat('/browser-run/owned.json')
  check(info.isFile() && !info.isSymbolicLink() && info.uid === process.getuid() && (info.mode & 0o077) === 0 && info.size <= 4096, 'OWNED_FIXTURE_REQUIRED')
  facts = JSON.parse(await readFile('/browser-run/owned.json', 'utf8')); check(facts.scope === 'owned-account-assignment-frontend' && /^[a-f0-9]{32}$/.test(facts.nonce), 'EXACT_FIXTURE_SCOPE_REQUIRED')
  browser = await chromium.launch({ headless: true })
  try {
    for (const locale of ['en', 'es']) await localeRun(locale)
    advance('final'); const final = await ledger()
    const counts = { contexts_created: contexts.length, contexts_closed: closed.size, contexts_live: browser.contexts().length, page_errors: pageErrors, unexpected_requests: unexpected, blocked_external: blocked, blocked_gsi: blockedKinds.gsi, blocked_google_fonts_stylesheet: blockedKinds.google_fonts_stylesheet, blocked_unknown: blockedKinds.unknown }
    check(Object.values(counts).every(value => Number.isSafeInteger(value) && value >= 0 && value <= 1000000), 'FINITE_FINAL_COUNTS_REQUIRED')
    writeSync(1, 'ACCOUNT_ASSIGNMENT_BROWSER_COUNTS ' + JSON.stringify(counts) + '\n')
    check(JSON.stringify(journeys) === JSON.stringify(['en', 'es'].flatMap(locale => ['readback', 'read_failure', 'late_target'].map(name => locale + '_' + name))) && geometries.length === 4 && new Set(geometries).size === 4, 'EXACT_FOCUSED_JOURNEYS_REQUIRED')
    check(contexts.length === 6 && closed.size === 6 && browser.contexts().length === 0 && pageErrors === 0 && unexpected === 0 && blocked <= 24
      && blockedKinds.unknown === 0 && blocked === blockedKinds.gsi + blockedKinds.google_fonts_stylesheet
      && final.writes === 6 && final.failures === 2 && final.releases === 2 && !final.held && final.malformed === 0 && final.refused === 0, 'OWNED_ISOLATED_FINAL_REQUIRED')
    await browser.close(); browser = null; clearTimeout(watchdog)
    writeSync(1, 'ACCOUNT_ASSIGNMENT_BROWSER_RESULT ' + JSON.stringify({ status: 'PASS', locales: 2, journeys: 6, geometries: 4, closed_contexts: 6,
      fresh_panel_reopen_checked: true, read_failure_readonly_recovery: true, actual_late_target_callback_checked: true,
      parent_list_field_dom_proof: false, ignored_abort_modeled: true, synthetic_writes: 6, real_user_mutations: 0,
      backend_auth_or_email_proof: false, page_errors: 0, unexpected_requests: 0, blocked_known_google: blocked }) + '\n')
  } finally { clearTimeout(watchdog); if (browser) { for (const context of contexts) if (!closed.has(context)) await context.close().catch(() => {}); await browser.close() } }
}
run().catch(fail)
