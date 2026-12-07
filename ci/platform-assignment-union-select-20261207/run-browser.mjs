import { lstat, readFile } from 'node:fs/promises'
import { writeSync } from 'node:fs'
import { chromium } from 'playwright-core'
const API = 'http://127.0.0.1:8918', DASH = 'http://127.0.0.1:4175', AGENT = '40000000-0000-4000-8000-000000000004'
const FONT_URL = 'https://fonts.googleapis.com/css2?family=Fraunces:ital,opsz,wght@0,9..144,400;0,9..144,700;0,9..144,800;1,9..144,400&family=Inter:wght@400;500;600;700&display=swap'
const blockedKinds = { gsi: 0, google_fonts_stylesheet: 0, unknown: 0 }
const contexts = [], closed = new Set(), journeys = [], geometries = [], choiceProbes = []
let browser, facts, stage = 'fixture', substep = 'starting', watchdog, failed = false, unexpected = 0, blocked = 0, pageErrors = 0
class Failure extends Error {}
const check = (value, reason) => { if (!value) throw new Failure(reason) }
const SUBSTEPS = ['starting', 'page_open', 'user_list', 'network_idle', 'account_open', 'panel_region', 'select_ready', 'choose_agent', 'choose_agent_option', 'choose_agent_probe', 'choose_agent_selected', 'save_click', 'saved_current', 'history_open', 'history_read', 'signup_open', 'signup_read', 'geometry_320', 'geometry_390', 'panel_close', 'panel_detached', 'fresh_role_read', 'fresh_role_lock', 'initial_error', 'initial_recovery', 'saved_error', 'saved_recovery', 'uncertain_result', 'uncertain_resolve', 'postwrite_hold', 'logout_click', 'logout_pending', 'retired', 'late_get_release', 'late_get_frame', 'logout_release', 'context_close']
function mark(value) { check(SUBSTEPS.includes(value), 'FINITE_SUBSTEP_REQUIRED'); substep = value }
function snapshotCounts() {
  const value = { contexts_created: contexts.length, contexts_closed: closed.size, contexts_live: browser ? browser.contexts().length : 0,
    page_errors: pageErrors, unexpected_requests: unexpected, blocked_external: blocked, blocked_gsi: blockedKinds.gsi,
    blocked_google_fonts_stylesheet: blockedKinds.google_fonts_stylesheet, blocked_unknown: blockedKinds.unknown }
  check(Object.values(value).every(item => Number.isSafeInteger(item) && item >= 0 && item <= 1000000), 'FINITE_FAILURE_COUNTS_REQUIRED')
  return value
}
function finiteLedger(value) {
  return value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).sort().join() === Object.keys(EXPECTED).sort().join()
    && Object.keys(EXPECTED).every(key => typeof value[key] === typeof EXPECTED[key]
      && (typeof value[key] === 'boolean' || Number.isSafeInteger(value[key]) && value[key] >= 0 && value[key] <= 1000000))
}
function fail(error) {
  if (failed) return; failed = true; clearTimeout(watchdog)
  const failureStage = stage, failureSubstep = substep
  const reason = error instanceof Failure && /^[A-Z][A-Z0-9_]{0,70}$/.test(error.message) ? error.message : error?.name === 'TimeoutError' ? 'TIMEOUT' : 'PROCESS_ERROR'
  void (async () => {
    let counts = { available: false, values: null }, observed = { available: false, values: null }
    try { counts = { available: true, values: snapshotCounts() } } catch {}
    if (facts) { try { const value = await ledger(AbortSignal.timeout(1500)); if (finiteLedger(value)) observed = { available: true, values: value } } catch {} }
    // Finite diagnostics never contain a DOM dump, URL, body, nonce or user data.
    writeSync(1, 'PLATFORM_ASSIGNMENT_BROWSER_FAILURE_COUNTS ' + JSON.stringify(counts) + '\n')
    writeSync(1, 'PLATFORM_ASSIGNMENT_BROWSER_FAILURE_LEDGER ' + JSON.stringify(observed) + '\n')
    writeSync(1, 'PLATFORM_ASSIGNMENT_BROWSER_FAILURE ' + JSON.stringify({ stage: failureStage, substep: failureSubstep, reason }) + '\n')
    process.exit(1)
  })().catch(() => { writeSync(1, 'PLATFORM_ASSIGNMENT_BROWSER_FAILURE ' + JSON.stringify({ stage: failureStage, substep: failureSubstep, reason: 'DIAGNOSTIC_UNAVAILABLE' }) + '\n'); process.exit(1) })
}
function advance(value) { check(value === 'fixture' || value === 'final' || /^(en|es)_(readback|initial_failure|saved_failure|uncertain|held_logout)$/.test(value), 'FINITE_STAGE_REQUIRED'); stage = value; mark('starting'); clearTimeout(watchdog); watchdog = setTimeout(() => fail(new Failure('STAGE_TIMEOUT')), 60000) }
process.on('uncaughtException', fail); process.on('unhandledRejection', fail)
const button = (scope, name) => scope.getByRole('button', { name, exact: true })
async function control(action) {
  const response = await fetch(API + '/__ci/control', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Owned-Fixture': facts.nonce }, body: JSON.stringify({ action }) })
  check(response.status === 200, 'OWNED_CONTROL_REQUIRED'); return response.json()
}
async function ledger(signal) { const response = await fetch(API + '/__ci/ledger', { headers: { 'X-Owned-Fixture': facts.nonce }, signal }); check(response.status === 200, 'OWNED_LEDGER_REQUIRED'); return response.json() }
async function pageFor(locale) {
  mark('page_open')
  const owner = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, serviceWorkers: 'block', timezoneId: 'UTC' })
  contexts.push(owner); owner.setDefaultTimeout(15000); owner.setDefaultNavigationTimeout(20000)
  owner.on('page', page => page.on('pageerror', () => pageErrors++))
  owner.on('request', request => {
    const url = new URL(request.url())
    if (url.origin === API && !['GET', 'OPTIONS'].includes(request.method())
      && !(request.method() === 'POST' && url.pathname === '/auth/logout')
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
  mark('user_list'); await page.getByText('Owned Buyer A', { exact: true }).last().waitFor({ state: 'visible' }); mark('network_idle'); await page.waitForLoadState('networkidle')
  return { owner, page }
}
const EXPECTED = { reads: 36, writes: 8, write_attempts: 10, replays: 2, failures: 4, uncertain_responses: 2,
  releases: 2, logout_calls: 2, logout_releases: 2, history_reads: 4, signup_reads: 2, controls: 24, malformed: 0, refused: 0, held: false, logout_held: false }
const panel = page => page.locator('div.fixed.inset-y-0.right-0')
const current = region => region.locator(':scope > p.text-sm').first()
async function open(page, copy, ready = true) {
  mark('account_open'); await page.getByText('Owned Buyer A', { exact: true }).last().click()
  const region = page.getByRole('region', { name: copy.communications.assignment.title, exact: true })
  mark('panel_region'); await region.waitFor({ state: 'visible' })
  check(await panel(page).getByRole('region', { name: copy.admin.agent_choices.assigned_agent, exact: true }).count() === 0, 'NO_DUPLICATE_LEGACY_CONTROL_REQUIRED')
  if (ready) { mark('select_ready'); await region.locator('select:enabled').waitFor({ state: 'attached' }) }
  return region
}
async function close(page) { mark('panel_close'); await panel(page).locator('button.absolute').first().click(); mark('panel_detached'); await panel(page).waitFor({ state: 'detached' }) }
async function choose(region, copy) {
  mark('choose_agent')
  const native = region.locator('select'), control = region.getByRole('combobox')
  const nativeSelects = await native.count(), comboboxes = await control.count()
  check(nativeSelects === 1 && comboboxes === 1, 'SCOPED_SINGLE_COMBOBOX_REQUIRED')
  mark('choose_agent_option')
  await control.locator('option[value="' + AGENT + '"]').waitFor({ state: 'attached' })
  mark('choose_agent_probe')
  const observed = await control.evaluate((node, expected) => {
    const labels = Array.from(node.labels ?? [])
    const immediate = label => Array.from(label.childNodes).filter(child => child.nodeType === Node.TEXT_NODE)
      .map(child => child.textContent ?? '').join('').replace(/\s+/g, ' ').trim()
    return { wrapped_labels: labels.length, immediate_label_matches: labels.length === 1 && immediate(labels[0]) === expected.label,
      target_options: Array.from(node.options).filter(option => option.value === expected.agent).length, enabled: !node.disabled }
  }, { label: copy.communications.assignment.agent, agent: AGENT })
  const probe = { stage, exact_label_matches: await region.getByLabel(copy.communications.assignment.agent, { exact: true }).count(),
    native_selects: nativeSelects, comboboxes, ...observed }
  check(Object.keys(probe).length === 8 && [probe.exact_label_matches, probe.native_selects, probe.comboboxes, probe.wrapped_labels, probe.target_options].every(value => Number.isSafeInteger(value) && value >= 0 && value <= 1000000)
    && typeof probe.immediate_label_matches === 'boolean' && typeof probe.enabled === 'boolean', 'FINITE_CHOICE_PROBE_REQUIRED')
  writeSync(1, 'PLATFORM_ASSIGNMENT_CHOICE_PROBE ' + JSON.stringify(probe) + '\n')
  check(probe.exact_label_matches === 0 && probe.native_selects === 1 && probe.comboboxes === 1 && probe.wrapped_labels === 1
    && probe.immediate_label_matches && probe.target_options === 1 && probe.enabled, 'SCOPED_CHOICE_CONTRACT_REQUIRED')
  choiceProbes.push(stage)
  await control.selectOption(AGENT)
  mark('choose_agent_selected'); check(await control.inputValue() === AGENT, 'SELECTED_TARGET_VALUE_REQUIRED')
  mark('save_click'); await button(region, copy.communications.assignment.save).click()
}
async function done(e, locale, name) { mark('context_close'); await e.owner.close(); closed.add(e.owner); journeys.push(locale + '_' + name) }
async function waitLedger(key, value) {
  for (let i = 0; i < 60; i++) { const row = await ledger(); if (row[key] === value) return row; await new Promise(resolve => setTimeout(resolve, 50)) }
  throw new Failure('HELD_FIXTURE_STATE_REQUIRED')
}
async function geometry(page, region, locale) {
  for (const width of [320, 390]) {
    mark('geometry_' + width); await page.setViewportSize({ width, height: 844 }); await region.scrollIntoViewIfNeeded()
    const value = await region.evaluate(node => {
      const r = node.getBoundingClientRect(), controls = Array.from(node.querySelectorAll('button,select')).filter(item => item.getClientRects().length)
      return { width: innerWidth, inside: r.left >= -1 && r.right <= innerWidth + 1,
        controls: controls.length, controls_inside: controls.every(item => { const a = item.getBoundingClientRect(); return a.width > 0 && a.left >= r.left - 1 && a.right <= r.right + 1 }) }
    })
    check(value.width === width && value.inside && value.controls > 0 && value.controls_inside, 'ASSIGNMENT_GEOMETRY_REQUIRED')
    geometries.push(locale + '_' + width)
  }
}
async function localeRun(locale) {
  const copy = JSON.parse(await readFile(new URL('./' + locale + '.json', import.meta.url), 'utf8')), c = copy.communications
  advance(locale + '_readback'); await control('reset'); let e = await pageFor(locale), region = await open(e.page, copy)
  let before = await ledger(); check(before.history_reads === (locale === 'en' ? 0 : 2), 'HISTORY_LAZY_REQUIRED')
  await choose(region, copy); mark('saved_current'); await region.getByText(c.assignment.saved, { exact: true }).waitFor({ state: 'visible' })
  check(await current(region).textContent() === 'Owned Realtor' && await button(region, c.assignment.save).isDisabled(), 'AUTHORITATIVE_CURRENT_AGENT_REQUIRED')
  let after = await ledger(); check(after.writes === before.writes + 1 && after.reads === before.reads + 1, 'ONE_PUT_THEN_FRESH_READ_REQUIRED')
  mark('history_open'); await button(region, c.assignment.open_history).click()
  const history = region.getByRole('region', { name: c.assignment.history_title, exact: true })
  mark('history_read'); await history.getByText(c.assignment.no_email, { exact: true }).waitFor({ state: 'visible' })
  check(!/@|[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}/i.test(await history.innerText()), 'HISTORY_METADATA_ONLY_REQUIRED')
  mark('signup_open'); await button(panel(e.page), c.account.open).click()
  mark('signup_read'); await panel(e.page).getByRole('region', { name: c.account.title, exact: true }).getByText(c.account.untracked, { exact: true }).waitFor({ state: 'visible' })
  await geometry(e.page, region, locale); await close(e.page); region = await open(e.page, copy)
  check(await current(region).textContent() === 'Owned Realtor', 'REOPEN_CURRENT_DETAILS_REQUIRED')
  await close(e.page); await control('target_realtor'); region = await open(e.page, copy, false)
  mark('fresh_role_read'); await current(region).filter({ hasText: 'Owned Realtor' }).waitFor({ state: 'visible' })
  mark('fresh_role_lock'); check(await region.locator('select').isDisabled() && await button(region, c.assignment.save).isDisabled(), 'FRESH_INELIGIBLE_ACCOUNT_ROLE_LOCKED_REQUIRED')
  check((await ledger()).writes === after.writes, 'ROLE_CHECK_NO_MUTATION_REQUIRED'); await done(e, locale, 'readback')

  advance(locale + '_initial_failure'); await control('reset'); e = await pageFor(locale); await control('fail_next_read'); region = await open(e.page, copy, false)
  mark('initial_error'); await button(region, c.assignment.refresh_current).waitFor({ state: 'visible' })
  check(await region.locator('select').isDisabled() && await button(region, c.assignment.save).isDisabled(), 'INITIAL_READ_FAILURE_LOCKED_REQUIRED')
  before = await ledger(); mark('initial_recovery'); await button(region, c.assignment.refresh_current).click(); await region.locator('select:enabled').waitFor({ state: 'attached' })
  after = await ledger(); check(after.writes === before.writes && after.reads === before.reads + 1 && await current(region).textContent() === copy.admin.agent_choices.none, 'INITIAL_RECOVERY_GET_ONLY_REQUIRED')
  await done(e, locale, 'initial_failure')

  advance(locale + '_saved_failure'); await control('reset'); e = await pageFor(locale); region = await open(e.page, copy)
  before = await ledger(); await control('fail_after_write'); await choose(region, copy)
  mark('saved_error'); await region.getByText(c.assignment.saved_read_error, { exact: true }).waitFor({ state: 'visible' })
  check(await current(region).textContent() === c.assignment.current_unavailable && await region.locator('select').isDisabled() && await button(region, c.assignment.save).isDisabled(), 'UNVERIFIED_CURRENT_HIDDEN_AND_LOCKED_REQUIRED')
  mark('saved_recovery'); await button(region, c.assignment.refresh_current).click(); await region.getByText(c.assignment.saved, { exact: true }).waitFor({ state: 'visible' })
  after = await ledger(); check(after.writes === before.writes + 1 && after.reads === before.reads + 2 && await current(region).textContent() === 'Owned Realtor', 'CONFIRMED_RECOVERY_GET_ONLY_REQUIRED')
  await done(e, locale, 'saved_failure')

  advance(locale + '_uncertain'); await control('reset'); e = await pageFor(locale); region = await open(e.page, copy)
  before = await ledger(); await control('uncertain'); await choose(region, copy)
  mark('uncertain_result'); await region.getByText(c.assignment.change_uncertain, { exact: true }).waitFor({ state: 'visible' })
  check(await region.locator('select').isDisabled() && await button(region, c.assignment.save).isDisabled(), 'UNCERTAIN_INTENT_LOCKED_REQUIRED')
  mark('uncertain_resolve'); await button(region, c.assignment.resolve).click(); await region.getByText(c.assignment.saved, { exact: true }).waitFor({ state: 'visible' })
  after = await ledger(); check(after.writes === before.writes + 1 && after.write_attempts === before.write_attempts + 2 && after.replays === before.replays + 1 && after.reads === before.reads + 1 && await current(region).textContent() === 'Owned Realtor', 'SAME_UUID_BODY_SINGLE_EVENT_REQUIRED')
  await done(e, locale, 'uncertain')

  advance(locale + '_held_logout'); await control('reset'); e = await pageFor(locale); region = await open(e.page, copy)
  mark('history_open'); await button(region, c.assignment.open_history).click(); await region.locator('li').first().waitFor({ state: 'visible' })
  await control('hold_after_write'); await e.page.evaluate(() => { window.__ownedAssignment.ignoreAbort = true }); await choose(region, copy)
  mark('postwrite_hold'); await waitLedger('held', true); before = await ledger()
  // Native DOM click activates the existing real App logout handler under the
  // mobile detail overlay. This is not a physical hit-target/accessibility proof.
  mark('logout_click'); await e.page.locator('aside').getByRole('button', { name: copy.nav.logout, exact: true, includeHidden: true }).evaluate(node => node.click())
  mark('logout_pending'); await waitLedger('logout_held', true)
  mark('retired'); await region.getByText(copy.admin.assignment_refresh.retired, { exact: true }).waitFor({ state: 'visible' })
  check(await region.locator('button,select,li').count() === 0, 'BEFORE_LOGOUT_AWAIT_PRIVATE_ACTIONS_RETIRED_REQUIRED')
  mark('late_get_release'); await control('release'); await e.page.waitForFunction(() => window.__ownedAssignment.completedLate === 1)
  mark('late_get_frame'); await e.page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  after = await ledger(); check(after.reads === before.reads && after.writes === before.writes && await region.locator('button,select,li').count() === 0 && !(await region.innerText()).includes('Owned Realtor'), 'IGNORED_ABORT_POSTWRITE_GET_CANNOT_REVIVE_REQUIRED')
  mark('logout_release'); await control('release_logout'); await done(e, locale, 'held_logout')
}
async function run() {
  advance('fixture'); const info = await lstat('/browser-run/owned.json')
  check(info.isFile() && !info.isSymbolicLink() && info.uid === process.getuid() && (info.mode & 0o077) === 0 && info.size <= 4096, 'OWNED_FIXTURE_REQUIRED')
  facts = JSON.parse(await readFile('/browser-run/owned.json', 'utf8')); check(facts.scope === 'owned-platform-assignment-union-frontend' && /^[a-f0-9]{32}$/.test(facts.nonce), 'EXACT_FIXTURE_SCOPE_REQUIRED')
  browser = await chromium.launch({ headless: true })
  try {
    for (const locale of ['en', 'es']) await localeRun(locale)
    advance('final'); const final = await ledger()
    const counts = snapshotCounts()
    check(Object.values(counts).every(value => Number.isSafeInteger(value) && value >= 0 && value <= 1000000), 'FINITE_FINAL_COUNTS_REQUIRED')
    check(Object.keys(final).sort().join() === Object.keys(EXPECTED).sort().join() && Object.keys(final).every(key => typeof final[key] === typeof EXPECTED[key] && (typeof final[key] === 'boolean' || Number.isSafeInteger(final[key]) && final[key] >= 0 && final[key] <= 1000000)), 'FINITE_FINAL_LEDGER_REQUIRED')
    writeSync(1, 'PLATFORM_ASSIGNMENT_BROWSER_COUNTS ' + JSON.stringify(counts) + '\n')
    writeSync(1, 'PLATFORM_ASSIGNMENT_BROWSER_LEDGER ' + JSON.stringify(final) + '\n')
    check(JSON.stringify(choiceProbes) === JSON.stringify(['en', 'es'].flatMap(locale => ['readback', 'saved_failure', 'uncertain', 'held_logout'].map(name => locale + '_' + name))), 'EXACT_ORDERED_CHOICE_PROBES_REQUIRED')
    check(JSON.stringify(journeys) === JSON.stringify(['en', 'es'].flatMap(locale => ['readback', 'initial_failure', 'saved_failure', 'uncertain', 'held_logout'].map(name => locale + '_' + name))) && geometries.length === 4 && new Set(geometries).size === 4, 'EXACT_FOCUSED_JOURNEYS_REQUIRED')
    check(contexts.length === 10 && closed.size === 10 && browser.contexts().length === 0 && pageErrors === 0 && unexpected === 0 && blocked <= 40 && blockedKinds.unknown === 0 && blocked === blockedKinds.gsi + blockedKinds.google_fonts_stylesheet && Object.keys(EXPECTED).every(key => final[key] === EXPECTED[key]), 'OWNED_ISOLATED_FINAL_REQUIRED')
    await browser.close(); browser = null; clearTimeout(watchdog)
    writeSync(1, 'PLATFORM_ASSIGNMENT_BROWSER_RESULT ' + JSON.stringify({ status: 'PASS', locales: 2, journeys: 10, geometries: 4, closed_contexts: 10,
      fresh_role_and_history_checked: true, initial_and_confirmed_GET_only_recovery: true, same_UUID_body_single_event_checked: true,
      actual_App_held_logout_retirement_checked: true, ignored_abort_postwrite_GET_checked: true, late_Axios_PUT_callback_claimed: false,
      parent_list_field_dom_proof: false, synthetic_writes: 8, real_user_mutations: 0, backend_auth_or_email_proof: false,
      page_errors: 0, unexpected_requests: 0, blocked_known_google: blocked }) + '\n')
  } finally { clearTimeout(watchdog); if (browser) { for (const context of contexts) if (!closed.has(context)) await context.close().then(() => { closed.add(context) }).catch(() => {}); await browser.close(); browser = null } }
}
run().catch(fail)
