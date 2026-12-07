// Fixed prepared assignment UI HTTP fixture; no backend, real auth, email or DB.
import { createServer } from 'node:http'
import { createReadStream, writeSync } from 'node:fs'
import { lstat, readFile, realpath } from 'node:fs/promises'
import { extname, join, relative, isAbsolute, sep } from 'node:path'
const check = value => { if (!value) throw new Error('fixture_refused') }
check(process.platform === 'linux' && process.env.GITHUB_ACTIONS === 'true' && process.env.GITHUB_REPOSITORY === 'ilovedrrealty/realty-api')
const info = await lstat('/browser-run/owned.json')
check(info.isFile() && !info.isSymbolicLink() && info.uid === process.getuid() && (info.mode & 0o077) === 0 && info.size <= 4096)
const facts = JSON.parse(await readFile('/browser-run/owned.json', 'utf8'))
check(facts.scope === 'owned-platform-assignment-union-frontend' && /^[a-f0-9]{32}$/.test(facts.nonce))
const ADMIN = '10000000-0000-4000-8000-000000000001', A = '20000000-0000-4000-8000-000000000002'
const B = '30000000-0000-4000-8000-000000000003', AGENT = '40000000-0000-4000-8000-000000000004'
const EVENT = '50000000-0000-4000-8000-000000000005', TIME = '2026-11-26T12:00:00Z'
const names = new Map([[ADMIN, 'Owned Admin'], [A, 'Owned Buyer A'], [B, 'Owned Buyer B'], [AGENT, 'Owned Realtor']])
let assignments = new Map(), requests = new Map(), mode = 'normal', nextRead = null, held = null, logout = null, stopping = false, targetRole = 'buyer', signedOut = false
const totals = { reads: 0, writes: 0, write_attempts: 0, replays: 0, failures: 0, uncertain_responses: 0,
  releases: 0, logout_calls: 0, logout_releases: 0, history_reads: 0, signup_reads: 0, controls: 0, malformed: 0, refused: 0 }
const EXPECTED = { reads: 36, writes: 8, write_attempts: 10, replays: 2, failures: 4, uncertain_responses: 2,
  releases: 2, logout_calls: 2, logout_releases: 2, history_reads: 4, signup_reads: 2, controls: 24, malformed: 0, refused: 0, held: false, logout_held: false }
const rows = () => [ADMIN, A, B, AGENT].map((id, index) => ({ id, user_code: index + 1, email: 'owned-' + index + '@example.invalid',
  role: id === ADMIN ? 'admin' : id === AGENT ? 'realtor' : id === A ? targetRole : 'buyer', status: 'active', display_name: names.get(id),
  phone: null, created_at: '2026-01-01T00:00:00Z', avatar_url: null,
  assigned_realtor_id: assignments.get(id) ?? null, assigned_realtor_name: assignments.get(id) ? names.get(assignments.get(id)) : null }))
const ledger = () => ({ ...totals, held: held !== null, logout_held: logout !== null })
const exact = (row, keys) => row && typeof row === 'object' && !Array.isArray(row) && Object.keys(row).sort().join(',') === keys.toSorted().join(',')
function json(response, status, value) {
  if (response.destroyed) return
  const raw = Buffer.from(JSON.stringify(value))
  response.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': raw.length, 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' }).end(raw)
}
async function body(request) {
  let size = 0; const chunks = []
  for await (const chunk of request) { size += chunk.length; check(size <= 4096); chunks.push(chunk) }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}
const api = createServer(async (request, response) => {
  try {
    const url = new URL(request.url, 'http://127.0.0.1:8918')
    if (request.headers.origin === 'http://127.0.0.1:4175') {
      response.setHeader('Access-Control-Allow-Origin', 'http://127.0.0.1:4175'); response.setHeader('Access-Control-Allow-Credentials', 'true')
      response.setHeader('Access-Control-Allow-Methods', 'GET,PUT,POST,OPTIONS'); response.setHeader('Access-Control-Allow-Headers', 'Content-Type,Authorization')
    }
    if (request.method === 'OPTIONS') { response.writeHead(204).end(); return }
    if (url.pathname === '/__ci/ledger' && request.method === 'GET') { check(request.headers['x-owned-fixture'] === facts.nonce && !url.search); json(response, 200, ledger()); return }
    if (url.pathname === '/__ci/control' && request.method === 'POST') {
      check(request.headers['x-owned-fixture'] === facts.nonce && !url.search)
      const value = await body(request); check(exact(value, ['action'])); totals.controls++
      if (value.action === 'reset') { check(!held && !logout); assignments = new Map(); requests = new Map(); mode = 'normal'; nextRead = null; targetRole = 'buyer'; signedOut = false }
      else if (value.action === 'target_realtor') { check(!held && !logout); targetRole = 'realtor' }
      else if (value.action === 'fail_next_read') { check(!held); nextRead = 'fail' }
      else if (value.action === 'fail_after_write') { check(!held); mode = 'fail' }
      else if (value.action === 'uncertain') { check(!held); mode = 'uncertain' }
      else if (value.action === 'hold_after_write') { check(!held); mode = 'hold' }
      else if (value.action === 'release') { check(held); const old = held; held = null; totals.releases++; json(old.response, 200, old.rows) }
      else if (value.action === 'release_logout') { check(logout); const old = logout; logout = null; signedOut = true; totals.logout_releases++; old.writeHead(204, { 'Cache-Control': 'no-store' }).end() }
      else check(false)
      json(response, 200, ledger()); return
    }
    if (request.method === 'GET' && url.pathname === '/health') { check(!url.search); json(response, 200, { owned: true }); return }
    if (request.method === 'GET' && url.pathname === '/auth/me') { check(!url.search); json(response, signedOut ? 401 : 200, signedOut ? {} : rows()[0]); return }
    if (request.method === 'POST' && url.pathname === '/auth/logout') { check(!url.search && !logout && request.headers.origin === 'http://127.0.0.1:4175'); totals.logout_calls++; logout = response; return }
    if (request.method === 'GET' && url.pathname === '/messaging/unread') { check(!url.search); json(response, 200, { conversations: 0, entries: 0 }); return }
    if (request.method === 'GET' && url.pathname === '/admin/users') {
      check(!url.search); totals.reads++
      if (nextRead === 'fail') { nextRead = null; totals.failures++; json(response, 503, { error: 'owned_read_unavailable' }) }
      else if (nextRead === 'hold') { nextRead = null; check(!held); held = { response, rows: rows() } }
      else json(response, 200, rows())
      return
    }
    if (request.method === 'GET' && url.pathname === '/admin/agents') { check(!url.search); json(response, 200, [ADMIN, AGENT].map(id => ({ id, display_name: names.get(id), email: 'owned-agent@example.invalid', role: id === ADMIN ? 'admin' : 'realtor' }))); return }
    if (request.method === 'GET' && url.pathname === '/admin/upgrade-requests') { check(!url.search); json(response, 200, []); return }
    if (request.method === 'GET' && url.pathname === '/admin/activity-log') { check(url.search === '?limit=25'); json(response, 200, []); return }
    const history = url.pathname.match(/^\/admin\/users\/([a-f0-9-]{36})\/assignment-history$/)
    const signup = url.pathname.match(/^\/admin\/users\/([a-f0-9-]{36})\/communications$/)
    if (request.method === 'GET' && (history || signup)) {
      const match = history || signup; check(match[1] === A && url.search === '?limit=10&offset=0')
      if (history) { totals.history_reads++; json(response, 200, { total: 1, limit: 10, offset: 0, tracked: true, items: [{ id: EVENT, action: 'assigned', created_at: TIME, notices: [] }] }) }
      else { totals.signup_reads++; json(response, 200, { total: 0, limit: 10, offset: 0, tracked: false, items: [] }) }
      return
    }
    const match = url.pathname.match(/^\/admin\/users\/([a-f0-9-]{36})\/assign-realtor$/)
    if (request.method === 'PUT' && match) {
      check(!url.search && [A, B].includes(match[1]) && targetRole === 'buyer' && request.headers.origin === 'http://127.0.0.1:4175')
      const value = await body(request); check(exact(value, ['realtor_id', 'request_id']) && (value.realtor_id === AGENT || value.realtor_id === null) && typeof value.request_id === 'string' && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(value.request_id))
      totals.write_attempts++
      const signature = JSON.stringify({ target: match[1], realtor_id: value.realtor_id }), previous = requests.get(value.request_id)
      if (previous !== undefined) { check(previous === signature); totals.replays++; response.writeHead(204, { 'Cache-Control': 'no-store' }).end(); return }
      requests.set(value.request_id, signature); assignments.set(match[1], value.realtor_id); totals.writes++
      if (mode === 'uncertain') { totals.uncertain_responses++; json(response, 503, { error: 'owned_uncertain_response' }); return }
      nextRead = mode === 'fail' ? 'fail' : mode === 'hold' ? 'hold' : null
      response.writeHead(204, { 'Cache-Control': 'no-store' }).end(); return
    }
    totals.refused++; json(response, 404, { error: 'owned_route_refused' })
  } catch { totals.malformed++; json(response, 400, { error: 'owned_fixture_refused' }) }
})
const root = '/dashboard-dist'
check(await realpath(root) === root)
const types = new Map([['.html', 'text/html'], ['.js', 'text/javascript'], ['.css', 'text/css'], ['.json', 'application/json'], ['.png', 'image/png'], ['.svg', 'image/svg+xml'], ['.woff2', 'font/woff2'], ['.ico', 'image/x-icon']])
const server = createServer(async (request, response) => {
  response.setHeader('Cache-Control', 'no-store'); response.setHeader('X-Content-Type-Options', 'nosniff')
  try {
    check(['GET', 'HEAD'].includes(request.method))
    const url = new URL(request.url, 'http://127.0.0.1:4175'), name = decodeURIComponent(url.pathname)
    check(name.startsWith('/') && !name.startsWith('//') && !name.includes('\\') && !name.includes('\0') && !name.split('/').some(x => x === '..' || x === '.'))
    const path = await realpath(join(root, name === '/users' || name === '/' ? 'index.html' : name.slice(1)))
    const relation = relative(root, path); check(!isAbsolute(relation) && relation !== '..' && !relation.startsWith('..' + sep))
    const info = await lstat(path); check(info.isFile() && !info.isSymbolicLink())
    response.writeHead(200, { 'Content-Type': types.get(extname(path)) ?? 'application/octet-stream', 'Content-Length': info.size })
    if (request.method === 'HEAD') response.end(); else createReadStream(path).on('error', () => response.destroy()).pipe(response)
  } catch { response.writeHead(404).end() }
})
api.listen(8918, '127.0.0.1'); server.listen(4175, '127.0.0.1')
for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, async () => {
  if (stopping) return; stopping = true
  const final = ledger(), clean = Object.keys(EXPECTED).every(key => typeof final[key] === typeof EXPECTED[key] && final[key] === EXPECTED[key])
  if (held) json(held.response, 503, { error: 'owned_canceled' })
  if (logout) json(logout, 503, { error: 'owned_canceled' })
  await Promise.all([api, server].map(value => new Promise(resolve => { value.close(resolve); value.closeIdleConnections() })))
  writeSync(1, 'PLATFORM_ASSIGNMENT_MOCK_RESULT ' + JSON.stringify({ status: clean ? 'PASS' : 'FAIL', ledger: final, real_user_mutations: 0, backend_auth_or_email_proof: false }) + '\n')
  process.exit(clean ? 0 : 1)
})
for (const event of ['uncaughtException', 'unhandledRejection']) process.on(event, () => { writeSync(1, 'PLATFORM_ASSIGNMENT_MOCK_FAILURE\n'); process.exit(1) })
