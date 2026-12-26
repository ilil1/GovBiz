import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { extname, join } from 'node:path'
import test from 'node:test'
import { checkWeb } from '../../eks/scripts/web_browser.mjs'

const sha = 'a'.repeat(40)
const dist = new URL('../../../frontend/web/dist/', import.meta.url)
const source = { sourceCode: 'BIZINFO', sourceName: '기업마당', searchState: 'SEARCHABLE',
  programCount: 8, indexReady: true, lastSuccessfulSyncAt: null, lastFailedSyncAt: null }

// Serve the compiled React app, with anonymous public data only. No EKS/Vercel or model calls.
async function fixture(t) {
  const index = await readFile(new URL('index.html', dist), 'utf8')
  const directory = await mkdtemp(join(tmpdir(), 'govbiz-web-'))
  const state = { sha, inject: '', requests: [], headers: [], status: 200 }
  const server = createServer(async (req, res) => {
    const path = new URL(req.url, 'http://localhost').pathname
    state.requests.push([req.method, path])
    state.headers.push(req.headers)
    if (state.redirect && path === '/login') {
      res.writeHead(302, { Location: state.redirect }).end()
      return
    }
    if (path.startsWith('/api/') && state.apiError) {
      res.writeHead(state.apiError).end()
      return
    }
    if (path === '/' || path === '/login') {
      res.writeHead(state.status, { 'Content-Type': 'text/html; charset=utf-8' })
      res.end(index.replace('</head>', '<meta name="govbiz-release" content="' + state.sha + '"></head>')
        .replace('</body>', state.inject + '</body>'))
    } else if (path === '/api/v1/auth/me') {
      res.writeHead(401, { 'Content-Type': 'application/json' })
      res.end('{"code":"AUTHENTICATION_REQUIRED"}')
    } else if (path === '/api/v1/slow') {
      setTimeout(() => res.writeHead(401).end(), 1200)
    } else if (path === '/api/v1/plan-usage') {
      res.writeHead(200, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ plan: null, items: [
        { feature: 'AI_SEARCH', period: 'DAY', limit: 3, used: 0, resetsAt: '2030-01-01T00:00:00+09:00' },
      ] }))
    } else if (path === '/api/v1/support-programs/readiness') {
      res.writeHead(200, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ ...source, sources: [source] }))
    } else if (/^\/assets\/[\w.-]+$/.test(path)) {
      const types = { '.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2', '.svg': 'image/svg+xml' }
      res.setHeader('Content-Type', types[extname(path)] ?? 'application/octet-stream')
      res.end(await readFile(new URL(path.slice(1), dist)))
    } else if (path === '/favicon.svg') {
      res.writeHead(204).end()
    } else {
      t.diagnostic('No public fixture for ' + path)
      res.writeHead(404).end()
    }
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(async () => {
    server.close()
    await rm(directory, { recursive: true, force: true })
  })
  const origin = 'http://127.0.0.1:' + server.address().port
  return { state, directory, origin,
    run: (phase, options = {}) => checkWeb({ phase, origin, directory, sha, timeout: 3000, ...options }) }
}

test('candidate loads the staged build and reads only anonymous API data from the public host', async t => {
  const live = await fixture(t)
  const staged = await fixture(t)
  live.state.sha = 'b'.repeat(40)
  staged.state.apiError = 403 // Vercel middleware accepts the production origin only.
  // Make the real app request /auth/me even though its session has expired.
  staged.state.inject = '<script>document.cookie="test=private";localStorage.setItem("govbiz.hasSession","1")</script>'
  const report = await staged.run('candidate', { apiOrigin: live.origin, protectionSecret: 'test-secret' })
  assert.equal(report.passed, true, JSON.stringify(report.results))
  assert.equal(report.origin, staged.origin)
  assert.deepEqual(report.results.map(row => row.id).sort(), ['home-desktop', 'home-mobile', 'login-desktop', 'login-mobile'])
  assert.ok(report.results.every(row => row.observedSha === sha && row.captured))
  assert.ok(staged.state.requests.every(([method, path]) => method === 'GET' && !path.startsWith('/api/')))
  assert.ok(staged.state.headers.every(h => h['x-vercel-protection-bypass'] === 'test-secret'))
  assert.ok(live.state.requests.every(([method]) => method === 'GET'))
  assert.deepEqual([...new Set(live.state.requests.map(([, path]) => path))].sort(),
    ['/api/v1/auth/me', '/api/v1/plan-usage', '/api/v1/support-programs/readiness'])
  assert.ok(live.state.headers.every(h => !h.cookie && !h.authorization && !h['x-vercel-protection-bypass']))
  assert.doesNotMatch(await readFile(join(staged.directory, 'candidate/report.json'), 'utf8'), /test-secret/)
  assert.ok((await readFile(join(staged.directory, 'candidate/login-mobile.png'))).length > 0)
})

test('candidate rejects a wrong build, browser errors, broken controls and failed public requests', async t => {
  const live = await fixture(t)
  const staged = await fixture(t)
  live.state.apiError = 503
  staged.state.sha = 'c'.repeat(40)
  staged.state.inject = '<style>body{min-width:1600px} input[type=email]{opacity:0!important}</style>' +
    '<script>console.error("private-123"); fetch("/api/v1/private"); fetch("/api/v1/plan-usage", {method:"POST"})</script>'
  const report = await staged.run('candidate', { apiOrigin: live.origin })
  assert.equal(report.passed, false)
  for (const issue of ['revision', 'controls', 'HTTP 503', 'console.error', 'overflow', 'unexpected request']) {
    assert.ok(report.results.some(row => row.issues.includes(issue)), JSON.stringify(report.results))
  }
  assert.ok(live.state.requests.every(([method, path]) => method === 'GET' && path !== '/api/v1/private'))
  assert.ok(staged.state.requests.every(([method, path]) => method === 'GET' && !path.startsWith('/api/')))
  assert.doesNotMatch(await readFile(join(staged.directory, 'candidate/report.json'), 'utf8'), /private-123/)
})

test('candidate never follows a redirect with the protection header', async t => {
  const live = await fixture(t)
  const staged = await fixture(t)
  staged.state.redirect = live.origin + '/login'
  const report = await staged.run('candidate', { apiOrigin: live.origin, protectionSecret: 'test-secret' })
  assert.equal(report.passed, false)
  assert.ok(report.results.filter(row => row.id.startsWith('login')).every(row => row.issues.includes('navigation')))
  assert.ok(live.state.requests.every(([, path]) => path !== '/login'))
  assert.ok(live.state.headers.every(h => !h['x-vercel-protection-bypass']))
})

test('candidate CLI fails closed for missing, public, local or untrusted addresses', () => {
  for (const url of ['', 'https://govbiz.vercel.app', 'http://127.0.0.1:5000', 'https://example.com',
    'https://govbiz-test.vercel.app?token=hidden', 'https://govbiz-test.vercel.app.other.test']) {
    const result = spawnSync(process.execPath, [
      'infrastructure/eks/scripts/web_browser.mjs', 'candidate', tmpdir(),
    ], { cwd: new URL('../../../', import.meta.url), encoding: 'utf8', timeout: 5000,
      env: { ...process.env, SOURCE_SHA: sha, DEPLOYMENT_URL: url } })
    assert.equal(result.status, 1)
    assert.match(result.stderr, /Invalid Vercel candidate URL/)
    assert.doesNotMatch(result.stderr, /token=hidden/)
  }
})

test('real public UI on desktop and mobile, changed pixels and clean login comparison', async t => {
  const { state, directory, run } = await fixture(t)
  state.sha = '' // First deployment following a release without the new marker.
  const before = await run('before')
  assert.equal(before.results.length, 4)
  assert.ok(before.results.every(row => !row.issues.length), JSON.stringify(before.results))
  state.sha = sha
  state.inject = '<script>if (location.pathname === "/") document.body.insertAdjacentHTML("beforeend", ' +
    "'<div style=\"position:fixed;inset:0 auto auto 0;width:100px;height:100px;background:red;z-index:9999\"></div>')</script>"
  const after = await run('after')
  assert.equal(after.passed, true, JSON.stringify(after.results))
  assert.ok(after.results.every(row => row.observedSha === sha))
  assert.deepEqual(after.results.map(row => row.id).sort(), ['home-desktop', 'home-mobile', 'login-desktop', 'login-mobile'])
  for (const row of after.results) {
    if (row.id.startsWith('home')) assert.ok(row.changedPixels >= 9900)
    else assert.equal(row.changedPixels, 0)
    for (const phase of ['before', 'after', 'diff']) {
      const png = await readFile(join(directory, phase, row.id + '.png'))
      assert.equal(png.toString('ascii', 1, 4), 'PNG')
    }
  }
  assert.ok(state.requests.every(([method]) => method === 'GET'))
})

test('failed old site does not prevent a fix, after checks still run without a usable baseline', async t => {
  const { state, run } = await fixture(t)
  state.status = 503
  const before = await run('before')
  assert.ok(before.results.every(row => row.issues.includes('HTTP 503')))
  state.status = 200
  const after = await run('after')
  assert.equal(after.passed, true, JSON.stringify(after.results))
  assert.ok(after.results.every(row => row.changedPixels === null))
})

test('console, uncaught errors, wrong SHA, hidden form and horizontal overflow fail without leaking messages', async t => {
  const { state, run, directory } = await fixture(t)
  state.sha = 'b'.repeat(40)
  state.inject = '<style>body{min-width:1600px} input[type=password]{opacity:0!important}</style>' +
    '<script>console.error("private-123"); throw Error("private-456")</script>'
  const after = await run('after')
  assert.equal(after.passed, false)
  for (const row of after.results) {
    for (const issue of ['console.error', 'pageerror', 'revision', 'overflow']) {
      assert.ok(row.issues.includes(issue), JSON.stringify(row))
    }
    if (row.id.startsWith('login')) assert.ok(row.issues.includes('controls'))
  }
  const report = await readFile(join(directory, 'after/report.json'), 'utf8')
  assert.doesNotMatch(report, /private-/)
})

test('waits for slow public requests and only exempts the anonymous session 401', async t => {
  const { state, run } = await fixture(t)
  state.inject = '<script>fetch("/api/v1/slow")</script>'
  const after = await run('after')
  assert.equal(after.passed, false)
  assert.ok(after.results.every(row => row.issues.includes('HTTP 401')), JSON.stringify(after.results))
})
