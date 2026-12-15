// Browser login against the caller's owned Core/Ops Vite server. No response replay.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from '../../../frontend/web/node_modules/playwright-core/index.mjs'

// Match comparison_bytes in the evaluation contract, including 1.0 vs 1.
// Use the actual response text so the browser cannot round numbers first.
export function comparisonHash(text) {
  const { comparison } = JSON.parse(text, (_key, value, context) => {
    if (typeof value === 'number') return JSON.rawJSON(context.source)
    if (!value || typeof value !== 'object' || Array.isArray(value)) return value
    return Object.fromEntries(Object.keys(value).sort().map((key) => [key, value[key]]))
  })
  assert.ok(comparison && typeof comparison === 'object')
  const bytes = JSON.stringify(comparison).replace(/[\x7f-\uffff]/g, (ch) => '\\u' + ch.charCodeAt(0).toString(16).padStart(4, '0'))
  return createHash('sha256').update(bytes).digest('hex')
}

export async function checkBrowserLogin({ origin, email, password, expected }, progress = () => {}) {
  assert.ok(typeof origin === 'string' && /^http:\/\/(127\.0\.0\.1|localhost):[0-9]{4,5}$/.test(origin), 'Use an owned loopback Vite server')
  assert.ok(Number(new URL(origin).port) >= 1024 && Number(new URL(origin).port) <= 65535)
  assert.ok(typeof email === 'string' && email.length <= 254 && email.includes('@'), 'Missing test login identity')
  assert.ok(typeof password === 'string' && password.length > 0 && password.length <= 4096, 'Missing test login password')
  const ids = Object.keys(expected)
  assert.ok(ids.length > 0 && ids.length <= 10)
  for (const id of ids) {
    assert.match(id, /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/)
    assert.match(expected[id].execution_spec_sha256, /^[a-f0-9]{64}$/)
    assert.match(expected[id].comparison_sha256 ?? expected[id].report_sha256, /^[a-f0-9]{64}$/)
  }
  const channel = process.env.RESTORE_BROWSER_CHANNEL
  assert.ok(channel === undefined || ['chrome', 'msedge'].includes(channel))
  progress('LAUNCH')
  const browser = await chromium.launch({ headless: true, ...(channel ? { channel } : {}) })
  const version = browser.version()
  let context
  let listedRunCount, pagesVerified = 0
  const failures = []
  const writes = []
  try {
    context = await browser.newContext({ locale: 'ko-KR', serviceWorkers: 'block' })
    context.setDefaultTimeout(30000)
    context.on('page', (page) => page.on('pageerror', () => failures.push('Application JavaScript failed')))
    await context.route('**/*', async (route) => {
      const request = route.request(), url = new URL(request.url())
      const login = request.method() === 'POST' && url.pathname === '/api/v1/auth/login'
      const logout = request.method() === 'POST' && url.pathname === '/api/v1/auth/logout'
      let valid = url.origin === origin && (request.method() === 'GET' || (!url.search && (login || logout)))
      if (login) {
        try {
          const body = request.postDataJSON()
          valid &&= body.email === email && body.password === password && body.rememberMe === false
        } catch { valid = false }
      }
      if (!valid) {
        failures.push('Browser attempted an external request or an unauthorized write')
        await route.abort()
      } else {
        if (request.method() !== 'GET') writes.push(url.pathname)
        await route.continue()
      }
    })
    assert.equal((await context.cookies()).length, 0)
    const page = await context.newPage()
    progress('LOGIN_FORM')
    await page.goto(origin + '/ops/evaluations', { waitUntil: 'domcontentloaded' })
    const form = page.getByRole('form', { name: '로그인', exact: true })
    await form.waitFor()
    assert.equal(new URL(page.url()).searchParams.get('next'), '/ops/evaluations')
    await form.getByLabel('이메일', { exact: true }).fill(email)
    await form.getByLabel('비밀번호', { exact: true }).fill(password)
    progress('PASSWORD_LOGIN')
    const [login] = await Promise.all([
      page.waitForResponse((reply) => reply.url() === origin + '/api/v1/auth/login' && reply.request().method() === 'POST'),
      form.getByRole('button', { name: '이메일로 로그인', exact: true }).click(),
    ])
    assert.equal(login.status(), 200, 'Core password login failed')
    const account = (await login.json()).account
    assert.ok(account?.email === email && account.role === 'ADMIN', 'Core login identity differs')
    const cookie = (await context.cookies(origin)).find((item) => item.name === 'govbiz_session')
    assert.ok(cookie?.httpOnly && cookie.path === '/' && cookie.sameSite === 'Lax', 'Core session cookie is missing or unsafe')
    assert.ok((await login.headerValue('set-cookie'))?.includes('govbiz_session='), 'Login did not issue a session cookie')
    progress('SESSION')
    await page.getByRole('navigation', { name: '운영 메뉴' }).getByText(email, { exact: true }).waitFor()
    const read = (path) => page.evaluate(async (target) => {
      const reply = await fetch(target, { credentials: 'same-origin', cache: 'no-store' })
      return { status: reply.status, body: await reply.json() }
    }, path)
    progress('IDENTITY')
    const core = await read('/api/v1/admin/session')
    const ops = await read('/api/v1/ops/session')
    assert.ok(core.status === 200 && core.body.email === email && core.body.role === 'ADMIN' && Number.isInteger(core.body.accountId), 'Core admin session differs')
    assert.ok(ops.status === 200 && ops.body.user?.id === 'core:' + core.body.accountId && ops.body.user.username === email, 'Ops did not authenticate the Core principal')
    assert.ok(ops.body.live_enabled === false, 'Browser verification requires disabled paid evaluation')
    progress('CATALOG')
    const catalog = await read('/api/v1/ops/evaluation-catalog')
    assert.ok(catalog.status === 200 && Array.isArray(catalog.body.datasets), 'Evaluation catalog is unavailable')
    progress('RELOAD')
    await page.reload({ waitUntil: 'domcontentloaded' })
    await page.getByRole('navigation', { name: '운영 메뉴' }).getByText(email, { exact: true }).waitFor()
    const history = page.getByRole('region', { name: '평가 실행 이력' })
    const locations = new Map(), listings = []
    progress('LIST')
    for (let number = 1; ; number++) {
      const listed = await read(`/api/v1/ops/evaluations?page=${number}`)
      assert.equal(listed.status, 200, 'Evaluation page is unavailable')
      if (number === 1) {
        listedRunCount = listed.body.count
        assert.ok(Number.isInteger(listedRunCount) && listedRunCount >= ids.length && listedRunCount <= 1000, 'Invalid evaluation count')
      }
      assert.equal(listed.body.count, listedRunCount, 'Evaluation count changed during pagination')
      const pages = Math.ceil(listedRunCount / 25), rows = listed.body.results
      assert.ok(Array.isArray(rows) && rows.length === Math.min(25, listedRunCount - (number - 1) * 25), 'Evaluation page is incomplete')
      // Validate links but construct the route ourselves; never follow arbitrary API URLs.
      assert.ok(listed.body.next === (number < pages ? origin + `/api/v1/ops/evaluations?page=${number + 1}` : null), 'Evaluation pagination link differs')
      for (const row of rows) {
        assert.match(row.id, /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/)
        assert.ok(!locations.has(row.id), 'Evaluation pagination repeated a row')
        locations.set(row.id, number)
        if (ids.includes(row.id)) assert.ok(row.status === 'COMPLETED' && row.execution_spec_sha256 === expected[row.id].execution_spec_sha256, 'Expected evaluation differs')
        await history.locator(`a[href="/ops/evaluations/${row.id}"]`).waitFor()
      }
      assert.equal(await history.getByRole('list', { name: '평가 실행 목록', exact: true }).locator(':scope > li').count(), rows.length, 'Rendered evaluation page differs')
      listings.push(rows)
      pagesVerified++
      const next = history.getByRole('button', { name: '다음', exact: true })
      assert.equal(await next.isDisabled(), number === pages, 'Evaluation next button differs')
      if (number === pages) break
      await next.click()
    }
    assert.equal(locations.size, listedRunCount)
    for (const id of ids) assert.ok(locations.has(id), 'Expected evaluation is absent')
    for (const id of ids) {
      progress('DETAIL')
      await page.goto(origin + '/ops/evaluations', { waitUntil: 'domcontentloaded' })
      for (let number = 1; number < locations.get(id); number++) {
        await history.locator(`a[href="/ops/evaluations/${listings[number - 1][0].id}"]`).waitFor()
        await history.getByRole('button', { name: '다음', exact: true }).click()
      }
      await history.locator(`a[href="/ops/evaluations/${id}"]`).click()
      await page.getByRole('heading', { name: '평가 이력 상세', exact: true }).waitFor()
      await page.locator('summary').getByText('관리자용 기술 정보', { exact: true }).click()
      await page.locator('dd').getByText(id, { exact: true }).waitFor()
      await page.locator('dd').getByText(expected[id].execution_spec_sha256, { exact: true }).waitFor()
      await page.locator('summary').getByText('AI 사용량 보기', { exact: true }).click()
      await page.getByRole('region', { name: '실행 예산 장부' }).getByText('이번 실행은 AI를 새로 호출하지 않았어요.', { exact: false }).waitFor()
      const reportPath = `/api/v1/ops/evaluations/${id}/report`
      await page.locator('summary').getByText('보고서와 Prefect 실행 로그 보기', { exact: true }).click()
      const reportLink = page.getByRole('link', { name: '평가 보고서 보기', exact: true })
      assert.equal(await reportLink.getAttribute('href'), `/ops/evaluations/${id}/report`)
      assert.equal(await reportLink.getAttribute('target'), '_blank')
      assert.deepEqual((await reportLink.getAttribute('rel')).split(' ').sort(), ['noopener', 'noreferrer'])
      progress('REPORT')
      const report = await page.evaluate(async (path) => {
        const reply = await fetch(path, { credentials: 'same-origin', cache: 'no-store' })
        const bytes = await reply.arrayBuffer()
        const hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), (value) => value.toString(16).padStart(2, '0')).join('')
        return { status: reply.status, hash, csp: reply.headers.get('content-security-policy'), cache: reply.headers.get('cache-control') }
      }, reportPath)
      if (expected[id].comparison_sha256) {
        assert.equal(report.status, 410, 'Retired HTML endpoint must stay unavailable')
        const [view] = await Promise.all([context.waitForEvent('page'), reportLink.click()])
        try {
          await view.getByRole('region', { name: '평가 대상' }).getByText(`실행 ID: ${id}`, { exact: true }).waitFor()
          await view.getByRole('heading', { name: '지표 한눈에 보기', exact: true }).waitFor()
          assert.equal(await view.evaluate(() => window.opener === null), true)
          const detail = await view.evaluate(async (path) => {
            const reply = await fetch(path, { credentials: 'same-origin', cache: 'no-store' })
            return { status: reply.status, cache: reply.headers.get('cache-control'), text: await reply.text() }
          }, `/api/v1/ops/evaluations/${id}`)
          assert.ok(detail.status === 200 && detail.cache?.includes('no-store'))
          assert.equal(comparisonHash(detail.text), expected[id].comparison_sha256)
        } finally {
          await view.close()
        }
      } else {
        assert.ok(report.status === 200 && report.hash === expected[id].report_sha256, 'Actual Ops report bytes differ')
        assert.ok(report.csp?.includes('sandbox allow-scripts;') && report.cache?.includes('no-store'), 'Actual report security headers differ')
      }
      assert.equal(await page.getByRole('alert').count(), 0, 'Management detail contains an error')
    }
    progress('LOGOUT')
    const [logout] = await Promise.all([
      page.waitForResponse((reply) => reply.url() === origin + '/api/v1/auth/logout' && reply.request().method() === 'POST'),
      page.getByRole('navigation', { name: '운영 메뉴' }).getByRole('button', { name: '로그아웃', exact: true }).click(),
    ])
    assert.equal(logout.status(), 204, 'Core logout failed')
    await form.waitFor()
    assert.ok(!(await context.cookies(origin)).some((item) => item.name === 'govbiz_session'), 'Core session cookie survived logout')
    const protectedPaths = [
      '/api/v1/admin/session', '/api/v1/ops/evaluation-catalog',
      ...listings.map((_, index) => `/api/v1/ops/evaluations?page=${index + 1}`),
      ...ids.flatMap((id) => ['', '/budget', '/report'].map((suffix) => `/api/v1/ops/evaluations/${id}${suffix}`)),
    ]
    const status = (path) => page.evaluate(async (target) => (await fetch(target, { credentials: 'same-origin', cache: 'no-store' })).status, path)
    progress('ANONYMOUS')
    for (const path of protectedPaths) assert.equal(await status(path), 401, 'Protected read remained available after logout')
    await page.goto(origin + '/ops/evaluations', { waitUntil: 'domcontentloaded' })
    await form.waitFor()
    assert.equal(await history.count(), 0)
    // Reuse only this test's server-issued cookie, in memory, after logout.
    // Anonymous 401 alone does not prove that the server revoked the session.
    progress('REVOKED_SESSION')
    try {
      await context.addCookies([cookie])
      assert.ok((await context.cookies(origin)).some((item) => item.name === cookie.name && item.value === cookie.value), 'Revoked test cookie was not attached')
      for (const path of protectedPaths) assert.equal(await status(path), 401, 'Revoked session remained usable after logout')
    } finally { await context.clearCookies() }
    assert.deepEqual(writes, ['/api/v1/auth/login', '/api/v1/auth/logout'])
    assert.deepEqual(failures, [])
  } finally {
    try {
      // Also revoke the issued session after a failed UI check. No cookie injection.
      if (context && (await context.cookies(origin)).some((item) => item.name === 'govbiz_session')) {
        const reply = await context.request.post(origin + '/api/v1/auth/logout', { headers: { Origin: origin }, timeout: 10000 })
        assert.equal(reply.status(), 204, 'Failed to clean up the test login session')
      }
    } finally { await browser.close() }
  }
  assert.equal(browser.isConnected(), false)
  return {
    status: 'PASS', response_source: 'core_ops_http', browser_version: version,
    password_login_verified: true, httponly_cookie_received: true, core_ops_identity_verified: true,
    listed_run_count: listedRunCount, pages_verified: pagesVerified, pagination_complete: true,
    reload_verified: true, details_verified: ids.length, reports_verified: ids.length,
    logout_verified: true, unauthorized_after_logout: true, revoked_session_rejected: true, browser_closed: true,
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  let phase = 'INPUT'
  try {
    const chunks = []
    let size = 0
    for await (const chunk of process.stdin) {
      size += chunk.length
      assert.ok(size <= 65536, 'Browser login input exceeds limit')
      chunks.push(chunk)
    }
    process.stdout.write(JSON.stringify(await checkBrowserLogin(JSON.parse(Buffer.concat(chunks).toString('utf8')), (stage) => { phase = stage })))
  } catch {
    // Playwright diagnostics can contain form values; never publish them from CI.
    process.stderr.write(`BRIDGE_BROWSER_LOGIN_FAILED_${phase}\n`)
    process.exitCode = 1
  }
}
