import { lstat, readFile } from 'node:fs/promises'
import { writeSync } from 'node:fs'
import { chromium } from 'playwright-core'
const API = 'http://127.0.0.1:8918', DASH = 'http://127.0.0.1:4175', OFF = 'http://127.0.0.1:4176'
const A = '10000000-0000-4000-8000-000000000001', B = '20000000-0000-4000-8000-000000000002'
const TARGET = '30000000-0000-4000-8000-000000000003', PAGE2 = '30000000-0000-4000-8000-000000000013'
const names = ['search_confirm', 'location_browse_pages', 'manual_reference', 'late_query', 'late_hide', 'late_workspace', 'late_identity']
const FONT = new URL('https://fonts.googleapis.com/css2?family=Fraunces:ital,opsz,wght@0,9..144,400;0,9..144,700;0,9..144,800;1,9..144,400&family=Inter:wght@400;500;600;700&display=swap').href
const contexts = [], closed = new Set(), journeys = [], geometries = []
let browser, facts, stage = 'fixture', substep = 'start', watchdog, stopped = false
let pageErrors = 0, unexpected = 0, blocked = 0, google = 0, font = 0, unknown = 0, externalWrites = 0, ownedWrites = 0
class Failure extends Error {}
const check = (v, code) => { if (!v) throw new Failure(code) }
const counters = () => ({ page_errors: pageErrors, unexpected_requests: unexpected, blocked_external: blocked,
  blocked_known_google: google, blocked_known_font_stylesheet: font, blocked_unknown_external: unknown,
  unexpected_external_writes: externalWrites, unexpected_owned_writes: ownedWrites, contexts: contexts.length,
  closed_contexts: closed.size, remaining_browser_contexts: browser?.contexts().length ?? 0 })
function advance(value) {
  check(value === 'fixture' || value === 'final' || /^(en|es)_(search_confirm|location_browse_pages|manual_reference|late_query|late_hide|late_workspace|late_identity)$/.test(value), 'FINITE_STAGE_REQUIRED')
  stage = value; substep = 'start'; clearTimeout(watchdog); watchdog = setTimeout(() => fail(new Failure('STAGE_TIMEOUT')), 60000)
}
function step(value) { check(['start', 'open', 'search', 'select', 'preview', 'confirm', 'browse', 'page', 'manual', 'hold', 'replace', 'release', 'assert', 'close'].includes(value), 'FINITE_SUBSTEP_REQUIRED'); substep = value }
function fail(error) {
  if (stopped) return; stopped = true
  const reason = error instanceof Failure && /^[A-Z][A-Z0-9_]{0,70}$/.test(error.message) ? error.message : error?.name === 'TimeoutError' ? 'TIMEOUT' : 'PROCESS_ERROR'
  writeSync(1, 'PROPERTY_PICKER_UI_BROWSER_FAILURE ' + JSON.stringify({ stage, substep, reason, counters: counters() }) + '\n'); process.exit(1)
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
async function held() { for (let i = 0; i < 60; i++) { if ((await ledger()).held_search) return; await new Promise(r => setTimeout(r, 50)) } throw new Failure('HELD_READ_REQUIRED') }
async function observed(predicate) { for (let i = 0; i < 60; i++) { const data = await ledger(); if (predicate(data)) return data; await new Promise(r => setTimeout(r, 50)) } throw new Failure('FINITE_LEDGER_OBSERVATION_REQUIRED') }
async function pageFor(locale) {
  const owner = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, timezoneId: 'UTC', serviceWorkers: 'block' })
  contexts.push(owner); owner.setDefaultTimeout(15000); owner.setDefaultNavigationTimeout(20000)
  owner.on('page', p => p.on('pageerror', () => pageErrors++))
  owner.on('request', r => {
    const u = new URL(r.url())
    if (![API, DASH, OFF].includes(u.origin) && r.method() !== 'GET') { unexpected++; externalWrites++ }
    if (u.origin === API && !['GET', 'OPTIONS'].includes(r.method()) && !(r.method() === 'POST'
      && ['/internal/assistant/session', '/internal/assistant/actions/preview', '/internal/assistant/actions/execute', '/internal/assistant/actions/status', '/auth/logout'].includes(u.pathname))) { unexpected++; ownedWrites++ }
  })
  await owner.route('**/*', route => {
    const r = route.request(), u = new URL(r.url())
    if (![API, DASH, OFF].includes(u.origin)) {
      if (r.method() === 'GET' && u.origin === 'https://accounts.google.com' && u.pathname === '/gsi/client' && !u.search && !u.hash) google++
      else if (r.method() === 'GET' && u.href === FONT) font++
      else { unexpected++; unknown++ }
      blocked++; return route.abort('blockedbyclient')
    }
    return route.continue()
  })
  await owner.addInitScript(({ locale, api, owned }) => {
    if (!owned.includes(location.origin)) return
    localStorage.setItem('ildr_lang', locale)
    const state = { ignoreReadAbort: false, lateReads: 0 }
    Object.defineProperty(window, '__ownedPicker', { value: state })
    const original = window.fetch.bind(window)
    // Only a held owned older-query GET ignores abort. Never a write or session.
    window.fetch = (input, init) => {
      const url = new URL(String(input), location.href)
      return state.ignoreReadAbort && (!init?.method || init.method === 'GET') && url.origin === api
        && url.pathname === '/admin/listings' && url.searchParams.get('q') === 'older'
        ? original(input, { ...init, signal: undefined }).then(r => { state.lateReads++; return r }) : original(input, init)
    }
  }, { locale, api: API, owned: [DASH, OFF] })
  const page = await owner.newPage()
  await page.goto(DASH + '/calculator?workspace=buyer', { waitUntil: 'domcontentloaded' }); await page.bringToFront()
  await page.locator('main').waitFor({ state: 'visible' }); await page.waitForLoadState('networkidle')
  return { owner, page }
}
async function open(page, copy) {
  step('open'); await button(page, copy.open).click()
  const panel = page.getByRole('dialog', { name: copy.title, exact: true })
  await panel.getByText(copy.states.unavailable, { exact: true }).waitFor({ state: 'visible' })
  await panel.getByLabel(copy.actions.operation, { exact: true }).selectOption('listing.edit')
  await panel.getByLabel(copy.picker.search, { exact: true }).waitFor({ state: 'visible' })
  return panel
}
const rows = (panel, copy) => panel.getByRole('list', { name: copy.picker.results_label, exact: true }).getByRole('button')
async function query(panel, copy, text) {
  step('search'); const input = panel.getByLabel(copy.picker.search, { exact: true })
  const before = await ledger(); await input.fill(text); await input.press('Enter')
  const title = { Cabarete: 'OWNED Cabarete Villa', Santiago: 'OWNED Page Two Land', newer: 'OWNED newer property' }[text]
  check(title, 'FIXED_QUERY_REQUIRED'); await rows(panel, copy).filter({ hasText: title }).waitFor({ state: 'visible' })
  const after = await ledger(); check(after.previews === before.previews && after.executes === before.executes && after.reads > before.reads, 'ENTER_ONLY_READ_REQUIRED')
}
async function choose(panel, copy, title, id) {
  step('select'); const row = rows(panel, copy).filter({ hasText: title }); check(await row.count() === 1, 'UNIQUE_NAMED_ROW_REQUIRED')
  await row.click(); check(await panel.getByLabel(copy.actions.target, { exact: true }).inputValue() === id, 'EXACT_SELECTED_UUID_REQUIRED')
  check(await row.getAttribute('aria-pressed') === 'true', 'SELECTED_ROW_REQUIRED')
}
async function noPrivate(page) {
  check(await page.getByText('OWNED PRIVATE ROW METADATA', { exact: true }).count() === 0
    && await page.getByText('owned-private-contact@example.invalid', { exact: true }).count() === 0, 'FOUR_FIELD_PROJECTION_REQUIRED')
  const stored = await page.evaluate(() => Object.entries(localStorage).filter(([k]) => k !== 'ildr_lang').map(([, v]) => v).join(' '))
  check(!stored.includes('OWNED') && !stored.includes('Cabarete') && !stored.includes('Santiago')
    && !stored.includes('a'.repeat(64)) && !stored.includes('b'.repeat(64)), 'NO_PRIVATE_PICKER_STORAGE_REQUIRED')
}
function freshReads(data, actor = A) {
  for (let i = 0; i < data.events.length; i++) if (data.events[i].kind === 'search' && !data.searches[data.events[i].index].held) {
    check(data.events[i - 1]?.kind === 'session' && data.events[i - 1].actor === actor
      && data.events[i + 1]?.kind === 'session' && data.events[i + 1].actor === actor, 'BEFORE_AFTER_CURRENT_SESSION_REQUIRED')
  }
}
async function late(page) {
  await page.waitForFunction(() => window.__ownedPicker.lateReads === 1)
  await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))))
}
async function geometry(page, panel, locale) {
  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 844 })
    const v = await panel.evaluate(node => { const r = node.getBoundingClientRect(), controls = [...node.querySelectorAll('button,input,select,textarea')].filter(n => n.getClientRects().length)
      return { width: innerWidth, doc: document.documentElement.scrollWidth, inside: r.left >= -1 && r.right <= innerWidth + 1 && r.top >= 0 && r.bottom <= innerHeight + 1,
        controls: controls.length, horizontal: controls.every(n => { const c = n.getBoundingClientRect(); return c.left >= r.left - 1 && c.right <= r.right + 1 && c.width > 0 }) } })
    check(v.width === width && v.doc <= width + 1 && v.inside && v.controls > 0 && v.horizontal, 'PICKER_GEOMETRY_REQUIRED'); geometries.push(locale + '_' + width)
  }
}
async function done(e, locale, name) { step('close'); await noPrivate(e.page); await e.owner.close(); closed.add(e.owner); journeys.push(locale + '_' + name) }
async function runLocale(locale) {
  const bundle = JSON.parse(await readFile(new URL('./' + locale + '.json', import.meta.url), 'utf8')), copy = bundle.internal_assistant
  advance(locale + '_search_confirm'); await control('reset'); let e = await pageFor(locale), panel = await open(e.page, copy)
  let before = await ledger(); await query(panel, copy, 'Cabarete')
  await panel.getByLabel(copy.picker.status, { exact: true }).selectOption('active')
  await observed(data => data.searches.at(-1)?.status === 'active' && data.events.at(-1)?.kind === 'session')
  await rows(panel, copy).filter({ hasText: 'OWNED Cabarete Villa' }).waitFor({ state: 'visible' })
  let data = await ledger(); check(data.searches.at(-1).q === 'Cabarete' && data.searches.at(-1).status === 'active', 'STATUS_FILTER_REQUIRED'); freshReads(data)
  await choose(panel, copy, 'OWNED Cabarete Villa', TARGET); await geometry(e.page, panel, locale)
  check((await ledger()).previews === before.previews, 'SELECTION_NEVER_PREVIEWS_REQUIRED')
  await panel.getByLabel(copy.actions.fields.title, { exact: true }).fill('OWNED PICKER CONFIRMED CHANGE')
  step('preview'); await button(panel, copy.actions.preview).click(); await panel.getByText(copy.actions.states.ready, { exact: true }).waitFor({ state: 'visible' })
  data = await ledger(); check(data.events.at(-1).kind === 'session' && data.events.some(v => v.kind === 'preview' && v.target === TARGET), 'SELECTED_PREVIEW_BINDING_REQUIRED')
  check(data.executes === before.executes && await panel.getByText(TARGET, { exact: true }).count() === 1, 'PREVIEW_NOT_EXECUTION_REQUIRED')
  step('confirm'); const phrase = await panel.locator('code').filter({ hasText: /^EDIT LISTING / }).innerText()
  check(phrase === 'EDIT LISTING ' + TARGET, 'TARGET_CONFIRMATION_REQUIRED')
  await panel.getByLabel(copy.actions.confirm_help, { exact: true }).fill(phrase); await button(panel, copy.actions.confirm).click()
  await panel.getByText(copy.actions.states.executed, { exact: true }).waitFor({ state: 'visible' }); data = await ledger()
  check(data.previews === before.previews + 1 && data.executes === before.executes + 1 && data.applied === before.applied + 1
    && data.events.some(v => v.kind === 'execute' && v.target === TARGET), 'ONE_SELECTED_CONFIRMED_EXECUTION_REQUIRED')
  await done(e, locale, 'search_confirm')

  advance(locale + '_location_browse_pages'); await control('reset'); e = await pageFor(locale); panel = await open(e.page, copy)
  await query(panel, copy, 'Santiago'); await choose(panel, copy, 'OWNED Page Two Land', PAGE2)
  step('browse'); await button(panel, copy.picker.browse).click(); await rows(panel, copy).nth(9).waitFor({ state: 'visible' })
  check(await rows(panel, copy).count() === 10 && await panel.getByLabel(copy.actions.target, { exact: true }).inputValue() === '', 'BOUNDED_BROWSE_CLEARS_SELECTION_REQUIRED')
  step('page'); await button(panel, copy.picker.next).click(); await rows(panel, copy).filter({ hasText: 'OWNED Page Two Land' }).waitFor({ state: 'visible' })
  check(await rows(panel, copy).count() === 1, 'PAGE_TWO_SLICE_REQUIRED'); await choose(panel, copy, 'OWNED Page Two Land', PAGE2)
  await button(panel, copy.picker.previous).click(); await rows(panel, copy).nth(9).waitFor({ state: 'visible' })
  data = await ledger(); check(data.searches.some(v => v.q === 'Santiago') && data.searches.some(v => v.q === '' && v.page === 2 && v.page_size === 10)
    && await panel.getByLabel(copy.actions.target, { exact: true }).inputValue() === '', 'LOCATION_PAGINATION_INVALIDATION_REQUIRED'); freshReads(data)
  await done(e, locale, 'location_browse_pages')

  advance(locale + '_manual_reference'); await control('reset'); e = await pageFor(locale); panel = await open(e.page, copy); before = await ledger()
  step('manual'); await panel.locator('summary').filter({ hasText: copy.picker.manual }).click()
  await panel.getByLabel(copy.actions.target, { exact: true }).fill(PAGE2)
  await panel.getByLabel(copy.actions.fields.title, { exact: true }).fill('OWNED MANUAL CHANGE')
  check((await ledger()).reads === before.reads && (await ledger()).previews === before.previews, 'MANUAL_REFERENCE_NO_IMPLICIT_READ_WRITE_REQUIRED')
  step('preview'); await button(panel, copy.actions.preview).click(); await panel.getByText(copy.actions.states.ready, { exact: true }).waitFor({ state: 'visible' })
  data = await ledger(); check(data.events.some(v => v.kind === 'preview' && v.target === PAGE2) && data.executes === before.executes, 'MANUAL_EXACT_PREVIEW_REQUIRED')
  await done(e, locale, 'manual_reference')

  for (const name of ['late_query', 'late_hide', 'late_workspace', 'late_identity']) {
    advance(locale + '_' + name); await control('reset'); e = await pageFor(locale); panel = await open(e.page, copy)
    step('hold'); await control('hold_search'); await e.page.evaluate(() => { window.__ownedPicker.ignoreReadAbort = true })
    await panel.getByLabel(copy.picker.search, { exact: true }).fill('older'); await panel.getByLabel(copy.picker.search, { exact: true }).press('Enter'); await held()
    step('replace')
    if (name === 'late_query') { await query(panel, copy, 'newer'); await choose(panel, copy, 'OWNED newer property', '30000000-0000-4000-8000-000000000005') }
    else if (name === 'late_hide') { await button(panel, copy.close).click(); panel = await open(e.page, copy) }
    else if (name === 'late_workspace') {
      await e.page.evaluate(() => { history.pushState({}, '', '/calculator?workspace=owner'); window.dispatchEvent(new PopStateEvent('popstate')) })
      await e.page.waitForURL(u => u.searchParams.get('workspace') === 'owner')
      check(await e.page.locator('#dashboard-workspace').inputValue() === 'Owner', 'ACTUAL_WORKSPACE_PROP_REQUIRED'); panel = await open(e.page, copy)
    } else await control('identity_swap')
    step('release'); await control('release_search'); await late(e.page); step('assert')
    check(await e.page.getByText('OWNED older private property', { exact: true }).count() === 0
      && await e.page.getByText('OWNED RETIRED OFFICE', { exact: true }).count() === 0, 'LATE_PRIVATE_ROWS_WITHHELD_REQUIRED')
    data = await ledger()
    if (name === 'late_query') { check(await panel.getByLabel(copy.actions.target, { exact: true }).inputValue() === '30000000-0000-4000-8000-000000000005', 'NEW_SELECTION_SURVIVES_OLD_READ_REQUIRED'); freshReads(data) }
    else if (name === 'late_identity') {
      await e.page.getByRole('dialog', { name: copy.title, exact: true }).waitFor({ state: 'hidden' })
      data = await ledger()
      const heldAt = data.events.findIndex(v => v.kind === 'search')
      check(data.events[heldAt - 1]?.actor === A && data.events[heldAt + 1]?.kind === 'session' && data.events[heldAt + 1].actor === B, 'ACTUAL_FINAL_IDENTITY_REFUSAL_REQUIRED')
    } else check(await panel.getByLabel(copy.picker.search, { exact: true }).inputValue() === ''
      && await panel.getByLabel(copy.actions.target, { exact: true }).inputValue() === '', 'PRIVATE_QUERY_TARGET_ERASED_REQUIRED')
    check(!data.held_search, 'NO_HELD_READ_REQUIRED'); await done(e, locale, name)
  }
}
async function run() {
  advance('fixture'); const info = await lstat('/browser-run/owned.json')
  check(info.isFile() && !info.isSymbolicLink() && info.uid === process.getuid() && !(info.mode & 0o077) && info.size <= 4096, 'PRIVATE_FIXTURE_REQUIRED')
  facts = JSON.parse(await readFile('/browser-run/owned.json', 'utf8')); check(facts.scope === 'owned-property-picker-ui' && /^[a-f0-9]{32}$/.test(facts.nonce), 'FIXED_FIXTURE_SCOPE_REQUIRED')
  browser = await chromium.launch({ headless: true })
  try {
    for (const locale of ['en', 'es']) await runLocale(locale)
    advance('final'); check(JSON.stringify(journeys) === JSON.stringify(['en', 'es'].flatMap(l => names.map(n => l + '_' + n))), 'EXACT14_PICKER_JOURNEYS_REQUIRED')
    check(geometries.length === 4 && new Set(geometries).size === 4, 'EXACT4_PICKER_GEOMETRIES_REQUIRED')
    const final = await ledger(); check(!final.held_search && !final.malformed && !final.refused && final.previews === 4 && final.executes === 2 && final.applied === 2 && final.statuses === 0 && final.logouts === 0, 'FINITE_PICKER_WRITE_COUNTS_REQUIRED')
    const observed = counters(); writeSync(1, 'PROPERTY_PICKER_UI_BROWSER_FINAL_COUNTERS ' + JSON.stringify(observed) + '\n')
    check(!pageErrors && !unexpected && blocked <= 56 && contexts.length === 14 && closed.size === 14 && browser.contexts().length === 0
      && blocked === google + font + unknown && font > 0 && !unknown && !externalWrites && !ownedWrites, 'BROWSER_ISOLATION_REQUIRED')
    await browser.close(); browser = null; clearTimeout(watchdog)
    writeSync(1, 'PROPERTY_PICKER_UI_BROWSER_RESULT ' + JSON.stringify({ status: 'PASS', locales: 2, journeys: 14, geometries: 4, closed_contexts: 14,
      current_session_before_after: true, title_location_status_browse_pages: true, selection_exact_uuid_only: true, enter_only_read: true,
      selected_preview_confirm_binding: true, manual_reference: true, ignored_abort_stale_withheld: true, hide_workspace_identity_private_clear: true,
      four_field_projection: true, previews: 4, executes: 2, applied: 2, page_errors: 0, unexpected_requests: 0,
      blocked_known_google: google, blocked_known_font_stylesheet: font, blocked_unknown_external: 0, external_provider_calls: 0, backend_auth_or_model_proof: false }) + '\n')
  } finally { clearTimeout(watchdog); if (browser) { for (const c of contexts) if (!closed.has(c)) await c.close().catch(() => {}); await browser.close() } }
}
run().catch(fail)
