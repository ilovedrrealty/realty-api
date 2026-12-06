// A synthetic loopback HTTP/static fixture. It does not import a backend or JWT/model service.
import { createServer } from 'node:http'
import { createReadStream, writeSync } from 'node:fs'
import { lstat, readFile, realpath } from 'node:fs/promises'
import { extname, join, relative, isAbsolute, sep } from 'node:path'

const check = value => { if (!value) throw new Error('fixture_refused') }
check(process.platform === 'linux' && process.env.GITHUB_ACTIONS === 'true' && process.env.GITHUB_REPOSITORY === 'ilovedrrealty/realty-api')
const filename = '/browser-run/owned.json', info = await lstat(filename)
check(info.isFile() && !info.isSymbolicLink() && info.uid === process.getuid() && (info.mode & 0o077) === 0 && info.size <= 4096)
const facts = JSON.parse(await readFile(filename, 'utf8'))
check(facts.scope === 'owned-internal-assistant-frontend' && /^[a-f0-9]{32}$/.test(facts.nonce) && /^[a-f0-9]{40}$/.test(facts.frontend))
const A = '10000000-0000-4000-8000-000000000001', B = '20000000-0000-4000-8000-000000000002'
let actor = A, mode = 'plain', heldTurn = null, heldLogout = null, stopping = false
const ledger = { sessions: 0, turns: 0, releases: 0, logouts: 0, controls: 0, refused: 0, malformed: 0 }
const counts = () => ({ ...ledger, held_turn: heldTurn !== null, held_logout: heldLogout !== null })
function json(response, status, value) {
  if (response.destroyed) return
  const body = Buffer.from(JSON.stringify(value))
  response.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': body.length, 'Cache-Control': 'no-store', Pragma: 'no-cache', Vary: 'Origin,Cookie,Authorization', 'X-Content-Type-Options': 'nosniff' }).end(body)
}
async function body(request) {
  let size = 0; const values = []
  for await (const chunk of request) { size += chunk.length; check(size <= 4096); values.push(chunk) }
  return JSON.parse(Buffer.concat(values).toString('utf8'))
}
const exact = (row, keys) => row && typeof row === 'object' && !Array.isArray(row) && Object.keys(row).sort().join(',') === keys.toSorted().join(',')
function reply(locale) {
  return { locale, answer: 'OWNED ' + locale + ' <b>plain answer</b> https://untrusted.example/no-link',
    citations: [{ surface: 'dashboard', path: '/leads?workspace=admin', label: 'OWNED <source>' }], model_invoked: true,
    read_only: true, actions_performed: [], grounding_scope: 'current_authorized_read_facts' }
}
const api = createServer(async (request, response) => {
  try {
    const url = new URL(request.url, 'http://127.0.0.1:8918')
    check(!url.search && !url.hash)
    const origin = request.headers.origin
    if (origin === 'http://127.0.0.1:4175' || origin === 'http://127.0.0.1:4176') {
      response.setHeader('Access-Control-Allow-Origin', origin)
      response.setHeader('Access-Control-Allow-Credentials', 'true')
      response.setHeader('Access-Control-Allow-Headers', 'Content-Type,X-Internal-Assistant-CSRF')
      response.setHeader('Access-Control-Allow-Methods', 'GET,POST,OPTIONS')
    }
    if (request.method === 'OPTIONS') { response.writeHead(204, { 'Cache-Control': 'no-store' }).end(); return }
    if (url.pathname === '/__ci/ledger' && request.method === 'GET') {
      check(request.headers['x-owned-fixture'] === facts.nonce); json(response, 200, counts()); return
    }
    if (url.pathname === '/__ci/control' && request.method === 'POST') {
      check(request.headers['x-owned-fixture'] === facts.nonce)
      const row = await body(request); check(exact(row, ['action'])); ledger.controls++
      if (row.action === 'reset') { check(!heldTurn && !heldLogout); actor = A; mode = 'plain' }
      else if (row.action === 'identity_swap') actor = B
      else if (row.action === 'hold_turn') { check(!heldTurn); mode = 'held' }
      else if (row.action === 'hold_logout') { check(!heldLogout); mode = 'held-logout' }
      else if (row.action === 'release_turn') {
        check(heldTurn); const old = heldTurn; heldTurn = null; ledger.releases++; json(old.response, 200, old.value)
      } else if (row.action === 'release_logout') {
        check(heldLogout); const old = heldLogout; heldLogout = null; json(old, 200, { ok: true })
      } else check(false)
      json(response, 200, counts()); return
    }
    if (request.method === 'GET' && url.pathname === '/health') { json(response, 200, { owned: true }); return }
    if (request.method === 'GET' && url.pathname === '/auth/me') {
      json(response, 200, { id: actor, user_code: 1, email: 'synthetic@example.invalid', role: 'admin', display_name: 'Owned Admin', avatar_url: '', phone: '' }); return
    }
    if (request.method === 'GET' && url.pathname === '/messaging/unread') { json(response, 200, { conversations: 0, entries: 0 }); return }
    if (request.method === 'POST' && url.pathname === '/auth/logout') {
      check(exact(await body(request).catch(() => ({})), [])); ledger.logouts++
      if (mode === 'held-logout') { check(!heldLogout); heldLogout = response } else json(response, 200, { ok: true })
      return
    }
    if (request.method === 'POST' && url.pathname === '/internal/assistant/session') {
      check(origin === 'http://127.0.0.1:4175' || origin === 'http://127.0.0.1:4176')
      check(exact(await body(request), [])); ledger.sessions++
      json(response, 200, { user_id: actor, role: 'admin', csrf_token: (actor === A ? 'a' : 'b').repeat(64), model_enabled: true }); return
    }
    if (request.method === 'POST' && url.pathname === '/internal/assistant/turn') {
      check(origin === 'http://127.0.0.1:4175')
      check(request.headers['x-internal-assistant-csrf'] === (actor === A ? 'a' : 'b').repeat(64))
      const row = await body(request)
      check(exact(row, ['locale', 'message']) && ['en', 'es'].includes(row.locale) && typeof row.message === 'string'
        && row.message === row.message.trim() && Array.from(row.message).length > 0 && Array.from(row.message).length <= 1500)
      ledger.turns++
      if (mode === 'held' || mode === 'held-logout') { check(!heldTurn); heldTurn = { response, value: reply(row.locale) } }
      else json(response, 200, reply(row.locale))
      return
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
      check(['GET', 'HEAD'].includes(request.method))
      const url = new URL(request.url, 'http://127.0.0.1:' + port)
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
const servers = [api, await staticServer('/dashboard-on', 4175), await staticServer('/dashboard-off', 4176)]
api.listen(8918, '127.0.0.1')
const stop = async () => {
  if (stopping) return; stopping = true
  const clean = !heldTurn && !heldLogout && ledger.malformed === 0 && ledger.refused === 0
  if (heldTurn) json(heldTurn.response, 503, { error: 'assistant_canceled' })
  if (heldLogout) json(heldLogout, 503, { error: 'assistant_canceled' })
  await Promise.all(servers.map(server => new Promise(resolve => { server.close(resolve); server.closeIdleConnections() })))
  writeSync(1, 'INTERNAL_ASSISTANT_MOCK_RESULT ' + JSON.stringify({ status: clean ? 'PASS' : 'FAIL', no_pending: clean, malformed: ledger.malformed, refused: ledger.refused, provider_calls: 0, real_authentication: false }) + '\n')
  process.exit(clean ? 0 : 1)
}
for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, stop)
process.on('uncaughtException', () => { writeSync(1, 'INTERNAL_ASSISTANT_MOCK_FAILURE\n'); process.exit(1) })
process.on('unhandledRejection', () => { writeSync(1, 'INTERNAL_ASSISTANT_MOCK_FAILURE\n'); process.exit(1) })
