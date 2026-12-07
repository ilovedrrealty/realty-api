// Owned loopback synthetic HTTP only; no backend, JWT, provider or database import.
import { createServer } from 'node:http'
import { createReadStream, writeSync } from 'node:fs'
import { lstat, readFile, realpath } from 'node:fs/promises'
import { extname, join, relative, isAbsolute, sep } from 'node:path'
import { createHash, randomUUID } from 'node:crypto'

const check = v => { if (!v) throw new Error('owned_fixture_refused') }
check(process.platform === 'linux' && process.env.GITHUB_ACTIONS === 'true' && process.env.GITHUB_REPOSITORY === 'ilovedrrealty/realty-api')
const file = '/browser-run/owned.json', info = await lstat(file)
check(info.isFile() && !info.isSymbolicLink() && info.uid === process.getuid() && !(info.mode & 0o077) && info.size <= 4096)
const facts = JSON.parse(await readFile(file, 'utf8'))
check(facts.scope === 'owned-property-picker-ui' && /^[a-f0-9]{32}$/.test(facts.nonce) && /^[a-f0-9]{40}$/.test(facts.frontend))
const A = '10000000-0000-4000-8000-000000000001', B = '20000000-0000-4000-8000-000000000002'
const TARGET = '30000000-0000-4000-8000-000000000003', UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/
const fields = new Set(['title', 'type', 'transaction', 'price', 'location', 'currency', 'bedrooms', 'bathrooms', 'area_sqft', 'lot_size_sqft', 'description', 'description_es'])
const seed = Array.from({ length: 11 }, (_, index) => ({ id: '30000000-0000-4000-8000-' + String(index + 3).padStart(12, '0'),
  title: index === 0 ? 'OWNED Cabarete Villa' : index === 1 ? 'OWNED older private property' : index === 2 ? 'OWNED newer property'
    : index === 10 ? 'OWNED Page Two Land' : 'OWNED Property ' + String(index + 1).padStart(2, '0'),
  location: index === 0 ? 'Cabarete, Puerto Plata' : index === 1 ? 'OWNED RETIRED OFFICE' : index === 10 ? 'Santiago' : 'Sosúa, Puerto Plata',
  status: [0, 2, 10].includes(index) ? 'active' : 'draft',
  // Full Admin rows may contain extra private facts. The actual picker must project these away.
  user_email: 'owned-private-contact@example.invalid', description: 'OWNED PRIVATE ROW METADATA' }))
let actor = A, role = 'admin', heldSearch = null, holdSearch = false, stopping = false
const events = [], searches = []
const journal = new Map(), ledger = { sessions: 0, reads: 0, previews: 0, executes: 0, statuses: 0, applied: 0, logouts: 0, controls: 0, refused: 0, malformed: 0 }
const counts = () => ({ ...ledger, held_search: !!heldSearch, events, searches })
const event = value => { check(events.length < 300); events.push(value) }
const exact = (value, keys) => value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).sort().join(',') === keys.toSorted().join(',')
function json(response, status, value, privateNoStore = true) {
  if (response.destroyed) return
  const body = Buffer.from(JSON.stringify(value))
  response.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': body.length,
    ...(privateNoStore ? { 'Cache-Control': 'no-store', Pragma: 'no-cache' } : {}),
    Vary: 'Origin,Cookie,Authorization', 'X-Content-Type-Options': 'nosniff' }).end(body)
}
async function body(request, maximum = 20000) {
  const chunks = []; let bytes = 0
  for await (const chunk of request) { bytes += chunk.length; check(bytes <= maximum); chunks.push(chunk) }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}
function preview(row) {
  check(UUID.test(row.request_id) && ['listing.create_draft', 'listing.edit', 'listing.archive'].includes(row.action))
  check(exact(row, row.action === 'listing.create_draft' ? ['request_id', 'action', 'payload'] : ['request_id', 'action', 'target_id', 'payload']))
  check(row.payload && typeof row.payload === 'object' && !Array.isArray(row.payload)
    && Object.keys(row.payload).length <= 12 && Object.keys(row.payload).every(k => fields.has(k)))
  const key = actor + '/' + row.request_id, prior = journal.get(key)
  if (prior) { check(prior.intent === JSON.stringify(row)); return prior.value }
  const payload = { ...row.payload }
  if (payload.price !== undefined) { check(typeof payload.price === 'string' && /^(0|[1-9][0-9]{0,9})(\.[0-9]{1,2})?$/.test(payload.price)); payload.price = Number(payload.price).toFixed(2) }
  const target = row.action === 'listing.create_draft' ? randomUUID() : row.target_id
  check(UUID.test(target) && (row.action === 'listing.create_draft' || seed.some(v => v.id === target)))
  if (row.action === 'listing.create_draft') check(['title', 'type', 'transaction', 'price', 'location', 'currency'].every(k => k in payload))
  if (row.action === 'listing.archive') check(Object.keys(payload).length === 0)
  const before = row.action === 'listing.create_draft' ? {} : { status: 'active' }
  if (row.action === 'listing.edit') for (const k of Object.keys(payload)) before[k] = k === 'title' ? 'OWNED CURRENT TITLE' : k.startsWith('description') ? 'OWNED CURRENT DESCRIPTION' : payload[k]
  const after = row.action === 'listing.archive' ? { status: 'archived' } : { ...payload, status: row.action === 'listing.create_draft' ? 'draft' : 'active' }
  const effects = row.action === 'listing.create_draft' ? ['private_draft_not_published'] : row.action === 'listing.archive'
    ? ['soft_archive_not_physical_delete', 'room_tour_and_staged_tour_bindings_invalidated'] : ['share_image_cleared_no_external_generation',
      ...('location' in payload ? ['changed_location_clears_public_coordinates_until_existing_location_review'] : [])]
  const phrase = { 'listing.create_draft': 'CREATE DRAFT ', 'listing.edit': 'EDIT LISTING ', 'listing.archive': 'ARCHIVE LISTING ' }[row.action] + target
  const value = { request_id: row.request_id, preview_id: randomUUID(), preview_sha256: createHash('sha256').update(JSON.stringify(row)).digest('hex'),
    state: 'pending', expires_at: new Date(Date.now() + 600000).toISOString(), preview: { action: row.action, target_id: target, before, after, effects, confirmation: phrase },
    executed_at: null, model_executed: false, result: null }
  journal.set(key, { intent: JSON.stringify(row), value }); return value
}
function apply(row) {
  const value = row.value
  if (value.state === 'pending') {
    value.state = 'executed'; value.executed_at = new Date().toISOString()
    value.result = { code: 'executed', listing_id: value.preview.target_id, status: value.preview.after.status, event_id: randomUUID(), external_actions: 0 }
    ledger.applied++
  }
  return value
}
const api = createServer(async (request, response) => {
  try {
    const url = new URL(request.url, 'http://127.0.0.1:8918'); check(!url.hash && (!url.search || url.pathname === '/admin/listings'))
    const origin = request.headers.origin
    if (['http://127.0.0.1:4175', 'http://127.0.0.1:4176'].includes(origin)) {
      response.setHeader('Access-Control-Allow-Origin', origin); response.setHeader('Access-Control-Allow-Credentials', 'true')
      response.setHeader('Access-Control-Allow-Headers', 'Content-Type,X-Internal-Assistant-CSRF'); response.setHeader('Access-Control-Allow-Methods', 'GET,POST,OPTIONS')
    }
    if (request.method === 'OPTIONS') { response.writeHead(204, { 'Cache-Control': 'no-store' }).end(); return }
    if (request.method === 'GET' && url.pathname === '/__ci/ledger') { check(request.headers['x-owned-fixture'] === facts.nonce); json(response, 200, counts()); return }
    if (request.method === 'POST' && url.pathname === '/__ci/control') {
      check(request.headers['x-owned-fixture'] === facts.nonce); const row = await body(request, 256); check(exact(row, ['action'])); ledger.controls++
      if (row.action === 'reset') { check(!heldSearch); actor = A; role = 'admin'; holdSearch = false; journal.clear(); events.length = searches.length = 0 }
      else if (row.action === 'identity_swap') actor = B
      else if (row.action === 'hold_search') { check(!heldSearch); holdSearch = true }
      else if (row.action === 'release_search') { check(heldSearch); const old = heldSearch; heldSearch = null; holdSearch = false; json(old.response, 200, old.page, false) }
      else check(false)
      json(response, 200, counts()); return
    }
    if (request.method === 'GET' && url.pathname === '/health') { json(response, 200, { owned: true }); return }
    if (request.method === 'GET' && url.pathname === '/auth/me') {
      json(response, 200, { id: actor, user_code: 1, email: 'synthetic@example.invalid', role, display_name: 'Owned account', avatar_url: '', phone: '' }); return
    }
    if (request.method === 'GET' && url.pathname === '/messaging/unread') { json(response, 200, { conversations: 0, entries: 0 }); return }
    if (request.method === 'GET' && url.pathname === '/admin/listings') {
      check(origin === 'http://127.0.0.1:4175' && role === 'admin')
      const keys = [...url.searchParams.keys()]; check(new Set(keys).size === keys.length && keys.every(k => ['q', 'status', 'page', 'page_size'].includes(k)))
      const page = Number(url.searchParams.get('page')), pageSize = Number(url.searchParams.get('page_size'))
      const q = url.searchParams.get('q') ?? '', status = url.searchParams.get('status') ?? 'all'
      check(Number.isInteger(page) && page >= 1 && page <= 1000 && pageSize === 10 && q.length <= 120
        && ['all', 'draft', 'pending_approval', 'active', 'rejected', 'archived'].includes(status))
      check(events.at(-1)?.kind === 'session' && events.at(-1).actor === actor)
      const filtered = seed.filter(row => (status === 'all' || row.status === status)
        && (!q || [row.title, row.location].some(v => v.toLowerCase().includes(q.toLowerCase()))))
      const result = { items: filtered.slice((page - 1) * pageSize, page * pageSize), total: filtered.length, page, page_size: pageSize }
      ledger.reads++; check(searches.length < 100)
      searches.push({ q, status, page, page_size: pageSize, actor, held: holdSearch })
      event({ kind: 'search', actor, index: searches.length - 1 })
      if (holdSearch) { check(!heldSearch); heldSearch = { response, page: result }; holdSearch = false }
      else json(response, 200, result, false)
      return
    }
    if (request.method === 'POST' && url.pathname === '/auth/logout') {
      check(exact(await body(request).catch(() => ({})), [])); ledger.logouts++
      json(response, 200, { ok: true })
      return
    }
    if (request.method === 'POST' && url.pathname === '/internal/assistant/session') {
      check(origin === 'http://127.0.0.1:4175' || origin === 'http://127.0.0.1:4176'); check(exact(await body(request, 128), [])); ledger.sessions++
      event({ kind: 'session', actor })
      json(response, 200, { user_id: actor, role, csrf_token: (actor === A ? 'a' : 'b').repeat(64), model_enabled: role !== 'admin' }); return
    }
    if (request.method === 'POST' && url.pathname.startsWith('/internal/assistant/actions/')) {
      check(origin === 'http://127.0.0.1:4175' && role === 'admin' && request.headers['x-internal-assistant-csrf'] === (actor === A ? 'a' : 'b').repeat(64))
      if (url.pathname === '/internal/assistant/actions/preview') { const input = await body(request); ledger.previews++;
        event({ kind: 'preview', actor, target: input.target_id }); json(response, 200, preview(input)); return }
      if (url.pathname === '/internal/assistant/actions/status') {
        const row = await body(request, 256); check(exact(row, ['request_id']) && UUID.test(row.request_id)); ledger.statuses++
        const saved = journal.get(actor + '/' + row.request_id); check(saved); json(response, 200, saved.value); return
      }
      if (url.pathname === '/internal/assistant/actions/execute') {
        const input = await body(request, 1024); check(exact(input, ['request_id', 'preview_id', 'preview_sha256', 'confirmed', 'confirmation'])); ledger.executes++
        const row = journal.get(actor + '/' + input.request_id); check(row && input.confirmed === true
          && input.preview_id === row.value.preview_id && input.preview_sha256 === row.value.preview_sha256 && input.confirmation === row.value.preview.confirmation)
        event({ kind: 'execute', actor, target: row.value.preview.target_id }); json(response, 200, apply(row))
        return
      }
    }
    ledger.refused++; json(response, 404, { error: 'owned_route_refused' })
  } catch { ledger.malformed++; json(response, 400, { error: 'owned_fixture_refused' }) }
})
const types = new Map([['.html', 'text/html; charset=utf-8'], ['.js', 'text/javascript; charset=utf-8'], ['.css', 'text/css'], ['.json', 'application/json'], ['.png', 'image/png'], ['.svg', 'image/svg+xml'], ['.woff2', 'font/woff2'], ['.ico', 'image/x-icon']])
async function staticServer(root, port) {
  check(await realpath(root) === root)
  const server = createServer(async (request, response) => {
    response.setHeader('Cache-Control', 'no-store'); response.setHeader('X-Content-Type-Options', 'nosniff')
    try {
      check(['GET', 'HEAD'].includes(request.method)); const url = new URL(request.url, 'http://127.0.0.1:' + port)
      if (url.pathname === '/login' && port === 4176) { response.writeHead(200, { 'Content-Type': 'text/html' }).end('<!doctype html><title>Owned sign-in destination</title>'); return }
      const name = decodeURIComponent(url.pathname)
      check(name.startsWith('/') && !name.startsWith('//') && !name.includes('\\') && !name.includes('\0') && !name.split('/').some(x => x === '..' || x === '.'))
      const path = await realpath(join(root, name === '/calculator' || name === '/' ? 'index.html' : name.slice(1)))
      const relation = relative(root, path); check(!isAbsolute(relation) && relation !== '..' && !relation.startsWith('..' + sep))
      const stat = await lstat(path); check(stat.isFile() && !stat.isSymbolicLink())
      response.writeHead(200, { 'Content-Type': types.get(extname(path)) ?? 'application/octet-stream', 'Content-Length': stat.size })
      if (request.method === 'HEAD') response.end(); else createReadStream(path).on('error', () => response.destroy()).pipe(response)
    } catch { response.writeHead(404).end() }
  })
  server.listen(port, '127.0.0.1'); return server
}
const servers = [api, await staticServer('/dashboard-on', 4175), await staticServer('/dashboard-on', 4176)]
api.listen(8918, '127.0.0.1')
const stop = async () => {
  if (stopping) return; stopping = true
  const clean = !heldSearch && !ledger.malformed && !ledger.refused
  if (heldSearch) json(heldSearch.response, 503, { error: 'assistant_canceled' })
  await Promise.all(servers.map(server => new Promise(resolve => { server.close(resolve); server.closeIdleConnections() })))
  writeSync(1, 'PROPERTY_PICKER_UI_MOCK_RESULT ' + JSON.stringify({ status: clean ? 'PASS' : 'FAIL', no_pending: clean,
    malformed: ledger.malformed, refused: ledger.refused, provider_calls: 0, real_authentication: false }) + '\n')
  process.exit(clean ? 0 : 1)
}
for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, stop)
process.on('uncaughtException', () => { writeSync(1, 'PROPERTY_PICKER_UI_MOCK_FAILURE\n'); process.exit(1) })
process.on('unhandledRejection', () => { writeSync(1, 'PROPERTY_PICKER_UI_MOCK_FAILURE\n'); process.exit(1) })
