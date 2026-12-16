// Render the real application against captured Ops responses, in a new browser context.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { chromium } from '../../../frontend/web/node_modules/playwright-core/index.mjs'

export async function checkRestoreBrowser(origin, responses, expected, reports, onStage = () => {}) {
  assert.match(origin, /^http:\/\/127\.0\.0\.1:[0-9]+$/)
  const channel = process.env.RESTORE_BROWSER_CHANNEL
  assert.ok(channel === undefined || ['chrome', 'msedge'].includes(channel), 'Use bundled Chromium or an installed Chrome/Edge channel')
  const session = responses['/api/v1/ops/session']
  const catalog = responses['/api/v1/ops/evaluation-catalog']
  assert.ok(Array.isArray(catalog?.datasets), 'Missing captured evaluation catalog')
  const count = responses['/api/v1/ops/evaluations?page=1'].count
  assert.ok(Number.isInteger(count) && count > 0 && count <= 1000)
  assert.ok(typeof session.user?.username === 'string' && session.user.username)
  const pages = Math.ceil(count / 25)
  const seen = new Set()
  const locations = new Map()
  const ids = Object.keys(expected)
  assert.ok(ids.length > 0 && ids.length <= count)
  const html = ids.filter((id) => expected[id].result_store !== 'database')
  assert.deepEqual(Object.keys(reports).sort(), html.map((id) => `/api/v1/ops/evaluations/${id}/report`).sort())
  for (const id of ids) {
    assert.match(id, /^[a-f0-9-]{36}$/)
    const route = `/api/v1/ops/evaluations/${id}`
    assert.equal(responses[route]?.report_url, route + '/report')
    if (expected[id].result_store === 'database') {
      assert.equal(responses[route].comparison?.schema_version, 2)
      assert.equal(responses[route].execution_spec_sha256, expected[id].execution_spec_sha256)
    } else {
      assert.equal(createHash('sha256').update(reports[route + '/report'].body).digest('hex'), expected[id].report_sha256, 'Captured report hash differs')
    }
  }
  const failures = []
  onStage('LAUNCH')
  const browser = await chromium.launch({ headless: true, ...(channel ? { channel } : {}) })
  const version = browser.version()
  try {
    const context = await browser.newContext({ locale: 'ko-KR', viewport: { width: 1440, height: 1000 } })
    context.setDefaultTimeout(30000)
    context.on('page', (tab) => tab.on('pageerror', () => failures.push('Application or report JavaScript failed')))
    // Playwright 1.63's built-in block script reads navigator.serviceWorker,
    // which throws in an opaque-origin CSP sandbox. Block registration without
    // reading that getter; keep all real page errors fatal.
    await context.addInitScript(() => {
      if ('ServiceWorkerContainer' in globalThis) Object.defineProperty(ServiceWorkerContainer.prototype, 'register', {
        configurable: false, writable: false,
        value: () => Promise.reject(new Error('Service workers are disabled during restore verification')),
      })
    })
    context.on('serviceworker', () => failures.push('A service worker started during restore verification'))
    // The browser may only read this owned Vite server. Never contact real APIs,
    // external links, paid evaluation endpoints or another local listener.
    await context.route('**/*', async (route) => {
      const request = route.request()
      if (new URL(request.url()).origin !== origin || request.method() !== 'GET') {
        failures.push('Browser attempted an external request or a write')
        await route.abort()
      } else await route.continue()
    })
    await context.addCookies([{ name: 'govbiz_session', value: 'restore-proxy-fixture', url: origin, httpOnly: true, sameSite: 'Lax' }])
    const page = await context.newPage()
    page.setDefaultTimeout(30000)
    await page.goto(origin + '/ops/evaluations', { waitUntil: 'domcontentloaded' })
    await page.getByRole('navigation', { name: '운영 메뉴' }).getByText(session.user.username, { exact: true }).waitFor()
    const history = page.getByRole('region', { name: '평가 실행 이력' })
    onStage('LIST')
    for (let number = 1; number <= pages; number++) {
      const rows = responses[`/api/v1/ops/evaluations?page=${number}`].results
      for (const row of rows) {
        await history.locator(`a[href="/ops/evaluations/${row.id}"]`).waitFor()
        assert.ok(!seen.has(row.id), 'Browser listing repeated an evaluation')
        seen.add(row.id)
        locations.set(row.id, number)
      }
      assert.equal(await history.getByRole('list', { name: '평가 실행 목록' }).locator(':scope > li').count(), rows.length)
      if (number < pages) await history.getByRole('button', { name: '다음', exact: true }).click()
    }
    assert.equal(seen.size, count)
    assert.equal(await history.getByRole('button', { name: '다음', exact: true }).isDisabled(), true)
    assert.equal(await page.title(), 'GovBiz · 평가 이력')
    const menu = page.getByRole('navigation', { name: 'LLMOps 작업 메뉴' })
    onStage('BUDGET')
    const [budgetReply] = await Promise.all([
      page.waitForResponse((reply) => reply.url() === origin + '/api/v1/ops/budget/reservations?page=1'),
      menu.getByRole('link', { name: '예산 관리', exact: true }).click(),
    ])
    assert.equal(budgetReply.status(), 200)
    assert.equal((await budgetReply.json()).as_of, responses['/api/v1/ops/budget/reservations?page=1'].as_of)
    await page.getByRole('heading', { name: '예산 관리', exact: true }).waitFor()
    assert.equal(new URL(page.url()).pathname, '/ops/budget')
    await page.getByRole('region', { name: '전체 사용 한도' }).waitFor()
    assert.equal(await page.getByRole('alert').count(), 0, 'Management view contains an error')
    assert.equal(await history.count(), 0, 'List must not remain on the budget page')
    assert.equal(await page.title(), 'GovBiz · 예산 관리')
    onStage('SCHEDULES')
    await menu.getByRole('link', { name: '정기 실행', exact: true }).click()
    await page.getByRole('heading', { name: '정기 실행', exact: true }).waitFor()
    assert.equal(new URL(page.url()).pathname, '/ops/schedules')
    const scheduleSettings = page.getByRole('region', { name: '정기 접수 활성화 설정', exact: true })
    await scheduleSettings.getByRole('combobox', { name: '변경할 정기 접수 상태', exact: true }).waitFor()
    assert.equal(await scheduleSettings.getByRole('combobox', { name: '변경할 정기 접수 상태', exact: true }).inputValue(), 'disabled')
    const unsavedState = scheduleSettings.getByRole('status').filter({ hasText: '변경 내용은 아직 저장되지 않았습니다.' })
    assert.equal(await unsavedState.count(), 0)
    await scheduleSettings.getByRole('combobox', { name: '변경할 정기 접수 상태', exact: true }).selectOption('enabled')
    await unsavedState.waitFor()
    await scheduleSettings.getByRole('combobox', { name: '변경할 정기 접수 상태', exact: true }).selectOption('disabled')
    assert.equal(await unsavedState.count(), 0)
    assert.equal(await scheduleSettings.getByRole('button', { name: '정기 접수 변경 내용 확인', exact: true }).isDisabled(), true)
    const schedules = page.getByRole('region', { name: '정기 평가 계획' })
    assert.equal(await schedules.isVisible(), true)
    assert.equal(await scheduleSettings.isVisible(), true)
    assert.equal(await page.getByRole('tablist', { name: '정기 실행 화면', exact: true }).count(), 0)
    await schedules.getByRole('tab', { name: '새 정기 계획 만들기', exact: true }).click()
    await schedules.getByText('정기 접수: 비활성화', { exact: false }).waitFor()
    if (catalog.datasets.some((item) => item.live_config && item.execution_profiles.live)) {
      await schedules.getByText('설정·예산 점검: 조회 완료 · 부족 조건 있음', { exact: true }).waitFor()
    }
    await page.goto(origin + '/ops/schedules#new-evaluation-schedule', { waitUntil: 'domcontentloaded' })
    const directPlan = page.getByRole('region', { name: '정기 평가 계획' })
    await directPlan.getByRole('tab', { name: '새 정기 계획 만들기', exact: true }).waitFor()
    assert.equal(await directPlan.getByRole('tab', { name: '새 정기 계획 만들기', exact: true }).getAttribute('aria-selected'), 'true')
    assert.equal(await page.getByRole('alert').count(), 0, 'Schedule view contains an error')
    assert.equal(await page.locator('#evaluation-budget').count(), 0, 'Budget must not remain on the schedules page')
    assert.equal((await context.cookies(origin)).find((item) => item.name === 'govbiz_session')?.httpOnly, true)
    for (const id of ids) {
      onStage('DETAIL')
      assert.ok(locations.has(id), 'Expected detail is missing from the browser listing')
      await page.goto(origin + '/ops/evaluations', { waitUntil: 'domcontentloaded' })
      for (let number = 1; number < locations.get(id); number++) {
        const row = responses[`/api/v1/ops/evaluations?page=${number}`].results[0]
        await history.locator(`a[href="/ops/evaluations/${row.id}"]`).waitFor()
        await history.getByRole('button', { name: '다음', exact: true }).click()
      }
      await history.locator(`a[href="/ops/evaluations/${id}"]`).click()
      await page.getByRole('heading', { name: '평가 이력 상세', exact: true }).waitFor()
      await page.locator('summary').getByText('관리자용 기술 정보', { exact: true }).click()
      await page.locator('dd').getByText(id, { exact: true }).waitFor()
      await page.locator('dd').getByText(expected[id].execution_spec_sha256, { exact: true }).waitFor()
      await page.locator('summary').getByText('AI 사용량 보기', { exact: true }).click()
      await page.getByRole('region', { name: '실행 예산 장부' }).getByText('이번 실행은 AI를 새로 호출하지 않았어요.', { exact: false }).waitFor()
      const route = `/api/v1/ops/evaluations/${id}`
      if (responses[route].evaluation_scope === 'fixed-answer-context-only') {
        const review = page.getByRole('region', { name: '응답 검토와 기준 지정' })
        await review.getByRole('button', { name: /^평가 결과·승인·운영 적용 · / }).click()
        await review.getByRole('region', { name: '검토 진행 안내' }).waitFor()
      }
      assert.equal(await page.getByRole('alert').count(), 0, 'Detail view contains an error')
      await page.locator('summary').getByText('보고서와 Prefect 실행 로그 보기', { exact: true }).click()
      const link = page.getByRole('link', { name: '평가 보고서 보기', exact: true })
      onStage('REPORT')
      const viewPath = `/ops/evaluations/${id}/report`
      assert.equal(await link.getAttribute('href'), viewPath)
      assert.equal(await link.getAttribute('target'), '_blank')
      assert.deepEqual((await link.getAttribute('rel')).split(' ').sort(), ['noopener', 'noreferrer'])
      const [view] = await Promise.all([context.waitForEvent('page'), link.click()])
      try {
        await view.getByRole('heading', { name: '평가 보고서', exact: true }).waitFor()
        await view.getByRole('region', { name: '평가 대상' }).getByText(`실행 ID: ${id}`, { exact: true }).waitFor()
        assert.equal(view.url(), origin + viewPath)
        assert.equal(await view.evaluate(() => window.opener === null), true)
        assert.equal(await view.getByRole('region', { name: 'Evidently 원본 차트' }).count(), 0)
        assert.equal(await view.getByRole('link', { name: '원본 차트 새 탭에서 보기 ↗', exact: true }).count(), 0)
        if (responses[route].comparison?.schema_version === 2) {
          await view.getByRole('region', { name: '지표 해설' }).getByRole('heading', { name: '지표 한눈에 보기', exact: true }).waitFor()
        }
        if (expected[id].result_store === 'database') {
          const detail = await view.evaluate(async (path) => (await fetch(path, { cache: 'no-store' })).json(), route)
          assert.deepEqual(detail.comparison, responses[route].comparison)
          assert.equal(await view.getByRole('alert').count(), 0, 'Comparison view contains an error')
          assert.deepEqual(failures, [])
          continue
        }
        // The UI no longer exposes the raw chart. Verify the unmodified API
        // artifact independently; the compact representation is derived.
        const raw = await view.evaluate(async (path) => {
          const response = await fetch(path, { credentials: 'same-origin', cache: 'no-store' })
          const bytes = await response.arrayBuffer()
          const hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), (value) => value.toString(16).padStart(2, '0')).join('')
          return { status: response.status, hash }
        }, route + '/report')
        assert.deepEqual(raw, { status: 200, hash: expected[id].report_sha256 }, 'Original report bytes differ')
        // Open the API directly from this same-origin report page, without
        // reintroducing a product link. This still verifies the browser's real
        // response, sandbox headers, opaque origin and JavaScript failures.
        const [report, reply] = await Promise.all([
          context.waitForEvent('page'),
          context.waitForEvent('response', { predicate: (reply) => reply.url() === origin + route + '/report?view=compact' }),
          view.evaluate((path) => { window.open(path, '_blank', 'noopener,noreferrer') }, route + '/report?view=compact'),
        ])
        try {
          assert.equal(reply.status(), 200)
          for (const [name, value] of Object.entries(reports[route + '/report'].headers)) assert.equal(await reply.headerValue(name), value)
          assert.equal((await reply.body()).toString(), reports[route + '/report'].body + '\n<!-- compact fixture -->', 'Browser received different compact fixture bytes')
          await report.waitForLoadState('load')
          assert.equal(report.url(), origin + route + '/report?view=compact')
          await report.waitForFunction(() => Boolean(document.body?.innerText.trim()), null, { timeout: 30000 })
          const isolation = await report.evaluate(() => {
            const blocked = (read) => { try { read(); return false } catch (error) { return error.name === 'SecurityError' } }
            return { opener: window.opener === null, cookie: blocked(() => document.cookie), storage: blocked(() => localStorage.length) }
          })
          assert.deepEqual(isolation, { opener: true, cookie: true, storage: true }, 'Report sandbox did not isolate the document')
          assert.deepEqual(failures, [])
        } finally {
          await report.close()
        }
        assert.equal(await view.getByRole('alert').count(), 0, 'Report explanation view contains an error')
        assert.deepEqual(failures, [])
      } finally {
        await view.close()
      }
    }
    // Reuse only this isolated context with a fixture member cookie. This checks
    // the UI response to HTTP 403, not real Core login or role verification.
    onStage('MEMBER')
    await context.clearCookies()
    await context.addCookies([{ name: 'govbiz_session', value: 'member-fixture', url: origin, httpOnly: true, sameSite: 'Lax' }])
    await page.reload({ waitUntil: 'domcontentloaded' })
    await page.getByRole('alert').getByText('관리자 계정만 운영 화면을 이용할 수 있습니다.', { exact: false }).waitFor()
    await page.getByRole('button', { name: '연결 다시 확인' }).waitFor()
    assert.equal(await page.getByRole('region', { name: '평가 실행 이력' }).count(), 0)
    assert.equal(await page.getByRole('link', { name: '평가 보고서 보기', exact: true }).count(), 0)
    for (const id of ids) {
      await page.goto(origin + `/ops/evaluations/${id}/report`, { waitUntil: 'domcontentloaded' })
      await page.getByRole('alert').getByText('관리자 계정만 운영 화면을 이용할 수 있습니다.', { exact: false }).waitFor()
      assert.equal(await page.getByRole('region', { name: '평가 대상' }).count(), 0)
      assert.equal(await page.getByRole('link', { name: '원본 차트 새 탭에서 보기 ↗', exact: true }).count(), 0)
      const denied = await page.evaluate(async (route) => {
        const reply = await fetch(route, { credentials: 'same-origin' })
        return { status: reply.status, cache: reply.headers.get('cache-control'), body: await reply.text() }
      }, `/api/v1/ops/evaluations/${id}/report`)
      assert.deepEqual(denied, { status: 403, cache: 'private, no-store', body: '{}' })
      const deniedCompact = await page.evaluate(async (route) => {
        const reply = await fetch(route, { credentials: 'same-origin' })
        return { status: reply.status, cache: reply.headers.get('cache-control'), body: await reply.text() }
      }, `/api/v1/ops/evaluations/${id}/report?view=compact`)
      assert.deepEqual(deniedCompact, { status: 403, cache: 'private, no-store', body: '{}' })
    }
    assert.deepEqual(failures, [])
  } finally {
    await browser.close()
  }
  assert.equal(browser.isConnected(), false)
  return {
    status: 'PASS', response_source: 'captured_restore_http', browser_version: version,
    listed_run_count: count, pages_verified: pages, budget_view_verified: true,
    details_verified: ids.length, report_documents_verified: ids.length,
    report_sandbox_verified: html.length > 0, report_denials_verified: ids.length,
    denied_view_verified: true, browser_rendered: true, browser_closed: true,
  }
}
