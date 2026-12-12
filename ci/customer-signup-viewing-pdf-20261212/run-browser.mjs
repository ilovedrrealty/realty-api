import { readFile, writeFile } from 'node:fs/promises'
import { writeSync } from 'node:fs'
import { chromium } from 'playwright-core'
import { inspectPdf, pdfDiagnostic } from './pdf-review.mjs'
const API = 'http://127.0.0.1:8918', WEB = 'http://127.0.0.1:4176', DASH = 'http://127.0.0.1:4175'
const ID = '18e0b859-d0d9-4e38-bbe0-448d332735b2', A = '10000000-0000-4000-8000-000000000001', B = '20000000-0000-4000-8000-000000000002'
const LEAD = '30000000-0000-4000-8000-000000000003'
const safeApiPaths = new Set(['/health','/auth/me','/auth/register','/listings','/listings/deal','/stats/platform','/site/settings',
  '/saved-homes/mine','/messaging/unread','/site/editorial','/admin/users','/admin/leads','/admin/agents','/admin/upgrade-requests',
  '/admin/activity-log','/admin/leads/tracking-summary','/listings/'+ID,'/listings/'+ID+'/view','/listings/'+ID+'/development',
  '/listings/'+ID+'/floor-plan','/bookings/unavailable/'+ID])
const safePublicPaths = new Map([
  ['https://property-photos.example.com',new Set(['/cover.jpg','/garden.jpg'])], ['https://fonts.googleapis.com',new Set(['/css2'])],
  ['https://accounts.google.com',new Set(['/gsi/client'])], ['https://code.tidio.co',new Set(['/31bscsjpyxzsm0q0fxc65bs1aba5dsf1.js'])],
  ['http://code.tidio.co',new Set(['/31bscsjpyxzsm0q0fxc65bs1aba5dsf1.js'])], ['https://open.er-api.com',new Set(['/v6/latest/USD'])],
  ['https://images.unsplash.com',new Set(['/photo-1683336474667-420dabe065b5'])], ['https://maps.google.com',new Set(['/maps'])],
  ['https://cdnjs.cloudflare.com',new Set(['/ajax/libs/twemoji/14.0.2/svg/1f1e9-1f1f4.svg','/ajax/libs/twemoji/14.0.2/svg/1f1e6-1f1f7.svg','/ajax/libs/twemoji/14.0.2/svg/1f1fa-1f1f8.svg'])],
])
const contexts = [], closed = new Set(), journeys = [], documents = [], geometries = [], faultCases = [], promptCases = []
const requestRecords = [], requestSummary = {}, requestRows = new WeakMap()
let lastOwnedPage = null, currentValidation = [], currentLabels = [], currentSensitivePlaceholders = [], currentButtons = []
let step = 'source'
let oversizeExceptionObservation = null
let stopOversizeExceptionObservation = null
let browser, facts, photo, secondPhoto, photoMode = 'healthy', heldPhoto = null, heldPhotoSettlements = 0, photoFaultRequests = 0, stage = 'source', unexpected = 0, externalWrites = 0, ownedWrites = 0, pageErrors = 0, blocked = 0, stopped = false
const check = (value, reason) => { if (!value) throw Error(reason) }
const emit = (kind, value) => writeSync(1, 'CUSTOMER_BROWSER_' + kind + ' ' + JSON.stringify(value) + '\n')
// One owned EN oversize window only. Never retain raw protocol events or error values.
async function observeOversizeExceptions(page) {
  check(!oversizeExceptionObservation, 'ONLY_ONE_OWNED_EXCEPTION_OBSERVER')
  const target = new URL(page.url())
  check(target.origin===WEB && ['/calculator','/calculator/'].includes(target.pathname) && target.searchParams.get('listing')===ID, 'OWNED_EXCEPTION_OBSERVER_TARGET')
  const evidence = { armed:false, paused_count:0, resume_attempts:0, truncated:false, mapping_truncated:false,
    command_failed:false, stop_complete:false, detached:false, events:[] }
  oversizeExceptionObservation = evidence
  const commands = new Set(['Debugger.enable','Debugger.setPauseOnExceptions','Debugger.resume','Debugger.disable'])
  const classes = new Set(['Error','TypeError','RangeError','ReferenceError','SyntaxError','URIError','EvalError','AggregateError','DOMException'])
  const scripts = new Map(), resuming = new Set()
  let session = null, timer = null, stopping = null, paused = false, pauseGeneration = 0
  async function bounded(operation, ms = 1000) {
    let expiry
    try { return await Promise.race([operation, new Promise((_, reject) => { expiry=setTimeout(() => reject(Error('OWNED_EXCEPTION_OBSERVER_COMMAND')), ms) })]) }
    finally { clearTimeout(expiry) }
  }
  async function command(method, params = {}) {
    check(commands.has(method) && session, 'OWNED_EXCEPTION_OBSERVER_COMMAND')
    return bounded(session.send(method, params))
  }
  function asset(value) {
    try {
      const url = new URL(value)
      if (url.origin !== WEB || url.username || url.password || url.search || url.hash || url.pathname.length > 240
        || !/^\/_next\/static\/chunks\/(?:[A-Za-z0-9_.()%\[\]-]+\/)*[A-Za-z0-9_.()%\[\]-]+\.js$/.test(url.pathname)
        || decodeURIComponent(url.pathname).split('/').some(part => part === '.' || part === '..')) return null
      return url.pathname
    } catch { return null }
  }
  function scriptParsed(event) {
    const path = asset(event.url)
    if (!path || typeof event.scriptId !== 'string' || event.scriptId.length > 40) return
    if (!scripts.has(event.scriptId) && scripts.size >= 512) { evidence.mapping_truncated=true; return }
    scripts.set(event.scriptId,path)
  }
  function resume() {
    const generation = pauseGeneration
    evidence.resume_attempts=Math.min(1000000,evidence.resume_attempts+1)
    const pending=command('Debugger.resume').then(() => { if (generation===pauseGeneration) paused=false })
      .catch(() => { evidence.command_failed=true }).finally(() => resuming.delete(pending))
    resuming.add(pending); return pending
  }
  function onPaused(event) {
    paused=true; pauseGeneration++
    // Resume before sanitizing, even for unknown/overflow events.
    void resume()
    try {
      evidence.paused_count=Math.min(1000000,evidence.paused_count+1)
      if (!evidence.armed || evidence.events.length >= 16) { evidence.truncated=true; return }
      const frames=[]; let unrecognized=false
      const sourceFrames=Array.isArray(event.callFrames) ? event.callFrames.slice(0,32) : []
      for (const frame of sourceFrames) {
        const path=scripts.get(frame.location?.scriptId) ?? asset(frame.url)
        const line=frame.location?.lineNumber, column=frame.location?.columnNumber
        if (!path || !Number.isInteger(line) || line<0 || line>1000000 || !Number.isInteger(column) || column<0 || column>10000000) { unrecognized=true; continue }
        if (frames.length<4) frames.push({ path, function:/^[A-Za-z_$][A-Za-z0-9_$]{0,47}$/.test(frame.functionName ?? '') ? frame.functionName : null, line, column })
      }
      const row={ index:evidence.events.length+1, reason:['exception','promiseRejection'].includes(event.reason) ? event.reason : 'other',
        class:classes.has(event.data?.className) ? event.data.className : 'unknown', uncaught:typeof event.data?.uncaught==='boolean' ? event.data.uncaught : null,
        frames, unrecognized_frame_present:unrecognized || !Array.isArray(event.callFrames) || event.callFrames.length>32 }
      if (Buffer.byteLength(JSON.stringify({ ...evidence, events:[...evidence.events,row] })) <= 12000) evidence.events.push(row)
      else evidence.truncated=true
    } catch { evidence.truncated=true }
  }
  function stop() {
    if (stopping) return stopping
    stopping=(async () => {
      clearTimeout(timer); evidence.armed=false
      if (session) {
        await command('Debugger.setPauseOnExceptions',{ state:'none' }).catch(() => { evidence.command_failed=true })
        await bounded(Promise.all([...resuming])).catch(() => { evidence.command_failed=true })
        if (paused) await resume()
        await command('Debugger.disable').catch(() => { evidence.command_failed=true })
        await bounded(session.detach()).then(() => { evidence.detached=true }).catch(() => { evidence.command_failed=true })
        session.off('Debugger.scriptParsed',scriptParsed); session.off('Debugger.paused',onPaused)
      }
      scripts.clear(); evidence.stop_complete=evidence.detached && !evidence.command_failed && !paused
      if (Buffer.byteLength(JSON.stringify(evidence)) > 12288) evidence.stop_complete=false
      if (!evidence.stop_complete) {
        await bounded(page.close(),1500).catch(() => undefined)
        if (stopOversizeExceptionObservation === stop) stopOversizeExceptionObservation=null
        throw Error('OWNED_EXCEPTION_OBSERVER_CLEANUP')
      }
      if (stopOversizeExceptionObservation === stop) stopOversizeExceptionObservation=null
    })()
    // The timer and action-finally share this promise; only the caller reports failure.
    void stopping.catch(() => undefined)
    return stopping
  }
  stopOversizeExceptionObservation=stop
  try {
    session=await bounded(page.context().newCDPSession(page))
    session.on('Debugger.scriptParsed',scriptParsed); session.on('Debugger.paused',onPaused)
    await command('Debugger.enable')
    evidence.armed=true
    timer=setTimeout(() => { void stop() },20000)
    await command('Debugger.setPauseOnExceptions',{ state:'all' })
    return stop
  } catch {
    evidence.command_failed=true
    await stop()
    throw Error('OWNED_EXCEPTION_OBSERVER_CLEANUP')
  }
}
function failure(error) {
  if (stopped) return; stopped = true
  const pdf = pdfDiagnostic(error)
  let reason = pdf?.code ?? (/^[A-Z][A-Z0-9_]{0,90}$/.test(error?.message ?? '') ? error.message : error?.name === 'TimeoutError' ? 'TIMEOUT' : 'PROCESS_ERROR')
  clearTimeout(timeout)
  void (async () => {
    try { if (stopOversizeExceptionObservation) await stopOversizeExceptionObservation() }
    catch { reason='OWNED_EXCEPTION_OBSERVER_CLEANUP' }
    let diagnostics
    try {
      diagnostics = await Promise.race([failureDiagnostics(), new Promise(resolve => setTimeout(() => resolve({ diagnostic_deadline:true }), 2500))])
    } catch { diagnostics = { diagnostic_capture_failed:true } }
    emit('FAILURE', { stage, step, reason, pdf, unexpected, externalWrites, ownedWrites, pageErrors, diagnostics })
    process.exit(1)
  })().catch(() => { emit('FAILURE', { stage, step, reason, pdf, unexpected, externalWrites, ownedWrites, pageErrors, diagnostics:{ diagnostic_capture_failed:true } }); process.exit(1) })
}
process.on('uncaughtException', failure); process.on('unhandledRejection', failure)
const timeout = setTimeout(() => failure(Error('TOTAL_BROWSER_TIMEOUT')), 390000)
async function control(action) {
  const response = await fetch(API + '/__ci/control', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Owned-Fixture': facts.nonce }, body: JSON.stringify({ action }), signal: AbortSignal.timeout(4000) })
  check(response.status === 200, 'CONTROL_FAILED'); return response.json()
}
async function ledger() {
  const response = await fetch(API + '/__ci/ledger', { headers: { 'X-Owned-Fixture': facts.nonce }, signal: AbortSignal.timeout(4000) })
  check(response.status === 200, 'LEDGER_FAILED'); return response.json()
}
function requestDescriptor(request) {
  let origin = '<redacted-unrecognized-origin>', path = '<redacted>', originClass = 'unknown_external'
  try {
    const url = new URL(request.url()), owned = [API,WEB,DASH].includes(url.origin)
    const publicSource = safePublicPaths.has(url.origin)
    if (owned || publicSource) {
      origin = url.origin; originClass = owned ? url.origin === API ? 'owned_api' : 'owned_static' : 'fixed_public_source'
      path = owned ? url.origin === API && safeApiPaths.has(url.pathname) ? url.pathname : '<redacted-owned-path>'
        : safePublicPaths.get(url.origin).has(url.pathname) ? url.pathname : '<redacted-public-path>'
    }
  } catch { /* Never expose arbitrary/private request URLs in a failure report. */ }
  return { method:request.method(), origin, path, type:request.resourceType(), status:null, error:null, origin_class:originClass }
}
function noteRequest(request) {
  const row = requestDescriptor(request), key = row.origin_class + ':' + row.method + ':' + row.type
  requestSummary[key] = (requestSummary[key] ?? 0) + 1
  if (row.origin_class !== 'owned_static') {
    if (requestRecords.length === 60) requestRecords.shift()
    requestRecords.push(row); requestRows.set(request,row)
  }
}
async function failureDiagnostics() {
  const possible = browser?.contexts().flatMap(context => context.pages()).filter(page => !page.isClosed()) ?? []
  const page = lastOwnedPage && !lastOwnedPage.isClosed() ? lastOwnedPage : possible.reverse().find(value => {
    try { return [WEB,DASH].includes(new URL(value.url()).origin) } catch { return false }
  })
  const [apiResult, domResult] = await Promise.allSettled([ledger(), page ? page.evaluate(({ allowed, validation, labels, sensitive, listingId, buttonNames }) => {
    if (!allowed.includes(location.origin)) return { refused_non_owned_page:true }
    const visible = element => { const box=element.getBoundingClientRect();return box.width>0 && box.height>0 }
    const label = element => {
      const candidate=String(element.labels?.[0]?.textContent ?? element.closest('label')?.textContent
      ?? element.parentElement?.querySelector('label')?.textContent ?? element.getAttribute('placeholder') ?? '').replace(/\s+/g,' ').slice(0,180)
      return labels.find(value => candidate===value || candidate.startsWith(value+' ') || candidate.startsWith(value+':')) ?? '<unrecognized-field-label>'
    }
    const validity = element => Object.fromEntries(['badInput','customError','patternMismatch','rangeOverflow','rangeUnderflow',
      'stepMismatch','tooLong','tooShort','typeMismatch','valid','valueMissing'].map(key => [key,!!element.validity?.[key]]))
    const fields = [...document.querySelectorAll('input:not([type="password"]):not([type="hidden"]):not([type="checkbox"]):not([type="radio"]),select,textarea')]
      .filter(element => visible(element) && !sensitive.includes(element.getAttribute('placeholder')) && !/password/i.test(element.getAttribute('autocomplete') ?? ''))
      .slice(0,20).map(element => {
        const value=String(element.value), digits=value.replace(/\D/g,''), phones=['','1','1809','5491123456789','18095550100']
        const permitted=value==='' || ['OWNED signup','OWNED viewing client','OWNED account','owned-signup@example.com','owned@example.com','synthetic@example.com'].includes(value)
          || element.type==='tel' && phones.includes(digits)
          || element.type==='number' && ['0','3','5','10','80','500','1000','1500','5000','10000','100000','110000'].includes(value)
        return { type:element.type ?? element.tagName.toLowerCase(), label:label(element),
        required:!!element.required, disabled:!!element.disabled, will_validate:!!element.willValidate, validity:validity(element),
        native_validation_present:!!element.validationMessage, value:permitted ? element.type==='tel' ? digits ? '+'+digits : '' : value.slice(0,100) : '<redacted>',
        value_shape:{ nonempty:value.length>0, phone_digits:element.type==='tel' ? digits.length : null } }
      })
    const checkboxes = [...document.querySelectorAll('input[type="checkbox"]')].filter(visible).slice(0,12)
      .map(element => ({ label:label(element), checked:element.checked, required:element.required, disabled:element.disabled, validity:validity(element) }))
    const alerts = [...document.querySelectorAll('[role="alert"],[role="status"],p')].filter(visible)
      .filter(element => element.matches('[role="alert"],[role="status"]') || validation.includes(element.textContent?.trim()))
      .slice(0,16).map(element => {
        const text=String(element.textContent ?? '').replace(/\s+/g,' ').trim(), known=validation.find(value => text===value)
        return { role:element.getAttribute('role') ?? 'known_form_validation', known_text:known ?? null, unrecognized_visible_message:!known }
      })
    const knownPages=['/signup/','/verify/','/detail/','/calculator/','/listing/'+listingId+'/', '/users','/leads','/users/','/leads/','/__ci/pdf-reader/']
    const normalize = value => String(value ?? '').replace(/\s+/g,' ').trim()
    const knownName = value => buttonNames.find(name => normalize(value)===normalize(name)) ?? null
    const buttons = [...document.querySelectorAll('button')].filter(visible).map(element => ({
      known_name:knownName(element.getAttribute('aria-label') || element.textContent), disabled:element.disabled,
      type:['button','submit','reset'].includes(element.type) ? element.type : 'other',
    })).filter(value => value.known_name !== null).slice(0,20)
    const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(visible).slice(0,6).map(element => ({
      known_name:knownName(element.getAttribute('aria-label') || document.getElementById(element.getAttribute('aria-labelledby') ?? '')?.textContent),
      modal:element.getAttribute('aria-modal')==='true',
    }))
    return { origin:location.origin, path:knownPages.includes(location.pathname) ? location.pathname : '<redacted-owned-path>',
      ready_state:['loading','interactive','complete'].includes(document.readyState) ? document.readyState : 'other',
      has_focus:document.hasFocus(), visibility:['visible','hidden'].includes(document.visibilityState) ? document.visibilityState : 'other',
      buttons, dialogs, lifecycle:(window.__ownedLifecycleObservations ?? []).slice(-40), fields, checkboxes, alerts }
  }, { allowed:[WEB,DASH], validation:currentValidation, labels:currentLabels, sensitive:currentSensitivePlaceholders, listingId:ID, buttonNames:currentButtons }) : Promise.resolve({ owned_page_unavailable:true })])
  const data = apiResult.status === 'fulfilled' ? apiResult.value : null
  const fixture = data ? { reads:data.reads, views:data.views, controls:data.controls, malformed:data.malformed, refused:data.refused,
    validation_rejections:data.validation_rejections, registrations_count:data.registrations.length, posts_count:data.posts.length,
    receipts:data.receipts, held:data.held, api_status_counts:data.api_status_counts, last_api_requests:data.last_api_requests.slice(-30) }
    : { fixture_ledger_unavailable:true }
  const diagnostics = { fixture, dom:domResult.status === 'fulfilled' ? domResult.value : { owned_dom_unavailable:true },
    request_summary:requestSummary, last_requests:requestRecords.slice(-60), no_headers_cookies_or_passwords:true,
    ...(oversizeExceptionObservation ? { oversize_exception_observer:oversizeExceptionObservation } : {}) }
  check(Buffer.byteLength(JSON.stringify(diagnostics)) <= 64 * 1024, 'BOUNDED_SYNTHETIC_DIAGNOSTIC_REQUIRED')
  return diagnostics
}
async function observe(predicate) {
  for (let attempt = 0; attempt < 80; attempt++) { const value = await ledger(); if (predicate(value)) return value; await new Promise(resolve => setTimeout(resolve, 50)) }
  throw Error('BOUNDED_LEDGER_OBSERVATION_FAILED')
}
async function geometry(page, label, selector) {
  const value = await page.locator(selector).evaluate(element => {
    const rect = element.getBoundingClientRect()
    return { width: innerWidth, left: rect.left, right: rect.right, scroll: document.documentElement.scrollWidth,
      controls: [...element.querySelectorAll('input,select,button')].filter(item => item.getBoundingClientRect().width > 0).every(item => {
        const box = item.getBoundingClientRect(); return box.left >= -1 && box.right <= innerWidth + 1
      }) }
  })
  check(value.width === 390 && value.left >= -1 && value.right <= 391 && value.scroll <= 391 && value.controls, 'MOBILE_HORIZONTAL_GEOMETRY')
  geometries.push(label)
}
async function create(locale) {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true,
    timezoneId: 'UTC', acceptDownloads: true, serviceWorkers: 'block' })
  contexts.push(context); context.setDefaultTimeout(12000); context.setDefaultNavigationTimeout(18000)
  context.on('page', page => {
    page.on('pageerror', () => pageErrors++)
    page.on('domcontentloaded', () => { try { if ([WEB,DASH].includes(new URL(page.url()).origin)) lastOwnedPage=page } catch {} })
  })
  context.on('request', noteRequest)
  context.on('response', response => { const row=requestRows.get(response.request());if(row) row.status=response.status() })
  context.on('requestfailed', request => {
    const row=requestRows.get(request), code=String(request.failure()?.errorText ?? '')
    if(row) row.error=/^(?:net::)?[A-Z][A-Z0-9_]{0,70}$/.test(code) ? code : 'REQUEST_FAILED'
  })
  await context.addInitScript(({ locale, buttonNames }) => {
    if (!['http://127.0.0.1:4176', 'http://127.0.0.1:4175'].includes(location.origin)) return
    localStorage.setItem('ildr_lang', locale)
    // Observation only: fixed public labels, no field values, paths, identifiers or credentials.
    const breadcrumbs = []
    Object.defineProperty(window, '__ownedLifecycleObservations', { value:breadcrumbs })
    const normalize = value => String(value ?? '').replace(/\s+/g,' ').trim()
    const knownName = value => buttonNames.find(name => normalize(value)===normalize(name)) ?? null
    const visible = element => { const box=element.getBoundingClientRect();return box.width>0 && box.height>0 }
    const record = event => {
      if (!['http://127.0.0.1:4176','http://127.0.0.1:4175'].includes(location.origin)) return
      const target = event.target, element = target instanceof Element ? target : null, button = element?.closest('button')
      const targetKind = target===window ? 'window' : target===document ? 'document'
        : element && ['BUTTON','INPUT','SELECT','TEXTAREA','A'].includes(element.tagName) ? element.tagName.toLowerCase() : 'other'
      const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(visible).slice(0,4).map(dialog =>
        knownName(dialog.getAttribute('aria-label') || document.getElementById(dialog.getAttribute('aria-labelledby') ?? '')?.textContent))
      if (breadcrumbs.length===40) breadcrumbs.shift()
      breadcrumbs.push({ event:event.type, target_kind:targetKind, trusted:event.isTrusted,
        button_name:button ? knownName(button.getAttribute('aria-label') || button.textContent) : null,
        ready_state:['loading','interactive','complete'].includes(document.readyState) ? document.readyState : 'other',
        has_focus:document.hasFocus(), visible_dialog_names:dialogs })
    }
    for (const event of ['focus','pageshow','DOMContentLoaded','load','click','ildr:auth-changed']) window.addEventListener(event,record,true)
    const original = window.createImageBitmap.bind(window), counter = { decodes: 0 }
    Object.defineProperty(window, '__ownedPhotoDecode', { value: counter })
    window.createImageBitmap = (...args) => { counter.decodes++; return original(...args) }
  }, { locale, buttonNames:currentButtons })
  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url()), method = request.method()
    if (url.origin === 'https://property-photos.example.com' && ['/cover.jpg','/garden.jpg'].includes(url.pathname) && method === 'GET' && !url.search) {
      const image = url.pathname === '/cover.jpg' ? photo : secondPhoto
      if (request.resourceType() === 'fetch' && photoMode !== 'healthy') {
        photoFaultRequests++
        if (photoMode === 'hold') {
          check(!heldPhoto, 'ONLY_ONE_HELD_PUBLIC_PHOTO')
          await new Promise(resolve => { heldPhoto = { resolve } })
          await route.abort('aborted').catch(() => undefined); heldPhotoSettlements++; return
        }
        const body = photoMode === 'oversize' ? Buffer.alloc(8 * 1024 * 1024 + 1) : image
        if (photoMode === 'oversize') image.copy(body)
        await route.fulfill({ status: 200, contentType: 'image/jpeg', headers: photoMode === 'oversize'
          ? { 'Access-Control-Allow-Origin': '*', 'Content-Length': String(8 * 1024 * 1024 + 1) } : { 'access-control-allow-origin': 'https://cors-denied.example.invalid' }, body }); return
      }
      await route.fulfill({ status: 200, contentType: 'image/jpeg', headers: { 'Access-Control-Allow-Origin': '*' }, body: image }); return
    }
    if (![API, WEB, DASH].includes(url.origin)) {
      if (method !== 'GET') { externalWrites++; unexpected++ }
      const known = (url.origin === 'https://fonts.googleapis.com' && url.pathname === '/css2')
        || (url.origin === 'https://accounts.google.com' && url.pathname === '/gsi/client')
        || (['https://code.tidio.co','http://code.tidio.co'].includes(url.origin) && url.pathname === '/31bscsjpyxzsm0q0fxc65bs1aba5dsf1.js' && !url.search && !url.hash)
        || (url.origin === 'https://cdnjs.cloudflare.com' && ['/ajax/libs/twemoji/14.0.2/svg/1f1e9-1f1f4.svg',
          '/ajax/libs/twemoji/14.0.2/svg/1f1e6-1f1f7.svg','/ajax/libs/twemoji/14.0.2/svg/1f1fa-1f1f8.svg'].includes(url.pathname) && !url.search && !url.hash)
        || (url.origin === 'https://open.er-api.com' && url.pathname === '/v6/latest/USD')
        || (url.origin === 'https://images.unsplash.com' && url.pathname === '/photo-1683336474667-420dabe065b5')
        || (url.origin === 'https://maps.google.com' && url.pathname === '/maps'
          && url.searchParams.get('q') === 'Cabarete, Puerto Plata, Dominican Republic'
          && url.searchParams.get('output') === 'embed' && [...url.searchParams.keys()].sort().join(',') === 'output,q' && !url.hash)
      if (!known) unexpected++
      blocked++; await route.abort('blockedbyclient'); return
    }
    if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
      const allowed = url.origin === API && method === 'POST' && ['/leads/viewing-request', '/auth/register', '/listings/' + ID + '/view'].includes(url.pathname)
      if (!allowed) { unexpected++; ownedWrites++; await route.abort('blockedbyclient'); return }
    }
    await route.continue()
  })
  return context
}
async function close(context) { await context.close(); closed.add(context) }
async function listing(context, locale, path = '/detail/?id=' + ID) {
  step = 'listing_new_page'; const page = await context.newPage()
  step = 'listing_navigate'; await page.goto(WEB + path, { waitUntil: 'domcontentloaded' })
  step = 'listing_wait_viewing_button'; await page.getByRole('button', { name: locale.viewing_request.open, exact: true }).waitFor({ state: 'visible' })
  step = 'listing_selected_property'; check(await page.getByRole('heading', { level:1, name:'Owned Cabarete Villa', exact:true }).isVisible(), 'SELECTED_PROPERTY_VISIBLE')
  return page
}
async function enterPhone(field, number) {
  check(/^\+[0-9]{1,15}$/.test(number), 'FINITE_SYNTHETIC_PHONE_INPUT')
  await field.focus()
  await field.press('ControlOrMeta+A')
  await field.pressSequentially(number, { delay: 5 })
  let retained = false
  for (let attempt = 0; attempt < 40; attempt++) {
    if ((await field.inputValue()).replace(/\D/g, '') === number.slice(1)) { retained = true; break }
    await new Promise(resolve => setTimeout(resolve, 50))
  }
  check(retained, 'COMPLETE_TYPED_PHONE_RETAINED')
}
async function fillGuest(dialog, copy, phone) {
  step = 'fill_guest_name'; await dialog.getByLabel(copy.name, { exact: true }).fill('OWNED viewing client')
  step = 'fill_guest_email'; await dialog.getByLabel(copy.email, { exact: true }).fill('owned@example.com')
  if (phone) { step = 'fill_guest_phone'; await enterPhone(dialog.locator('input[type="tel"]'), phone) }
  step = 'fill_guest_consent'; await dialog.getByRole('checkbox').check()
}
async function realPromptWindow() {
  const started = Date.now()
  await new Promise(resolve => setTimeout(resolve, 9000))
  const elapsed = Date.now() - started
  check(Number.isInteger(elapsed) && elapsed >= 9000 && elapsed < 390000, 'REAL_ORIGINAL_PROMPT_TIMER_WINDOW')
  return elapsed
}
async function noPromptDismissal(page) {
  check(await page.evaluate(() => sessionStorage.getItem('lead_modal_dismissed') === null), 'NO_PRESEEDED_PROMPT_DISMISSAL')
}
async function promptNoContactPost() {
  const state = await ledger()
  check(state.posts.length === 0 && state.registrations.length === 0, 'PROMPT_CASE_NEVER_POSTS_CONTACT')
}
async function guestPromptProof(page, dialog, locale, copy) {
  step = 'guest_prompt_original_timer'; await noPromptDismissal(page)
  const phone = await dialog.locator('input[type="tel"]').inputValue(), elapsed = await realPromptWindow()
  check(await page.getByRole('dialog').count() === 1 && await dialog.isVisible()
    && await page.getByRole('dialog', { name:copy.lead_capture.heading, exact:true }).count() === 0, 'VIEWING_REMAINS_ONLY_MODAL_AFTER_ORIGINAL_TIMER')
  check(await dialog.getByLabel(copy.viewing_request.name, { exact:true }).inputValue() === 'OWNED viewing client'
    && await dialog.getByLabel(copy.viewing_request.email, { exact:true }).inputValue() === 'owned@example.com'
    && await dialog.locator('input[type="tel"]').inputValue() === phone && await dialog.getByRole('checkbox').isChecked(), 'VIEWING_DETAILS_AND_CONSENT_SURVIVE_PROMPT_TIMER')
  await promptNoContactPost()
  promptCases.push({ case:locale+'_guest_modal_engagement', elapsed_ms:elapsed, state_proved:true, no_contact_post:true })
}
async function analysisPromptProof(page, locale, copy) {
  step = 'analysis_prompt_numeric_focus'; await noPromptDismissal(page)
  await page.locator('#property-deal-purchasePrice').focus()
  check(await page.evaluate(() => document.activeElement?.id === 'property-deal-purchasePrice'
    && document.activeElement.closest('form') === null), 'REAL_NUMERIC_ENGAGEMENT_OUTSIDE_FORM')
  step = 'analysis_prompt_blur_to_export'; await page.getByTestId('property-analysis-pdf-basic').focus()
  check(await page.evaluate(() => document.activeElement?.getAttribute('data-testid') === 'property-analysis-pdf-basic'
    && document.activeElement.closest('form,input,select,textarea,[role="dialog"][aria-modal="true"]') === null), 'NUMERIC_ENGAGEMENT_BLURRED_TO_NONFORM_EXPORT')
  step = 'analysis_prompt_original_timer'; const elapsed = await realPromptWindow()
  check(await page.getByRole('dialog').count() === 0 && await page.getByRole('dialog', { name:copy.lead_capture.heading, exact:true }).count() === 0, 'REMEMBERED_NUMERIC_ENGAGEMENT_SUPPRESSES_ONLY_AUTOMATIC_PROMPT')
  check(await page.locator('#property-deal-purchasePrice').inputValue() === '100000'
    && await page.locator('#property-deal-monthlyRent').inputValue() === '1000', 'ANALYSIS_IMPORTED_VALUES_SURVIVE_PROMPT_TIMER')
  await promptNoContactPost()
  promptCases.push({ case:locale+'_analysis_engagement', elapsed_ms:elapsed, state_proved:true, no_contact_post:true })
}
async function idlePromptProof(locale, copy) {
  stage = locale+'_idle_prompt'; step = 'idle_prompt_reset'; await control('reset')
  const context = await create(locale), page = await listing(context, copy)
  await noPromptDismissal(page)
  check(await page.evaluate(() => !(document.activeElement instanceof Element)
    || document.activeElement.closest('form,input,select,textarea,[role="dialog"][aria-modal="true"]') === null), 'IDLE_CONTEXT_HAS_NO_FORM_OR_CONTROL_ENGAGEMENT')
  step = 'idle_prompt_original_timer'; const elapsed = await realPromptWindow()
  const dialog = page.getByRole('dialog', { name:copy.lead_capture.heading, exact:true })
  check(await dialog.count() === 1 && await dialog.isVisible() && await page.getByRole('dialog').count() === 1, 'ORIGINAL_IDLE_AUTOMATIC_PROMPT_STILL_OPENS')
  step = 'idle_prompt_manual_close'; await dialog.getByRole('button', { name:copy.lead_capture.close, exact:true }).click()
  check(await page.getByRole('dialog').count() === 0
    && await page.evaluate(() => sessionStorage.getItem('lead_modal_dismissed') === '1'), 'IDLE_PROMPT_MANUAL_CLOSE_PRESERVES_ORIGINAL_DISMISSAL')
  await promptNoContactPost()
  promptCases.push({ case:locale+'_idle_prompt', elapsed_ms:elapsed, state_proved:true, no_contact_post:true })
  await close(context)
}
async function opaque(page) {
  const rows = await page.evaluate(() => Object.entries(sessionStorage).filter(([key]) => key.startsWith('ildr:viewing-request:v1:')))
  check(rows.length > 0, 'OPAQUE_REQUEST_CONTINUITY')
  for (const [, text] of rows) {
    const value = JSON.parse(text)
    check(Object.keys(value).every(key => ['version', 'request_id', 'digest', 'receipt'].includes(key)), 'OPAQUE_FIELDS_ONLY')
    check(!/OWNED|owned@|\+18095550100|\+5491123456789|contact_source|note/.test(text), 'NO_CONTACT_IN_SESSION_STORAGE')
  }
  return rows
}
async function download(page, context, locale, copy, scope, kind, action) {
  const pending = page.waitForEvent('download', { timeout: 25000 }); await action()
  const file = await pending
  check(file.suggestedFilename() === `ilovedrrealty-${ID}-${kind}-${locale}.pdf`, 'NATIVE_PDF_DOWNLOAD_NAME')
  const filename = `${locale}-${scope}-${kind}.pdf`
  await file.saveAs('/synthetic-evidence/' + filename)
  documents.push(await inspectPdf(context, filename, { kind, locale, scope, id: ID, canonical: 'https://ilovedrrealty.com/listing/' + ID + '/',
    title: 'OWNED Cabarete Villa', kindLabel: copy.pdf[kind], factsLabel: copy.facts, assumptionsLabel: copy.assumptions,
    missingLabel: copy.missing_title, cashFlowLabel: copy.metrics.annualCashFlow }))
}
async function photoFaults(page, context, locale, copy) {
  for (const mode of ['cors', 'oversize']) {
    step = 'analysis_photo_fault_' + mode
    check(photoMode === 'healthy' && !heldPhoto, 'PHOTO_FAULT_STARTS_IDLE')
    const before = await page.evaluate(() => window.__ownedPhotoDecode.decodes), priorRequests = photoFaultRequests
    photoMode = mode
    const stopObservation = locale==='en' && mode==='oversize' ? await observeOversizeExceptions(page) : null
    let download
    try {
      const pending = page.waitForEvent('download', { timeout: 20000 }); await page.getByTestId('property-analysis-pdf-basic').click()
      download = await pending
    } finally { if (stopObservation) await stopObservation() }
    const path = await download.path()
    check(path && photoFaultRequests > priorRequests && await page.evaluate(() => window.__ownedPhotoDecode.decodes) === before, 'PHOTO_FAULT_REFUSED_BEFORE_PLATFORM_DECODE')
    const proof = await inspectPdf(context, `${locale}-partial-basic.pdf`, { kind:'basic', locale, scope:'partial', id:ID,
      canonical:'https://ilovedrrealty.com/listing/' + ID + '/', title:'OWNED Cabarete Villa', kindLabel:copy.pdf.basic,
      factsLabel:copy.facts, photoFault:true, unavailablePhotoLabel:copy.pdf.photo_unavailable, unavailableCountLabel:copy.pdf.unavailable_photos },
      { inputPath:path, retain:false })
    check(proof.image_operators === 0 && !proof.retained_for_review, 'FAULT_PDF_EXPLICIT_PLACEHOLDER_NOT_REVIEW_ARTIFACT')
    photoMode = 'healthy'; faultCases.push(locale + '_photo_' + mode)
  }
}
async function cancellation(page, locale, copy) {
  let downloads = 0; const listener = () => downloads++
  page.on('download', listener)
  for (const kind of ['cancel', 'unmount']) {
    check(!heldPhoto && photoMode === 'healthy', 'PHOTO_CANCEL_STARTS_IDLE'); photoMode = 'hold'
    const beforeSettlements = heldPhotoSettlements
    await page.getByTestId('property-analysis-pdf-basic').click()
    for (let attempt=0; !heldPhoto && attempt<80; attempt++) await new Promise(resolve => setTimeout(resolve,50))
    check(heldPhoto, 'ACTUAL_PUBLIC_PHOTO_FETCH_HELD')
    if (kind === 'cancel') await page.getByRole('button', { name:copy.property_deal.cancel, exact:true }).click()
    else await page.goto(WEB + '/detail/?id=' + ID, { waitUntil:'domcontentloaded' })
    const held = heldPhoto; heldPhoto = null; photoMode = 'healthy'; held.resolve()
    for (let attempt=0; heldPhotoSettlements === beforeSettlements && attempt<80; attempt++) await new Promise(resolve => setTimeout(resolve,50))
    check(heldPhotoSettlements === beforeSettlements + 1, 'ACTUAL_HELD_PHOTO_ROUTE_SETTLED')
    if (kind === 'cancel') await page.getByRole('button', { name:copy.property_deal.pdf.basic, exact:true }).waitFor()
    else await page.getByRole('button', { name:copy.viewing_request.open, exact:true }).waitFor()
    await page.waitForLoadState('networkidle')
    check(downloads === 0, 'CANCELED_OR_UNMOUNTED_PHOTO_EXPORT_NEVER_DOWNLOADS')
    faultCases.push(locale + '_pdf_' + kind)
  }
  page.off('download',listener)
  await page.goto(WEB + '/calculator/?listing=' + ID, { waitUntil:'domcontentloaded' }); await page.getByTestId('property-deal-analysis').waitFor()
}
async function signup(locale, copy) {
  stage = locale + '_signup'; await control('reset')
  const context = await create(locale), page = await context.newPage(), fields = copy.auth.signup
  await page.goto(WEB + '/signup/', { waitUntil: 'domcontentloaded' })
  const choices = page.getByRole('group', { name: fields.types.title, exact: true })
  await choices.waitFor(); check(await choices.getByRole('checkbox').count() === 8 && await choices.getByRole('checkbox', { checked: true }).count() === 0, 'EXPLICIT_EMPTY_SIGNUP_SELECTION')
  await page.getByRole('button', { name: fields.form.submit, exact: true }).click()
  await page.getByRole('alert').filter({ hasText: fields.types.required }).waitFor()
  check((await ledger()).registrations.length === 0, 'EMPTY_SIGNUP_NEVER_POSTED')
  await choices.getByRole('checkbox', { name: fields.types.options.seller, exact: true }).check()
  await choices.getByRole('checkbox', { name: fields.types.options.professional, exact: true }).check()
  await page.getByPlaceholder('Maria Rodríguez', { exact: true }).fill('OWNED signup')
  await enterPhone(page.locator('input[type="tel"]'), '+5491123456789')
  await page.getByPlaceholder('you@email.com', { exact: true }).fill('owned-signup@example.com')
  const passwords = page.locator('input[type="password"]'); check(await passwords.count() === 2, 'TWO_PASSWORD_FIELDS')
  await passwords.nth(0).fill('Owned-Test-123!'); await passwords.nth(1).fill('Owned-Test-123!')
  await page.getByRole('checkbox').last().check()
  await geometry(page, locale + '_signup', 'fieldset')
  await page.getByRole('button', { name: fields.form.submit, exact: true }).click()
  const state = await observe(value => value.registrations.length === 1)
  check(state.registrations[0].signup_interests.join(',') === 'seller,professional' && state.registrations[0].phone === '+5491123456789', 'CHOICES_AND_COMPLETE_ARGENTINA_PHONE')
  journeys.push(stage); await close(context)
}
async function guest(locale, copy) {
  stage = locale + '_guest_uncertain_reload'; step = 'guest_reset'; await control('reset')
  step = 'guest_create_context'; const context = await create(locale)
  step = 'guest_open_property'; const page = await listing(context, copy), labels = copy.viewing_request
  let loseAck = true
  step = 'guest_install_ack_route'; await context.route(API + '/leads/viewing-request', async route => {
    if (loseAck) { loseAck = false; await route.fetch(); await route.abort('connectionfailed') }
    else await route.continue()
  })
  step = 'guest_open_initial_dialog'; await page.getByRole('button', { name: labels.open, exact: true }).click()
  let dialog = page.getByRole('dialog', { name: labels.open, exact: true })
  step = 'guest_selected_property'; check(await dialog.getByText('OWNED Cabarete Villa', { exact: true }).count() === 1, 'DIALOG_SELECTED_PROPERTY')
  step = 'guest_fill_initial'; await fillGuest(dialog, labels)
  await guestPromptProof(page, dialog, locale, copy)
  step = 'guest_enter_partial_phone'; await enterPhone(dialog.locator('input[type="tel"]'), '+1809')
  step = 'guest_submit_partial_phone'; await dialog.getByRole('button', { name: labels.send, exact: true }).click()
  step = 'guest_wait_partial_invalid'; await dialog.getByRole('status').filter({ hasText: labels.states.invalid }).waitFor()
  step = 'guest_check_partial_ledger'; check((await ledger()).posts.length === 0, 'PARTIAL_PHONE_NEVER_POSTED')
  step = 'guest_enter_prefix_only'; await enterPhone(dialog.locator('input[type="tel"]'), '+1')
  step = 'guest_dialog_geometry'; await geometry(page, locale + '_viewing_dialog', '[role="dialog"]')
  step = 'guest_submit_email_only'; await dialog.getByRole('button', { name: labels.send, exact: true }).click()
  step = 'guest_wait_unknown_ack'; await dialog.getByRole('status').filter({ hasText: labels.states.unknown }).waitFor()
  step = 'guest_read_first_post'; const first = (await ledger()).posts[0]
  check(first && !('phone' in first) && !('preferred_at' in first) && first.tracking.page_path === '/listing/' + ID + '/', 'EMAIL_ONLY_PREFIX_OPTIONAL_CANONICAL_TRACKING')
  step = 'guest_check_opaque_before_reload'; await opaque(page)
  step = 'guest_reload'; await page.reload({ waitUntil: 'domcontentloaded' })
  step = 'guest_open_reloaded_dialog'; await page.getByRole('button', { name: labels.open, exact: true }).click()
  dialog = page.getByRole('dialog', { name: labels.open, exact: true })
  step = 'guest_reloaded_name_empty'; check(await dialog.getByLabel(labels.name, { exact: true }).inputValue() === '', 'RELOAD_DOES_NOT_STORE_PII')
  step = 'guest_fill_reloaded'; await fillGuest(dialog, labels)
  step = 'guest_resubmit_same_intent'; await dialog.getByRole('button', { name: labels.send, exact: true }).click()
  step = 'guest_wait_reloaded_receipt'; await page.getByRole('button', { name: labels.received, exact: true }).waitFor()
  step = 'guest_observe_two_posts'; const state = await observe(value => value.posts.length === 2)
  check(state.posts[1].submission_id === first.submission_id && state.receipts === 1, 'RELOAD_SAME_UUID_ONE_RECEIPT')
  step = 'guest_check_opaque_after_reload'; await opaque(page)
  journeys.push(stage); step = 'guest_close_context'; await close(context)
}
async function profile(locale, copy) {
  stage = locale + '_profile_held_identity'; await control('reset'); await control('profile_a')
  const context = await create(locale), page = await context.newPage(), labels = copy.viewing_request
  await page.goto(WEB + '/listing/' + ID + '/', { waitUntil: 'domcontentloaded' })
  await page.getByText(labels.profile_consent, { exact: true }).waitFor()
  await control('hold'); await page.getByRole('button', { name: labels.profile_send, exact: true }).click()
  const pending = await observe(value => value.held && value.posts.length === 1)
  check(pending.posts[0].profile_user_id === A && !['name','email','phone'].some(key => key in pending.posts[0]), 'SERVER_DERIVED_PROFILE_CONTACT_PAYLOAD')
  await control('profile_b')
  await page.evaluate(() => { dispatchEvent(new Event('ildr:auth-changed')); dispatchEvent(new Event('focus')); dispatchEvent(new Event('pageshow')) })
  check((await ledger()).posts.length === 1, 'NO_SECOND_WRITE_WHILE_FIRST_UNKNOWN')
  await control('release')
  await page.getByRole('button', { name: labels.profile_send, exact: true }).waitFor({ state: 'visible' })
  check(await page.getByRole('button', { name: labels.received, exact: true }).count() === 0, 'OLD_ACTOR_RECEIPT_NOT_SHOWN_FOR_NEW_ACTOR')
  await page.getByRole('button', { name: labels.profile_send, exact: true }).click()
  await page.getByRole('button', { name: labels.received, exact: true }).waitFor()
  const state = await observe(value => value.posts.length === 2)
  check(state.posts[1].profile_user_id === B && state.posts[1].submission_id !== state.posts[0].submission_id && state.receipts === 2, 'NEW_ACTOR_SEPARATE_UUID')
  await opaque(page); journeys.push(stage); await close(context)
}
async function timeCorrection(locale, copy) {
  stage = locale + '_guest_time_correction'; await control('reset')
  const context = await create(locale), page = await listing(context, copy), labels = copy.viewing_request
  await page.getByRole('button', { name: labels.open, exact: true }).click()
  const dialog = page.getByRole('dialog', { name: labels.open, exact: true })
  await dialog.getByLabel(labels.name, { exact: true }).fill('OWNED viewing client')
  await enterPhone(dialog.locator('input[type="tel"]'), '+5491123456789'); await dialog.getByRole('checkbox').check()
  await dialog.locator('input[type="datetime-local"]').fill('2020-01-02T14:00')
  await dialog.getByRole('button', { name: labels.send, exact: true }).click()
  await dialog.getByRole('status').filter({ hasText: labels.states.invalid }).waitFor()
  const rejected = await ledger()
  check(rejected.validation_rejections === 1 && rejected.posts.length === 0 && rejected.receipts === 0, 'PROVEN_PRESTORAGE_PAST_TIME_REJECTION')
  check(await page.evaluate(id => sessionStorage.getItem('ildr:viewing-request:v1:guest:' + id) === null, ID), 'PROVEN_PRESTORAGE_REJECTION_RELEASES_ONLY_INVALID_DRAFT')
  const future = new Date(Date.now() + 3 * 86400000).toISOString().slice(0,10) + 'T14:00'
  await dialog.locator('input[type="datetime-local"]').fill(future)
  await dialog.getByRole('button', { name: labels.send, exact: true }).click()
  await page.getByRole('button', { name: labels.received, exact: true }).waitFor()
  const saved = await ledger()
  check(saved.posts.length === 1 && saved.receipts === 1 && saved.posts[0].phone === '+5491123456789'
    && saved.posts[0].submission_id !== rejected.rejected_ids[0]
    && !('email' in saved.posts[0]) && saved.posts[0].preferred_at.endsWith('-04:00'), 'CORRECTED_TIME_PHONE_ONLY_ONE_DURABLE_INTENT')
  await opaque(page); journeys.push(stage); await close(context)
}
async function analysis(locale, copy) {
  stage = locale + '_property_pdf_analysis'; await control('reset')
  const context = await create(locale), page = await listing(context, copy), deal = copy.property_deal
  for (const kind of ['basic','detailed']) {
    await page.getByTestId('property-pdf-format').selectOption(kind)
    await download(page, context, locale, deal, 'listing', kind, () => page.getByTestId('property-pdf-download').click())
  }
  const analyze = page.getByRole('button', { name:copy.property_detail.sidebar.analyze, exact:true })
  check(await analyze.count() === 1, 'EXACT_PROPERTY_ANALYZE_CONTROL'); await analyze.click()
  const main = page.getByTestId('property-deal-analysis'); await main.waitFor()
  check(await main.getAttribute('data-listing-id') === ID && new URL(page.url()).searchParams.get('listing') === ID, 'EXACT_PROPERTY_ANALYSIS_CONTEXT')
  check(await page.locator('#property-deal-purchasePrice').inputValue() === '100000' && await page.locator('#property-deal-monthlyRent').inputValue() === '1000', 'CURRENT_PROPERTY_PREFILL')
  check(await page.locator('#property-deal-annualInsurance').inputValue() === '' && await page.getByTestId('property-deal-results').count() === 0, 'NO_GENERIC_DEFAULTS_OR_INVENTED_RETURNS')
  await page.getByTestId('property-deal-missing').waitFor()
  await geometry(page, locale + '_analysis', '[data-testid="property-deal-analysis"]')
  await analysisPromptProof(page, locale, copy)
  for (const kind of ['basic','detailed']) await download(page, context, locale, deal, 'partial', kind, () => page.getByTestId('property-analysis-pdf-' + kind).click())
  await page.locator('#property-deal-financing').selectOption('cash')
  check(await page.locator('#property-deal-loanAmount').inputValue() === '0' && await page.locator('#property-deal-interestRatePct').getAttribute('aria-required') === 'false', 'CASH_CONDITIONAL_DEPENDENCY')
  const inputs = { purchasePrice:100000, monthlyRent:1000, occupancyPct:80, closingCosts:5000, renovation:10000,
    otherInitialCosts:0, hoaPerMonth:0, associationPerMonth:0, annualTax:1000, annualInsurance:500,
    annualMaintenance:1500, utilitiesPerMonth:0, managementPct:10, taxExemptYears:0, rentGrowthPct:3, appreciationPct:5 }
  for (const [key, value] of Object.entries(inputs)) await page.locator('#property-deal-' + key).fill(String(value))
  for (const key of ['hoaPerMonth']) {
    const input = page.locator('#property-deal-' + key), row = input.locator('xpath=..')
    const confirm = row.getByRole('button', { name:deal.confirm, exact:true })
    step = 'analysis_confirm_monthly_' + key
    check(await input.inputValue() === '0' && await confirm.count() === 1 && await confirm.isVisible(), 'IMPORTED_ZERO_MONTHLY_PERIOD_REMAINS_UNCONFIRMED')
    check(await page.getByTestId('property-deal-results').count() === 0
      && await page.getByTestId('property-deal-missing').locator('a[href="#property-deal-' + key + '"]').count() === 1, 'UNCONFIRMED_MONTHLY_FEE_SUPPRESSES_RETURN')
    await confirm.click()
    check(await confirm.count() === 0
      && await page.getByTestId('property-deal-missing').locator('a[href="#property-deal-' + key + '"]').count() === 0, 'EXPLICIT_MONTHLY_FEE_CONFIRMATION_CLEARS_PENDING_FIELD')
  }
  check(await page.locator('#property-deal-associationPerMonth').inputValue() === '0'
    && await page.locator('#property-deal-associationPerMonth').locator('xpath=..').getByRole('button', { name:deal.confirm, exact:true }).count() === 0, 'USER_ENTERED_UNKNOWN_ASSOCIATION_CONFIRMED_BY_REAL_CHANGE')
  const results = page.getByTestId('property-deal-results'); await results.waitFor()
  check((await results.locator('[data-metric="annualCashFlow"]').textContent()).includes('5,640'), 'KNOWN_COMPLETE_CASH_ARITHMETIC')
  for (const kind of ['basic','detailed']) await download(page, context, locale, deal, 'complete', kind, () => page.getByTestId('property-analysis-pdf-' + kind).click())
  const shared = documents.at(-1).restore_url
  check(shared?.startsWith('https://ilovedrrealty.com/calculator/?listing=' + ID + '#deal='), 'PDF_RESTORE_LINK')
  const restored = await context.newPage()
  await restored.goto(shared.replace('https://ilovedrrealty.com', WEB), { waitUntil: 'domcontentloaded' })
  await restored.getByTestId('property-deal-results').waitFor()
  check(await restored.getByTestId('property-deal-analysis').getAttribute('data-listing-id') === ID
    && await restored.locator('#property-deal-financing').inputValue() === 'cash'
    && (await restored.locator('[data-metric="annualCashFlow"]').textContent()).includes('5,640'), 'REAL_COMPILED_PDF_SCENARIO_RESTORE')
  await restored.close()
  await page.locator('#property-deal-annualInsurance').fill('')
  await page.getByTestId('property-deal-missing').waitFor(); check(await results.count() === 0, 'CLEAR_INPUT_SUPPRESSES_RETURN')
  await page.locator('#property-deal-annualInsurance').fill('500')
  await page.locator('#property-deal-currency').selectOption('DOP')
  check(await page.locator('#property-deal-purchasePrice').inputValue() === '' && await page.locator('#property-deal-monthlyRent').inputValue() === '' && await page.locator('#property-deal-occupancyPct').inputValue() === '80', 'NO_SILENT_CURRENCY_CONVERSION')
  await photoFaults(page, context, locale, deal)
  await cancellation(page, locale, copy)
  await page.reload({ waitUntil: 'domcontentloaded' }); await main.waitFor()
  let unexpectedDownload = 0; page.on('download', () => unexpectedDownload++)
  await control('changed'); await page.getByTestId('property-analysis-pdf-basic').click()
  await page.getByRole('alert').filter({ hasText: deal.changed }).waitFor()
  check(await page.locator('#property-deal-purchasePrice').inputValue() === '110000' && unexpectedDownload === 0, 'CHANGED_SOURCE_REQUIRES_REVIEW_BEFORE_PDF')
  await control('hidden'); await page.getByTestId('property-analysis-pdf-basic').click()
  await page.getByRole('alert').filter({ hasText: deal.pdf.error }).waitFor()
  check(unexpectedDownload === 0, 'WITHDRAWN_SOURCE_NEVER_EXPORTED')
  journeys.push(stage); await close(context)
}
async function admin(locale, copy) {
  stage = locale + '_admin_interests_viewing'; await control('reset'); await control('admin')
  const context = await create(locale), page = await context.newPage(), labels = copy.dashboard.admin
  await page.goto(DASH + '/users?workspace=admin&openId=' + A, { waitUntil: 'domcontentloaded' })
  await page.getByText(labels.user_panel.interests_title, { exact: true }).waitFor()
  await page.getByText(labels.user_panel.interests.seller, { exact: true }).waitFor()
  await page.goto(DASH + '/leads?workspace=admin&openId=' + LEAD, { waitUntil: 'domcontentloaded' })
  await page.getByText(labels.lead_panel.viewing_request, { exact: true }).waitFor()
  check((await ledger()).posts.length === 0, 'ADMIN_READ_ONLY_JOURNEY')
  journeys.push(stage); await close(context)
}
try {
  facts = JSON.parse(await readFile('/browser-run/owned.json', 'utf8'))
  check(facts.scope === 'owned-customer-signup-viewing-pdf', 'OWNED_FACTS_REQUIRED')
  browser = await chromium.launch({ headless: true, args: ['--disable-dev-shm-usage'] })
  const generator = await browser.newPage()
  const photos = await generator.evaluate(() => {
    const canvas = document.createElement('canvas'); canvas.width = 640; canvas.height = 360
    const ctx = canvas.getContext('2d'); ctx.fillStyle = '#20d020'; ctx.fillRect(0,0,640,360)
    ctx.fillStyle = '#2040e0'; ctx.fillRect(0,240,640,120); ctx.fillStyle = '#f04020'; ctx.fillRect(400,0,240,240)
    const first=canvas.toDataURL('image/jpeg',0.9).split(',')[1]
    ctx.fillStyle='#20d020';ctx.fillRect(0,0,640,360);ctx.fillStyle='#e0b020';ctx.fillRect(0,0,300,280)
    return [first,canvas.toDataURL('image/jpeg',0.9).split(',')[1]]
  })
  photo=Buffer.from(photos[0],'base64');secondPhoto=Buffer.from(photos[1],'base64');check(!photo.equals(secondPhoto),'TWO_DISTINCT_SYNTHETIC_PHOTOS');await generator.close()
  for (const locale of ['en','es']) {
    const copy = JSON.parse(await readFile('/browser-run/' + locale + '.json', 'utf8'))
    const form=copy.landing.auth.signup.form
    currentValidation = [...Object.values(copy.landing.auth.signup.validation), copy.landing.auth.signup.types.required,
      ...Object.values(copy.landing.viewing_request.states), copy.landing.auth.signup.toast.signup_error,
      copy.landing.property_deal.pdf.error,copy.landing.property_deal.changed,copy.landing.property_deal.error,'owned_fixture_refused']
    currentLabels = [form.name_label,form.phone_label,form.email_label,...Object.values(copy.landing.auth.signup.types.options),
      [form.terms_pre,form.terms_link,form.terms_and,form.privacy_link+'.'].join(' '),copy.landing.viewing_request.consent,
      ...['name','email','phone','mode','time','note'].map(key => copy.landing.viewing_request[key]),...Object.values(copy.landing.property_deal.fields)]
    currentSensitivePlaceholders=[form.password_placeholder,form.confirm_placeholder]
    currentButtons=[copy.landing.property_detail.sidebar.message_agent,form.submit,
      ...['open','send','close','profile_send','received','working','refresh'].map(key => copy.landing.viewing_request[key]),
      copy.landing.lead_capture.heading,copy.landing.lead_capture.close,copy.landing.property_deal.confirm]
    await signup(locale, copy.landing); await guest(locale, copy.landing); await timeCorrection(locale, copy.landing); await profile(locale, copy.landing)
    await analysis(locale, copy.landing); await admin(locale, copy)
    await idlePromptProof(locale, copy.landing)
  }
  stage = 'final'; check(unexpected === 0 && externalWrites === 0 && ownedWrites === 0 && pageErrors === 0, 'NO_UNEXPECTED_BROWSER_DISPATCH_OR_EXCEPTION')
  check(oversizeExceptionObservation?.stop_complete && oversizeExceptionObservation.detached && !oversizeExceptionObservation.armed
    && !oversizeExceptionObservation.command_failed, 'OWNED_EXCEPTION_OBSERVER_CLEANUP')
  check(documents.length === 12 && geometries.length === 6 && journeys.length === 12 && faultCases.length === 8 && promptCases.length === 6 && contexts.length === 14 && !heldPhoto && photoMode === 'healthy' && closed.size === contexts.length && browser.contexts().length === 0, 'EXACT_BOUNDED_JOURNEY_COUNTS')
  await browser.close(); clearTimeout(timeout); stopped = true
  emit('RESULT', { status: 'PASS', frontend: facts.frontend, locales: 2, journeys, geometries, fault_cases: faultCases, prompt_cases:promptCases, pdfs: documents,
    unexpected_requests: unexpected, external_writes: externalWrites, unexpected_owned_writes: ownedWrites, page_errors: pageErrors,
    blocked_external_reads: blocked, contexts: contexts.length, closed_contexts: closed.size, remaining_contexts: 0,
    synthetic_HTTP_only: true, native_backend_connected: false, real_provider_calls: 0, visual_review_pending: true,
    oversize_exception_observer:oversizeExceptionObservation })
} catch (error) { failure(error) }
