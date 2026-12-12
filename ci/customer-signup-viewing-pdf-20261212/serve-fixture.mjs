// Empty owned loopback API contract; never imports backend, DB, JWT, models or providers.
import { createServer } from 'node:http'
import { createReadStream, writeSync } from 'node:fs'
import { lstat, readFile, realpath } from 'node:fs/promises'
import { extname, join, relative, isAbsolute, sep } from 'node:path'
import { randomUUID } from 'node:crypto'
const check = (value, reason = 'owned_fixture_refused') => { if (!value) throw Error(reason) }
check(process.platform === 'linux' && process.env.GITHUB_ACTIONS === 'true' && process.env.GITHUB_REPOSITORY === 'ilovedrrealty/realty-api')
const facts = JSON.parse(await readFile('/browser-run/owned.json', 'utf8'))
check(facts.scope === 'owned-customer-signup-viewing-pdf' && /^[a-f0-9]{32}$/.test(facts.nonce))
const ID = '18e0b859-d0d9-4e38-bbe0-448d332735b2', A = '10000000-0000-4000-8000-000000000001', B = '20000000-0000-4000-8000-000000000002'
const LEAD = '30000000-0000-4000-8000-000000000003', UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/
const diagnosticPaths = new Set(['/health','/auth/me','/auth/register','/listings','/listings/deal','/stats/platform','/site/settings',
  '/saved-homes/mine','/messaging/unread','/site/editorial','/admin/users','/admin/leads','/admin/agents','/admin/upgrade-requests',
  '/admin/activity-log','/admin/leads/tracking-summary','/listings/'+ID,'/listings/'+ID+'/view','/listings/'+ID+'/development',
  '/listings/'+ID+'/floor-plan','/bookings/unavailable/'+ID])
const fixture = { id: ID, title: 'OWNED Cabarete Villa', description: 'A bright synthetic villa with a garden and private pool.',
  description_es: 'Una villa de prueba luminosa con jardín y piscina privada.', type: 'villa', transaction: 'both', status: 'active',
  price: 100000, currency: 'USD', price_per_month: 1000, price_per_day: 90, location: 'Cabarete, Puerto Plata',
  location_precision: 'area', location_verified: false, latitude: null, longitude: null,
  bedrooms: 3, bathrooms: 2.5, area_sqft: 2000, lot_size_sqft: 4000, roi: 12.5,
  seller_financing: false, hoa: true, hoa_fee: 0, association_fee: null, tax_exempt: false, gated_community: true,
  construction_status: 'completed', year_built: 2020, features: ['Private pool', 'Garden', 'Solar-ready roof'],
  images: ['https://property-photos.example.com/cover.jpg', 'https://property-photos.example.com/garden.jpg'], maps_url: null, tag: null, tags: [], video_links: [],
  tour_3d_url: null, utilities: null, included_utilities: [], deposit_policy: null, room_photo_tour: null,
  submitted_by_name: null, submitted_by_email: null, is_deal: false, deal_discount_value: null, deal_discount_type: 'pct',
  co_listing_agreement_url: null, created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z' }
const user = id => ({ id, user_code: 42, email: 'synthetic@example.com', role: actor === 'admin' ? 'admin' : 'buyer',
  display_name: 'OWNED account', phone: '+18095550100', avatar_url: null, status: 'active', email_verified: true,
  created_at: fixture.created_at, signup_interests: ['seller', 'professional'], assigned_realtor_id: null,
  assigned_realtor_name: null, assignment: null })
const lead = { id: LEAD, type: 'property_inquiry', name: 'OWNED viewing client', email: 'owned@example.com', phone: null,
  message: 'OWNED private viewing request', property_id: ID, property_title: fixture.title, listing_realtor_id: null,
  listing_realtor_name: null, listing_owner_id: null, listing_owner_name: null, from_user_id: A, from_user_code: '42',
  from_user_name: 'OWNED account', from_user_avatar_url: null, assigned_realtor_id: null, assigned_realtor_name: null,
  status: 'new', created_at: fixture.created_at, assigned_at: null, contacted_at: null, closed_at: null,
  ghl_contact_url: null, booking_status: null, viewing_request: { contact_source: 'profile', mode: 'virtual', preferred_at: null } }
let actor = 'guest', hold = false, held = null, hidden = false, changed = false, stopping = false
const receipts = new Map(), posts = [], registrations = [], rejectedIds = [], ledger = { reads: 0, views: 0, controls: 0, refused: 0, malformed: 0, validation_rejections: 0 }
const apiRequests = [], apiStatusCounts = {}
const snapshot = () => ({ ...ledger, posts, registrations, rejected_ids: rejectedIds, held: !!held, actor, receipts: receipts.size,
  api_status_counts:apiStatusCounts, last_api_requests:apiRequests })
const exact = (value, keys) => value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).sort().join(',') === keys.toSorted().join(',')
function json(res, status, value, reason = null) {
  if (res.destroyed) return
  res.ownedReason = reason ?? (status < 400 ? 'ok' : status === 401 ? 'not_authenticated' : status === 404 ? 'not_found' : status === 422 ? 'validation_refused' : 'owned_error')
  const raw = Buffer.from(JSON.stringify(value))
  res.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': raw.length, 'Cache-Control': 'no-store',
    Pragma: 'no-cache', Vary: 'Origin,Cookie,Authorization', 'X-Content-Type-Options': 'nosniff' }).end(raw)
}
async function body(req, maximum = 8192) {
  let size = 0; const chunks = []
  for await (const chunk of req) { size += chunk.length; check(size <= maximum); chunks.push(chunk) }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}
const api = createServer(async (req, res) => {
  try {
    const url = new URL(req.url, 'http://127.0.0.1:8918'), path = url.pathname, method = req.method
    if (!path.startsWith('/__ci/')) res.once('finish', () => {
      const safePath = diagnosticPaths.has(path) ? path : '<redacted-owned-path>'
      const status = res.statusCode, reason = res.ownedReason ?? (status < 400 ? 'ok' : 'owned_error')
      apiStatusCounts[String(status)] = (apiStatusCounts[String(status)] ?? 0) + 1
      if (apiRequests.length === 80) apiRequests.shift()
      apiRequests.push({ method:['GET','POST','OPTIONS','HEAD'].includes(method) ? method : 'other', path:safePath, status, reason })
    })
    const origin = req.headers.origin
    if (['http://127.0.0.1:4175', 'http://127.0.0.1:4176'].includes(origin)) {
      res.setHeader('Access-Control-Allow-Origin', origin); res.setHeader('Access-Control-Allow-Credentials', 'true')
      res.setHeader('Access-Control-Allow-Headers', 'Content-Type,Cache-Control'); res.setHeader('Access-Control-Allow-Methods', 'GET,POST,OPTIONS')
    }
    if (method === 'OPTIONS') { res.writeHead(204, { 'Cache-Control': 'no-store' }).end(); return }
    if (path.startsWith('/__ci/')) {
      check(req.headers['x-owned-fixture'] === facts.nonce)
      if (method === 'GET' && path === '/__ci/ledger') { json(res, 200, snapshot()); return }
      check(method === 'POST' && path === '/__ci/control')
      const row = await body(req, 256); check(exact(row, ['action'])); ledger.controls++
      if (row.action === 'reset') { check(!held); actor = 'guest'; hold = hidden = changed = false; posts.length = registrations.length = rejectedIds.length = 0; receipts.clear(); ledger.validation_rejections = 0
        apiRequests.length = 0; for (const key of Object.keys(apiStatusCounts)) delete apiStatusCounts[key] }
      else if (row.action === 'profile_a') actor = A
      else if (row.action === 'profile_b') actor = B
      else if (row.action === 'admin') actor = 'admin'
      else if (row.action === 'guest') actor = 'guest'
      else if (row.action === 'hold') { check(!held); hold = true }
      else if (row.action === 'release') { check(held); const pending = held; held = null; json(pending.res, 201, pending.receipt) }
      else if (row.action === 'changed') changed = true
      else if (row.action === 'hidden') hidden = true
      else check(false)
      json(res, 200, snapshot()); return
    }
    if (method === 'GET') {
      ledger.reads++; check(ledger.reads <= 5000)
      if (path === '/health') { json(res, 200, { owned: true }); return }
      if (path === '/auth/me') { json(res, actor === 'guest' ? 401 : 200, actor === 'guest' ? { detail: 'Not authenticated' } : user(actor === 'admin' ? A : actor)); return }
      if (path === '/listings') { json(res, 200, { items: [fixture], total: 1, page: Number(url.searchParams.get('page') || 1), page_size: Number(url.searchParams.get('page_size') || 60) }); return }
      if (path === '/listings/' + ID) { json(res, hidden ? 404 : 200, hidden ? { detail: 'Not found' } : { ...fixture, price: changed ? 110000 : fixture.price }); return }
      if (path === '/listings/deal') { json(res, 200, []); return }
      if (path === '/stats/platform') { json(res, 200, { active_listings: 1, total_value: 100000, realtors: 1, registered_users: 1 }); return }
      if (path === '/site/settings') { json(res, 200, { version: 0, settings: { translations: { en: {}, es: {} } } }); return }
      if (path === '/bookings/unavailable/' + ID || path === '/saved-homes/mine') { json(res, 200, []); return }
      if (path === '/listings/' + ID + '/development') { json(res, 404, { detail: 'Not found' }); return }
      if (path === '/listings/' + ID + '/floor-plan') { json(res, 404, { detail: 'Not found' }); return }
      if (path === '/messaging/unread') { json(res, 200, { conversations: 0, entries: 0 }); return }
      if (actor === 'admin') {
        if (path === '/admin/users') { json(res, 200, [user(A)]); return }
        if (path === '/admin/leads') { json(res, 200, [lead]); return }
        if (['/admin/agents', '/admin/upgrade-requests', '/admin/activity-log'].includes(path)) { json(res, 200, []); return }
        if (/^\/admin\/users\/[a-f0-9-]+\/(signup-communications|communications)$/.test(path)) { json(res, 200, { items: [] }); return }
        if (/^\/admin\/assignments\//.test(path)) { json(res, 200, { current: null, events: [] }); return }
        if (path === '/admin/leads/tracking-summary') { json(res, 200, { window_days: 30, total: 1, tracked_submissions: 1, internal_tests: 1, measurement_granted: 0, with_ad_click_id: 0, crm_linked: 0, crm_errors: 0, by_intent: {}, note: 'Owned fixture' }); return }
      }
      // Explicit read-only editorial fallback: the real app then uses its built-in copy.
      if (path === '/site/editorial' || path.startsWith('/site/editorial/')) { json(res, 404, { detail: 'Not found' }); return }
    }
    if (method === 'POST' && path === '/listings/' + ID + '/view') { ledger.views++; json(res, 200, { ok: true }); return }
    if (method === 'POST' && path === '/auth/register') {
      const row = await body(req)
      check(!('role' in row), 'registration_role_refused')
      check(Array.isArray(row.signup_interests) && row.signup_interests.length > 0, 'registration_interests_missing')
      check(row.email === 'owned-signup@example.com', 'registration_email_fixture_mismatch')
      check(row.password === 'Owned-Test-123!', 'registration_credential_fixture_mismatch')
      registrations.push({ signup_interests: row.signup_interests, phone: row.phone }); check(registrations.length <= 2)
      json(res, 200, { email: row.email, message: 'Owned verification required' }); return
    }
    if (method === 'POST' && path === '/leads/viewing-request') {
      const row = await body(req)
      check(UUID.test(row.submission_id) && row.listing_id === ID && row.tracking?.page_path === '/listing/' + ID + '/' && row.tracking.contact_consent === true)
      check(['en', 'es'].includes(row.tracking.locale) && !('role' in row))
      if (row.contact_source === 'profile') check([A, B].includes(actor) && row.profile_user_id === actor && !['name', 'email', 'phone'].some(key => key in row))
      else check(row.contact_source === 'guest' && actor === 'guest' && typeof row.name === 'string' && (row.email || row.phone))
      const key = (row.contact_source === 'guest' ? 'guest' : actor) + ':' + row.submission_id
      const previous = receipts.get(key), canonical = JSON.stringify({ ...row, tracking: undefined })
      check(!previous || previous.canonical === canonical)
      if (!previous && row.preferred_at && !(Date.now() < Date.parse(row.preferred_at) && Date.parse(row.preferred_at) <= Date.now() + 365 * 86400000)) {
        ledger.validation_rejections++; rejectedIds.push(row.submission_id); check(rejectedIds.length <= 2)
        json(res, 422, { detail: 'Choose a future preferred time within one year', safe_to_edit: true }); return
      }
      const receipt = previous?.receipt ?? { id: randomUUID(), status: 'new', viewing_request_registered: true }
      receipts.set(key, { canonical, receipt }); posts.push({ ...row }); check(posts.length <= 12)
      if (hold) { check(!held); hold = false; held = { res, receipt }; return }
      json(res, 201, receipt); return
    }
    ledger.refused++; json(res, 404, { detail: 'owned_route_refused' }, 'route_refused')
  } catch (error) {
    const reason = /^[a-z_]{1,80}$/.test(error?.message ?? '') ? error.message : error?.name === 'SyntaxError' ? 'malformed_json' : 'owned_fixture_refused'
    ledger.malformed++; json(res, 400, { detail: 'owned_fixture_refused' }, reason)
  }
})
const types = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.ico': 'image/x-icon', '.woff2': 'font/woff2', '.wasm': 'application/wasm' }
async function staticServer(root, port, spa = false) {
  const server = createServer(async (req, res) => {
    try {
      check(['GET', 'HEAD'].includes(req.method))
      const url = new URL(req.url, 'http://127.0.0.1:' + port), name = decodeURIComponent(url.pathname)
      check(name.startsWith('/') && !name.startsWith('//') && !name.includes('\\') && !name.includes('\0') && !name.split('/').some(part => part === '..' || part === '.'))
      if (name === '/__ci/pdf-reader/') { res.writeHead(200, { 'Content-Type': 'text/html', 'Cache-Control': 'no-store' }).end('<!doctype html><html><meta charset="utf-8"><title>Owned synthetic PDF reader</title><body></body></html>'); return }
      const pdfAsset = name.startsWith('/__ci/pdfjs/'), base = pdfAsset ? '/browser-run/node_modules/pdfjs-dist' : root
      let file = join(base, pdfAsset ? name.slice('/__ci/pdfjs/'.length) : name.slice(1))
      try { if ((await lstat(file)).isDirectory()) file = join(file, 'index.html') }
      catch { if (spa && !extname(file)) file = join(root, 'index.html'); else throw Error() }
      const resolved = await realpath(file), delta = relative(base, resolved)
      check(!isAbsolute(delta) && delta !== '..' && !delta.startsWith('..' + sep))
      const stat = await lstat(resolved); check(stat.isFile() && !stat.isSymbolicLink())
      res.writeHead(200, { 'Content-Type': types[extname(file)] ?? 'application/octet-stream', 'Cache-Control': 'no-store', 'Content-Length': stat.size })
      if (req.method === 'HEAD') res.end(); else createReadStream(resolved).on('error', () => res.destroy()).pipe(res)
    } catch { res.writeHead(404).end() }
  })
  await new Promise(resolve => server.listen(port, '127.0.0.1', resolve)); return server
}
const servers = [api, await staticServer('/landing-out', 4176), await staticServer('/dashboard-out', 4175, true)]
await new Promise(resolve => api.listen(8918, '127.0.0.1', resolve))
const stop = async () => {
  if (stopping) return; stopping = true
  const clean = !held && ledger.malformed === 0 && ledger.refused === 0
  if (held) json(held.res, 503, { detail: 'owned_canceled' })
  await Promise.all(servers.map(server => new Promise(resolve => { server.close(resolve); server.closeIdleConnections() })))
  writeSync(1, 'CUSTOMER_FIXTURE_RESULT ' + JSON.stringify({ status: clean ? 'PASS' : 'FAIL', held: !!held,
    malformed: ledger.malformed, refused: ledger.refused, real_auth: false, real_provider: false }) + '\n')
  process.exit(clean ? 0 : 1)
}
for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, stop)
process.on('uncaughtException', () => { writeSync(1, 'CUSTOMER_FIXTURE_FAILURE\n'); process.exit(1) })
process.on('unhandledRejection', () => { writeSync(1, 'CUSTOMER_FIXTURE_FAILURE\n'); process.exit(1) })
