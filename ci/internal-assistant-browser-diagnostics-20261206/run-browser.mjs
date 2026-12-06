import { lstat, readFile } from 'node:fs/promises'
import { writeSync } from 'node:fs'
import { chromium } from 'playwright-core'

const API = 'http://127.0.0.1:8918', DASH = 'http://127.0.0.1:4175', OFF = 'http://127.0.0.1:4176'
const names = ['disabled', 'answer', 'identity_swap', 'late_close', 'late_logout', 'late_workspace', 'late_visibility', 'post_identity_swap']
const FONT_STYLESHEET = new URL("https://fonts.googleapis.com/css2?family=Fraunces:ital,opsz,wght@0,9..144,400;0,9..144,700;0,9..144,800;1,9..144,400&family=Inter:wght@400;500;600;700&display=swap").href
const contexts = [], closed = new Set(), journeys = [], geometries = []
let browser, facts, stage = 'fixture', watchdog, stopped = false, pageErrors = 0, unexpected = 0, blocked = 0
let blockedGoogle = 0, blockedStylesheet = 0, blockedUnknown = 0, externalWrites = 0, ownedWrites = 0
class Failure extends Error {}
const check = (value, code) => { if (!value) throw new Failure(code) }
function advance(value) {
  check(value === 'fixture' || value === 'final' || /^(en|es)_(disabled|answer|identity_swap|late_close|late_logout|late_workspace|late_visibility|post_identity_swap)$/.test(value), 'FINITE_STAGE_REQUIRED')
  stage = value; clearTimeout(watchdog); watchdog = setTimeout(() => fail(new Failure('STAGE_TIMEOUT')), 60000)
}
function fail(error) {
  if (stopped) return; stopped = true
  const reason = error instanceof Failure && /^[A-Z][A-Z0-9_]{0,70}$/.test(error.message) ? error.message : error?.name === 'TimeoutError' ? 'TIMEOUT' : 'PROCESS_ERROR'
  writeSync(1, 'INTERNAL_ASSISTANT_BROWSER_FAILURE ' + JSON.stringify({ stage, reason }) + '\n')
  process.exit(1)
}
process.on('uncaughtException', fail); process.on('unhandledRejection', fail)
const button = (scope, name) => scope.getByRole('button', { name, exact: true })
const answerText = locale => 'OWNED ' + locale + ' <b>plain answer</b> https://untrusted.example/no-link'
async function control(action) {
  const response = await fetch(API + '/__ci/control', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Owned-Fixture': facts.nonce }, body: JSON.stringify({ action }) })
  check(response.status === 200, 'OWNED_CONTROL_REQUIRED'); return response.json()
}
async function ledger() {
  const response = await fetch(API + '/__ci/ledger', { headers: { 'X-Owned-Fixture': facts.nonce } })
  check(response.status === 200, 'OWNED_LEDGER_REQUIRED'); return response.json()
}
async function held(kind) {
  for (let i = 0; i < 60; i++) {
    if ((await ledger())[kind]) return
    await new Promise(resolve => setTimeout(resolve, 50))
  }
  throw new Failure('OWNED_HELD_RESPONSE_REQUIRED')
}
async function context(locale) {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, timezoneId: 'UTC', serviceWorkers: 'block' })
  contexts.push(context); context.setDefaultTimeout(15000); context.setDefaultNavigationTimeout(20000)
  context.on('page', page => page.on('pageerror', () => pageErrors++))
  context.on('request', request => {
    const url = new URL(request.url())
    if (![API, DASH, OFF].includes(url.origin) && request.method() !== 'GET') { unexpected++; externalWrites++ }
    if (url.origin === API && !['GET', 'OPTIONS'].includes(request.method())
      && !(request.method() === 'POST' && ['/internal/assistant/session', '/internal/assistant/turn', '/auth/logout'].includes(url.pathname))) { unexpected++; ownedWrites++ }
  })
  await context.route('**/*', route => {
    const request = route.request(), url = new URL(request.url())
    if (![API, DASH, OFF].includes(url.origin)) {
      if (request.method() === 'GET' && url.origin === 'https://accounts.google.com' && url.pathname === '/gsi/client') blockedGoogle++
      else if (request.method() === 'GET' && url.href === FONT_STYLESHEET) blockedStylesheet++
      else { unexpected++; blockedUnknown++ }
      blocked++; return route.abort('blockedbyclient')
    }
    return route.continue()
  })
  await context.addInitScript(({ locale, api, owned }) => {
    if (!owned.includes(location.origin)) return
    localStorage.setItem('ildr_lang', locale)
    const state = { ignoreTurnAbort: false, completedLateTurns: 0 }
    Object.defineProperty(window, '__ownedAssistant', { value: state })
    // Deliberately modeled ignored cancellation on the owned turn transport only.
    // This makes a real late fetch resolve after UI retirement, rather than
    // claiming browser AbortController delivery alone proves generation guards.
    const original = window.fetch.bind(window)
    window.fetch = (input, init) => {
      if (state.ignoreTurnAbort && String(input) === api + '/internal/assistant/turn') {
        return original(input, { ...init, signal: undefined }).then(response => { state.completedLateTurns++; return response })
      }
      return original(input, init)
    }
  }, { locale, api: API, owned: [DASH, OFF] })
  return context
}
async function pageFor(locale, origin = DASH) {
  const owner = await context(locale), page = await owner.newPage()
  await page.goto(origin + '/calculator?workspace=buyer', { waitUntil: 'domcontentloaded' }); await page.bringToFront()
  await page.locator('#dashboard-workspace').waitFor({ state: 'attached' })
  await page.waitForLoadState('networkidle')
  check(await page.locator('#dashboard-workspace').inputValue() === 'Buyer', 'ACTUAL_WORKSPACE_REQUIRED')
  return { owner, page }
}
async function open(page, copy) {
  await button(page, copy.open).click()
  const panel = page.getByRole('dialog', { name: copy.title, exact: true })
  await panel.getByText(copy.states.idle, { exact: true }).waitFor({ state: 'visible' })
  await panel.getByLabel(copy.question, { exact: true }).waitFor({ state: 'visible' })
  return panel
}
async function geometry(page, panel, locale, label) {
  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 844 })
    const value = await panel.evaluate(node => {
      const rect = node.getBoundingClientRect(), controls = Array.from(node.querySelectorAll('button,textarea,a')).filter(item => item.getClientRects().length)
      return { width: innerWidth, document: document.documentElement.scrollWidth,
        inside: rect.left >= -1 && rect.right <= innerWidth + 1 && rect.top >= 0 && rect.bottom <= innerHeight + 1,
        controls: controls.length, controls_inside: controls.every(item => { const r = item.getBoundingClientRect(); return r.left >= rect.left - 1 && r.right <= rect.right + 1 && r.width > 0 }) }
    })
    check(value.width === width && value.document <= width + 1 && value.inside && value.controls > 0 && value.controls_inside, 'ACTUAL_PANEL_GEOMETRY_REQUIRED')
    geometries.push(locale + '_' + label + '_' + width)
  }
}
async function done(owner, locale, name) {
  await owner.close(); closed.add(owner); journeys.push(locale + '_' + name)
}
async function lateDelivered(page) {
  await page.waitForFunction(() => window.__ownedAssistant.completedLateTurns === 1)
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
}
async function runLocale(locale) {
  const bundle = JSON.parse(await readFile(new URL('./' + locale + '.json', import.meta.url), 'utf8')), copy = bundle.internal_assistant
  advance(locale + '_disabled'); await control('reset')
  let before = await ledger(), e = await pageFor(locale, OFF)
  check(await button(e.page, copy.open).count() === 0, 'DEFAULT_OFF_LAUNCHER_ABSENT_REQUIRED')
  check((await ledger()).sessions === before.sessions && (await ledger()).turns === before.turns, 'DEFAULT_OFF_NO_REQUESTS_REQUIRED')
  await done(e.owner, locale, 'disabled')

  advance(locale + '_answer'); await control('reset'); e = await pageFor(locale)
  let panel = await open(e.page, copy)
  await panel.getByLabel(copy.question, { exact: true }).fill('OWNED ' + locale + ' question')
  await button(panel, copy.ask).click()
  await panel.getByText(answerText(locale), { exact: true }).waitFor({ state: 'visible' })
  check(await panel.locator('b,script,source').count() === 0 && await panel.locator('a').count() === 1, 'PLAIN_TEXT_ANSWER_REQUIRED')
  check(await panel.getByRole('link', { name: 'OWNED <source>', exact: true }).getAttribute('href') === '/leads?workspace=admin', 'FIXED_SERVER_LINK_REQUIRED')
  await geometry(e.page, panel, locale, 'answer'); await done(e.owner, locale, 'answer')

  advance(locale + '_identity_swap'); await control('reset'); e = await pageFor(locale)
  before = await ledger(); await control('identity_swap'); await button(e.page, copy.open).click()
  panel = e.page.getByRole('dialog', { name: copy.title, exact: true })
  await panel.getByText(copy.states['access-changed'], { exact: true }).waitFor({ state: 'visible' })
  check(await panel.locator('textarea').count() === 0 && (await ledger()).turns === before.turns, 'INITIAL_SAME_ROLE_IDENTITY_REFUSAL_REQUIRED')
  await geometry(e.page, panel, locale, 'access'); await done(e.owner, locale, 'identity_swap')

  for (const name of ['late_close', 'late_logout', 'late_workspace', 'late_visibility', 'post_identity_swap']) {
    advance(locale + '_' + name); await control('reset'); e = await pageFor(locale)
    panel = await open(e.page, copy)
    await control(name === 'late_logout' ? 'hold_logout' : 'hold_turn')
    await e.page.evaluate(() => { window.__ownedAssistant.ignoreTurnAbort = true })
    const oldQuestion = 'OWNED OLD PRIVATE ' + locale + ' ' + name
    await panel.getByLabel(copy.question, { exact: true }).fill(oldQuestion)
    await button(panel, copy.ask).click(); await held('held_turn')
    if (name === 'late_close') {
      await button(panel, copy.close).click(); panel = await open(e.page, copy)
      await panel.getByLabel(copy.question, { exact: true }).fill('OWNED REPLACEMENT DRAFT')
    } else if (name === 'late_logout') {
      await e.page.locator('main').getByRole('button').first().click()
      await button(e.page, bundle.nav.logout).click(); await held('held_logout')
      check(await e.page.getByRole('dialog', { name: copy.title, exact: true }).count() === 0, 'LOGOUT_BEFORE_AWAIT_RETIREMENT_REQUIRED')
    } else if (name === 'late_workspace') {
      // The supported workspace URL changes real App props/key, not a mocked
      // controller method. The calculator keeps unrelated page API work absent.
      await e.page.evaluate(() => { history.pushState({}, '', '/calculator?workspace=owner'); window.dispatchEvent(new PopStateEvent('popstate')) })
      await e.page.waitForURL(url => url.searchParams.get('workspace') === 'owner')
      check(await e.page.locator('#dashboard-workspace').inputValue() === 'Owner', 'REAL_WORKSPACE_PROP_CHANGED_REQUIRED')
      panel = await open(e.page, copy); await panel.getByLabel(copy.question, { exact: true }).fill('OWNED REPLACEMENT DRAFT')
    } else if (name === 'late_visibility') {
      await e.page.evaluate(() => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => true }); document.dispatchEvent(new Event('visibilitychange')) })
      check(await e.page.getByRole('dialog', { name: copy.title, exact: true }).count() === 0, 'MODELED_VISIBILITY_HIDES_IMMEDIATELY_REQUIRED')
    } else await control('identity_swap')
    await control('release_turn'); await lateDelivered(e.page)
    check(await e.page.getByText(answerText(locale), { exact: true }).count() === 0 && await e.page.getByText(oldQuestion, { exact: true }).count() === 0, 'ACTUAL_LATE_CALLBACK_CANNOT_REVIVE_REQUIRED')
    if (name === 'late_close' || name === 'late_workspace') check(await panel.getByLabel(copy.question, { exact: true }).inputValue() === 'OWNED REPLACEMENT DRAFT', 'NEW_DRAFT_PRESERVED_AFTER_LATE_CALLBACK_REQUIRED')
    if (name === 'late_logout') {
      await control('release_logout'); await e.page.waitForURL(url => url.origin === OFF && url.pathname === '/login')
    } else if (name === 'late_visibility') {
      await e.page.evaluate(() => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => false }); document.dispatchEvent(new Event('visibilitychange')) })
      panel = e.page.getByRole('dialog', { name: copy.title, exact: true }); await panel.getByText(copy.states.idle, { exact: true }).waitFor({ state: 'visible' })
      check(await panel.getByLabel(copy.question, { exact: true }).inputValue() === '', 'VISIBILITY_RETURN_FRESH_EMPTY_STATE_REQUIRED')
    } else if (name === 'post_identity_swap') await panel.getByText(copy.states['access-changed'], { exact: true }).waitFor({ state: 'visible' })
    await done(e.owner, locale, name)
  }
}
async function run() {
  advance('fixture')
  const file = '/browser-run/owned.json', info = await lstat(file)
  check(info.isFile() && !info.isSymbolicLink() && info.uid === process.getuid() && (info.mode & 0o077) === 0 && info.size <= 4096, 'PRIVATE_SYNTHETIC_FIXTURE_REQUIRED')
  facts = JSON.parse(await readFile(file, 'utf8')); check(facts.scope === 'owned-internal-assistant-frontend' && /^[a-f0-9]{32}$/.test(facts.nonce), 'FIXED_FIXTURE_SCOPE_REQUIRED')
  browser = await chromium.launch({ headless: true })
  try {
    for (const locale of ['en', 'es']) await runLocale(locale)
    advance('final')
    check(JSON.stringify(journeys) === JSON.stringify(['en', 'es'].flatMap(locale => names.map(name => locale + '_' + name))), 'EXACT_FOCUSED_JOURNEYS_REQUIRED')
    check(geometries.length === 8 && new Set(geometries).size === 8, 'EXACT_GEOMETRIES_REQUIRED')
    const final = await ledger()
    check(!final.held_turn && !final.held_logout && final.malformed === 0 && final.refused === 0, 'MOCK_FINAL_STATE_CLEAN_REQUIRED')
    const counters = { page_errors: pageErrors, unexpected_requests: unexpected, blocked_external: blocked,
      blocked_known_google: blockedGoogle, blocked_known_font_stylesheet: blockedStylesheet, blocked_unknown_external: blockedUnknown,
      unexpected_external_writes: externalWrites, unexpected_owned_writes: ownedWrites,
      contexts: contexts.length, closed_contexts: closed.size, remaining_browser_contexts: browser.contexts().length }
    writeSync(1, 'INTERNAL_ASSISTANT_BROWSER_FINAL_COUNTERS ' + JSON.stringify(counters) + '\n')
    check(pageErrors === 0 && unexpected === 0 && blocked <= 64 && contexts.length === closed.size && closed.size === 16 && browser.contexts().length === 0
      && blocked === blockedGoogle + blockedStylesheet + blockedUnknown && blockedStylesheet > 0 && blockedUnknown === 0 && externalWrites === 0 && ownedWrites === 0, 'OWNED_BROWSER_ISOLATION_REQUIRED')
    await browser.close(); browser = null; clearTimeout(watchdog)
    writeSync(1, 'INTERNAL_ASSISTANT_BROWSER_RESULT ' + JSON.stringify({ status: 'PASS', locales: 2, journeys: 16, geometries: 8,
      closed_contexts: 16, default_off_no_requests: true, same_role_identity_refused: true, ignored_abort_late_callback_checked: true,
      logout_close_workspace_retired: true, modeled_visibility_retired: true, safe_plain_text_links: true, page_errors: 0,
      unexpected_requests: 0, blocked_known_google: blockedGoogle, blocked_known_font_stylesheet: blockedStylesheet,
      blocked_unknown_external: 0, known_font_stylesheet_aborted: true, external_provider_calls: 0, backend_auth_or_model_proof: false }) + '\n')
  } finally { clearTimeout(watchdog); if (browser) { for (const context of contexts) if (!closed.has(context)) await context.close().catch(() => {}); await browser.close() } }
}
run().catch(fail)
