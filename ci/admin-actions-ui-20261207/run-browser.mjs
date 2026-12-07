import { lstat, readFile } from 'node:fs/promises'
import { writeSync } from 'node:fs'
import { chromium } from 'playwright-core'
const API = 'http://127.0.0.1:8918', DASH = 'http://127.0.0.1:4175', OFF = 'http://127.0.0.1:4176'
const A = '10000000-0000-4000-8000-000000000001', TARGET = '30000000-0000-4000-8000-000000000003'
const names = ['actions_gate_off', 'non_admin', 'preview_execute', 'draft_archive', 'uncertain_reload_pending', 'late_close', 'late_workspace', 'late_identity', 'late_logout']
const FONT = new URL('https://fonts.googleapis.com/css2?family=Fraunces:ital,opsz,wght@0,9..144,400;0,9..144,700;0,9..144,800;1,9..144,400&family=Inter:wght@400;500;600;700&display=swap').href
const contexts = [], closed = new Set(), journeys = [], geometries = []
let browser, facts, stage = 'fixture', watchdog, stopped = false, pageErrors = 0, unexpected = 0, blocked = 0
let google = 0, font = 0, unknown = 0, externalWrites = 0, ownedWrites = 0
class Failure extends Error {}
const check = (v, code) => { if (!v) throw new Failure(code) }
function advance(value) {
  check(value === 'fixture' || value === 'final' || /^(en|es)_(actions_gate_off|non_admin|preview_execute|draft_archive|uncertain_reload_pending|late_close|late_workspace|late_identity|late_logout)$/.test(value), 'FINITE_STAGE_REQUIRED')
  stage = value; clearTimeout(watchdog); watchdog = setTimeout(() => fail(new Failure('STAGE_TIMEOUT')), 60000)
}
function fail(error) {
  if (stopped) return; stopped = true
  const reason = error instanceof Failure && /^[A-Z][A-Z0-9_]{0,70}$/.test(error.message) ? error.message : error?.name === 'TimeoutError' ? 'TIMEOUT' : 'PROCESS_ERROR'
  writeSync(1, 'ADMIN_ACTION_UI_BROWSER_FAILURE ' + JSON.stringify({ stage, reason }) + '\n'); process.exit(1)
}
process.on('uncaughtException', fail); process.on('unhandledRejection', fail)
const button = (scope, label) => scope.getByRole('button', { name: label, exact: true })
async function control(action) {
  const r = await fetch(API + '/__ci/control', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Owned-Fixture': facts.nonce }, body: JSON.stringify({ action }) })
  check(r.status === 200, 'OWNED_CONTROL_REQUIRED'); return r.json()
}
async function ledger() {
  const r = await fetch(API + '/__ci/ledger', { headers: { 'X-Owned-Fixture': facts.nonce } }); check(r.status === 200, 'OWNED_LEDGER_REQUIRED'); return r.json()
}
async function held(name) { for (let i = 0; i < 60; i++) { if ((await ledger())[name]) return; await new Promise(r => setTimeout(r, 50)) } throw new Failure('HELD_RESPONSE_REQUIRED') }
async function context(locale) {
  const c = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, timezoneId: 'UTC', serviceWorkers: 'block' })
  contexts.push(c); c.setDefaultTimeout(15000); c.setDefaultNavigationTimeout(20000)
  c.on('page', p => p.on('pageerror', () => pageErrors++))
  c.on('request', r => {
    const u = new URL(r.url())
    if (![API, DASH, OFF].includes(u.origin) && r.method() !== 'GET') { unexpected++; externalWrites++ }
    if (u.origin === API && !['GET', 'OPTIONS'].includes(r.method()) && !(r.method() === 'POST'
      && ['/internal/assistant/session', '/internal/assistant/actions/preview', '/internal/assistant/actions/execute', '/internal/assistant/actions/status', '/auth/logout'].includes(u.pathname))) { unexpected++; ownedWrites++ }
  })
  await c.route('**/*', route => {
    const r = route.request(), u = new URL(r.url())
    if (![API, DASH, OFF].includes(u.origin)) {
      if (r.method() === 'GET' && u.origin === 'https://accounts.google.com' && u.pathname === '/gsi/client') google++
      else if (r.method() === 'GET' && u.href === FONT) font++
      else { unexpected++; unknown++ }
      blocked++; return route.abort('blockedbyclient')
    }
    return route.continue()
  })
  await c.addInitScript(({ locale, api, owned }) => {
    if (!owned.includes(location.origin)) return
    localStorage.setItem('ildr_lang', locale)
    const state = { ignoreExecuteAbort: false, lateExecutions: 0 }
    Object.defineProperty(window, '__ownedActions', { value: state })
    const original = window.fetch.bind(window)
    // Only the owned execute response ignores cancellation, so real callback
    // generation retirement is exercised after close/workspace/logout.
    window.fetch = (input, init) => state.ignoreExecuteAbort && String(input) === api + '/internal/assistant/actions/execute'
      ? original(input, { ...init, signal: undefined }).then(r => { state.lateExecutions++; return r }) : original(input, init)
  }, { locale, api: API, owned: [DASH, OFF] })
  return c
}
async function pageFor(locale, origin = DASH) {
  const owner = await context(locale), page = await owner.newPage()
  await page.goto(origin + '/calculator?workspace=buyer', { waitUntil: 'domcontentloaded' }); await page.bringToFront()
  await page.locator('main').waitFor({ state: 'visible' }); await page.waitForLoadState('networkidle')
  return { owner, page }
}
async function open(page, copy, actions = true) {
  await button(page, copy.open).click()
  const panel = page.getByRole('dialog', { name: copy.title, exact: true })
  await panel.getByText(copy.states.unavailable, { exact: true }).waitFor({ state: 'visible' })
  if (actions) await panel.getByRole('heading', { name: copy.actions.title, exact: true }).waitFor({ state: 'visible' })
  return panel
}
async function editPreview(page, copy, title) {
  const panel = await open(page, copy)
  await panel.getByLabel(copy.actions.operation, { exact: true }).selectOption('listing.edit')
  await panel.getByLabel(copy.actions.target, { exact: true }).fill(TARGET)
  await panel.getByLabel(copy.actions.fields.title, { exact: true }).fill(title)
  await button(panel, copy.actions.preview).click()
  await panel.getByText(copy.actions.states.ready, { exact: true }).waitFor({ state: 'visible' })
  return panel
}
async function confirm(panel, copy) {
  const phrase = await panel.locator('code').filter({ hasText: /^(CREATE DRAFT|EDIT LISTING|ARCHIVE LISTING) / }).innerText()
  await panel.getByLabel(copy.actions.confirm_help, { exact: true }).fill(phrase)
  await button(panel, copy.actions.confirm).click()
}
async function executed(panel, copy) { await panel.getByText(copy.actions.states.executed, { exact: true }).waitFor({ state: 'visible' }) }
async function lateDelivered(page) { await page.waitForFunction(() => window.__ownedActions.lateExecutions === 1); await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))) }
async function metadataOnly(page) {
  const values = await page.evaluate(() => Object.keys(localStorage).filter(k => k.startsWith('ildr:internal-action:')).map(k => [k, JSON.parse(localStorage.getItem(k))]))
  check(values.length === 1 && values[0][0] === 'ildr:internal-action:v1:' + A, 'ACTOR_OPAQUE_SENTINEL_REQUIRED')
  const value = values[0][1]
  check(Object.keys(value).sort().join(',') === 'phase,request_id,version' && value.version === 1
    && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(value.request_id) && value.phase === 'execution-possible', 'NO_PRIVATE_STORAGE_REQUIRED')
  return value.request_id
}
async function geometry(page, panel, locale) {
  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 844 })
    const v = await panel.evaluate(node => {
      const r = node.getBoundingClientRect(), controls = Array.from(node.querySelectorAll('button,input,select,textarea')).filter(n => n.getClientRects().length)
      return { doc: document.documentElement.scrollWidth, width: innerWidth, inside: r.left >= -1 && r.right <= innerWidth + 1 && r.top >= 0 && r.bottom <= innerHeight + 1,
        controls: controls.length, horizontal: controls.every(n => { const c = n.getBoundingClientRect(); return c.left >= r.left - 1 && c.right <= r.right + 1 && c.width > 0 }) }
    })
    check(v.width === width && v.doc <= width + 1 && v.inside && v.controls > 0 && v.horizontal, 'ACTION_GEOMETRY_REQUIRED'); geometries.push(locale + '_' + width)
  }
}
async function done(owner, locale, name) { await owner.close(); closed.add(owner); journeys.push(locale + '_' + name) }
async function runLocale(locale) {
  const bundle = JSON.parse(await readFile(new URL('./' + locale + '.json', import.meta.url), 'utf8')), copy = bundle.internal_assistant
  advance(locale + '_actions_gate_off'); await control('reset')
  let before = await ledger(), e = await pageFor(locale, OFF), panel = await open(e.page, copy, false)
  check(await panel.getByRole('heading', { name: copy.actions.title, exact: true }).count() === 0, 'DEFAULT_ACTION_GATE_ABSENT_REQUIRED')
  let now = await ledger(); check(now.previews === before.previews && now.executes === before.executes && now.statuses === before.statuses, 'DEFAULT_ACTION_GATE_NO_REQUESTS_REQUIRED')
  await done(e.owner, locale, 'actions_gate_off')

  advance(locale + '_non_admin'); await control('reset'); await control('non_admin'); before = await ledger(); e = await pageFor(locale)
  await button(e.page, copy.open).click(); panel = e.page.getByRole('dialog', { name: copy.title, exact: true })
  await panel.getByText(copy.states.idle, { exact: true }).waitFor({ state: 'visible' })
  check(await panel.getByRole('heading', { name: copy.actions.title, exact: true }).count() === 0, 'NON_ADMIN_ACTIONS_ABSENT_REQUIRED')
  now = await ledger(); check(now.previews === before.previews && now.executes === before.executes && now.statuses === before.statuses, 'NON_ADMIN_NO_ACTION_REQUESTS_REQUIRED')
  await done(e.owner, locale, 'non_admin')

  advance(locale + '_preview_execute'); await control('reset'); e = await pageFor(locale)
  const title = 'OWNED <b>NEW PRIVATE ' + locale + '</b>'
  before = await ledger(); panel = await editPreview(e.page, copy, title)
  check((await ledger()).executes === before.executes, 'PREVIEW_NEVER_EXECUTES_REQUIRED')
  await panel.getByText(title, { exact: true }).waitFor({ state: 'visible' }); check(await panel.locator('b,script').count() === 0, 'PLAIN_PREVIEW_FACTS_REQUIRED')
  await panel.getByLabel(copy.actions.confirm_help, { exact: true }).fill('yes'); check(await button(panel, copy.actions.confirm).isDisabled(), 'EXACT_PHRASE_REQUIRED')
  await geometry(e.page, panel, locale); await confirm(panel, copy); await executed(panel, copy)
  check((await ledger()).executes === before.executes + 1 && (await ledger()).applied === before.applied + 1, 'ONE_EXPLICIT_EXECUTION_REQUIRED')
  check(await e.page.evaluate(() => Object.keys(localStorage).filter(k => k.startsWith('ildr:internal-action:')).length) === 0, 'TERMINAL_RELEASE_REQUIRED')
  await done(e.owner, locale, 'preview_execute')

  advance(locale + '_draft_archive'); await control('reset'); e = await pageFor(locale); panel = await open(e.page, copy)
  await panel.getByLabel(copy.actions.fields.title, { exact: false }).fill('OWNED PRIVATE DRAFT')
  await panel.getByLabel(copy.actions.fields.price, { exact: false }).fill('100')
  await panel.getByLabel(copy.actions.fields.location, { exact: false }).fill('OWNED AREA')
  await button(panel, copy.actions.preview).click(); await panel.getByText(copy.actions.states.ready, { exact: true }).waitFor({ state: 'visible' })
  check(await panel.getByText(copy.actions.statuses.draft, { exact: true }).count() === 1, 'PRIVATE_DRAFT_REQUIRED')
  await confirm(panel, copy); await executed(panel, copy); await button(panel, copy.actions.new_action).click()
  await panel.getByLabel(copy.actions.operation, { exact: true }).selectOption('listing.archive')
  await panel.getByLabel(copy.actions.target, { exact: true }).fill(TARGET); await button(panel, copy.actions.preview).click()
  await panel.getByText(copy.actions.states.ready, { exact: true }).waitFor({ state: 'visible' })
  await panel.getByText(copy.actions.effects.soft_archive_not_physical_delete, { exact: true }).waitFor({ state: 'visible' })
  await confirm(panel, copy); await executed(panel, copy); await done(e.owner, locale, 'draft_archive')

  advance(locale + '_uncertain_reload_pending'); await control('reset'); e = await pageFor(locale); panel = await editPreview(e.page, copy, 'OWNED RELOAD PRIVATE')
  await control('hold_execute'); await confirm(panel, copy); await held('held_execute'); const request = await metadataOnly(e.page)
  before = await ledger(); await e.page.reload({ waitUntil: 'domcontentloaded' }); await e.page.waitForLoadState('networkidle')
  panel = await open(e.page, copy); await panel.getByText(copy.actions.states.unknown, { exact: true }).waitFor({ state: 'visible' })
  check(await panel.getByText(request, { exact: true }).count() === 1 && await panel.getByText('OWNED RELOAD PRIVATE', { exact: true }).count() === 0, 'RELOAD_ONLY_OPAQUE_REFERENCE_REQUIRED')
  await button(panel, copy.actions.check_status).click(); await panel.getByText(copy.actions.pending_recovery, { exact: true }).waitFor({ state: 'visible' })
  check(await button(panel, copy.actions.new_action).count() === 0 && await button(panel, copy.actions.discard_preview).count() === 0, 'PENDING_CANNOT_NEW_UUID_REQUIRED')
  now = await ledger(); check(now.previews === before.previews && now.executes === before.executes, 'NO_BLIND_REPLAY_AFTER_RELOAD_REQUIRED')
  await metadataOnly(e.page); await control('release_execute'); await button(panel, copy.actions.check_status).click(); await executed(panel, copy)
  check((await ledger()).executes === before.executes, 'STATUS_ONLY_RECOVERY_REQUIRED'); await done(e.owner, locale, 'uncertain_reload_pending')

  for (const name of ['late_close', 'late_workspace', 'late_identity', 'late_logout']) {
    advance(locale + '_' + name); await control('reset'); e = await pageFor(locale); panel = await editPreview(e.page, copy, 'OWNED LATE PRIVATE ' + name)
    await control(name === 'late_logout' ? 'hold_execute_logout' : 'hold_execute')
    await e.page.evaluate(() => { window.__ownedActions.ignoreExecuteAbort = true }); await confirm(panel, copy); await held('held_execute'); await metadataOnly(e.page)
    if (name === 'late_close') { await button(panel, copy.close).click(); panel = await open(e.page, copy) }
    else if (name === 'late_workspace') {
      await e.page.evaluate(() => { history.pushState({}, '', '/calculator?workspace=owner'); window.dispatchEvent(new PopStateEvent('popstate')) })
      await e.page.waitForURL(u => u.searchParams.get('workspace') === 'owner')
      check(await e.page.locator('#dashboard-workspace').inputValue() === 'Owner', 'REAL_WORKSPACE_PROP_REQUIRED'); panel = await open(e.page, copy)
    } else if (name === 'late_identity') await control('identity_swap')
    else { await e.page.locator('main').getByRole('button').first().click(); await button(e.page, bundle.nav.logout).click(); await held('held_logout')
      check(await e.page.getByRole('dialog', { name: copy.title, exact: true }).count() === 0, 'LOGOUT_BEFORE_AWAIT_REQUIRED') }
    await control('release_execute'); await lateDelivered(e.page)
    check(await e.page.getByText(copy.actions.states.executed, { exact: true }).count() === 0, 'LATE_CALLBACK_MUST_NOT_RELEASE_RESULT_REQUIRED')
    if (name === 'late_identity') await panel.getByText(copy.states['access-changed'], { exact: true }).waitFor({ state: 'visible' })
    else if (name === 'late_logout') { await control('release_logout'); await e.page.waitForURL(u => u.origin === OFF && u.pathname === '/login') }
    else {
      await panel.getByText(copy.actions.states.unknown, { exact: true }).waitFor({ state: 'visible' })
      await button(panel, copy.actions.check_status).click(); await executed(panel, copy)
    }
    await done(e.owner, locale, name)
  }
}
async function run() {
  advance('fixture'); const info = await lstat('/browser-run/owned.json')
  check(info.isFile() && !info.isSymbolicLink() && info.uid === process.getuid() && !(info.mode & 0o077) && info.size <= 4096, 'PRIVATE_FIXTURE_REQUIRED')
  facts = JSON.parse(await readFile('/browser-run/owned.json', 'utf8')); check(facts.scope === 'owned-admin-actions-ui' && /^[a-f0-9]{32}$/.test(facts.nonce), 'FIXED_FIXTURE_SCOPE_REQUIRED')
  browser = await chromium.launch({ headless: true })
  try {
    for (const locale of ['en', 'es']) await runLocale(locale)
    advance('final'); check(JSON.stringify(journeys) === JSON.stringify(['en', 'es'].flatMap(l => names.map(n => l + '_' + n))), 'EXACT18_ACTION_JOURNEYS_REQUIRED')
    check(geometries.length === 4 && new Set(geometries).size === 4, 'EXACT4_ACTION_GEOMETRIES_REQUIRED')
    const final = await ledger(); check(!final.held_execute && !final.held_logout && !final.malformed && !final.refused, 'OWNED_FIXTURE_CLEAN_REQUIRED')
    const counters = { page_errors: pageErrors, unexpected_requests: unexpected, blocked_external: blocked, blocked_known_google: google,
      blocked_known_font_stylesheet: font, blocked_unknown_external: unknown, unexpected_external_writes: externalWrites,
      unexpected_owned_writes: ownedWrites, contexts: contexts.length, closed_contexts: closed.size, remaining_browser_contexts: browser.contexts().length }
    writeSync(1, 'ADMIN_ACTION_UI_BROWSER_FINAL_COUNTERS ' + JSON.stringify(counters) + '\n')
    check(!pageErrors && !unexpected && blocked <= 64 && contexts.length === 18 && closed.size === 18 && browser.contexts().length === 0
      && blocked === google + font + unknown && font > 0 && !unknown && !externalWrites && !ownedWrites, 'BROWSER_ISOLATION_REQUIRED')
    await browser.close(); browser = null; clearTimeout(watchdog)
    writeSync(1, 'ADMIN_ACTION_UI_BROWSER_RESULT ' + JSON.stringify({ status: 'PASS', locales: 2, journeys: 18, geometries: 4, closed_contexts: 18,
      independent_action_default_off: true, non_admin_readonly: true, explicit_preview_confirm: true, private_draft_soft_archive: true,
      reload_opaque_continuity: true, pending_no_fresh_uuid: true, ignored_abort_late_callback_checked: true, close_workspace_logout_retired: true,
      same_role_identity_refused: true, safe_plain_preview: true, page_errors: 0, unexpected_requests: 0,
      blocked_known_google: google, blocked_known_font_stylesheet: font, blocked_unknown_external: 0, external_provider_calls: 0, backend_auth_or_model_proof: false }) + '\n')
  } finally { clearTimeout(watchdog); if (browser) { for (const c of contexts) if (!closed.has(c)) await c.close().catch(() => {}); await browser.close() } }
}
run().catch(fail)
