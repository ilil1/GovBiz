// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MonitoringOverview } from './MonitoringOverview'
import { MonitoringDemoProvider } from './MonitoringDemoContext'
import { DailyTrend } from './DailyTrend'

const fixtures = vi.hoisted(() => ({ cost: vi.fn() }))
vi.mock('../../../app/appContainer', () => ({ appContainer: { resolve: () => ({ execute: fixtures.cost }) } }))
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })

beforeEach(() => {
  fixtures.cost.mockReset().mockImplementation(async (from: string, to: string) => ({
    from, to, totals: { calls: 5, unpricedCalls: 0, incompleteUsageCalls: 0, estimatedUsd: '0.012346' },
    krwPerUsd: null, byModel: [],
  }))
  vi.stubGlobal('fetch', vi.fn(async (input: string) => {
    const url = new URL(input, 'http://localhost')
    const from = url.searchParams.get('from'); const to = url.searchParams.get('to')
    if (url.pathname.endsWith('/jobs')) return json({ from, to, scope: 'stored-ai-jobs', features: [
      { feature: 'APPLICATION_DOCUMENT', total: 12, queued: 1, running: 1, succeeded: 9, failed: 1, interrupted: 0, unknown: 0 },
    ] })
    if (url.pathname.endsWith('/daily')) return json({ from, to, scope: 'core-http-requests', days: [
      { date: to, features: [{ feature: 'AI_SEARCH', total: 20, success: 18, accepted: 0, clientErrors: 0, serverErrors: 2, other: 0, latencySamples: 20 }] },
    ] })
    if (url.pathname.endsWith('/ai-request-metrics')) return json({ from, to, scope: 'core-http-requests', features: [
      { feature: 'AI_SEARCH', total: 20, success: 18, accepted: 0, clientErrors: 0, serverErrors: 2, other: 0, latencySamples: 20 },
    ] })
    if (url.pathname.endsWith('/trace-metrics')) {
      const start = Date.parse(url.searchParams.get('from_time')!)
      const end = Date.parse(url.searchParams.get('to_time')!)
      const days = Array.from({ length: (end - start) / 86_400_000 }, (_, index) => ({ date: new Date(start + index * 86_400_000).toISOString().slice(0, 10), errors: 0 }))
      return json({ from_time: url.searchParams.get('from_time'), to_time: url.searchParams.get('to_time'), environment: url.searchParams.get('environment'), scope: 'observed-root-traces', results: ['search.total', 'evidence.total', 'assistant.total', 'combination.total'].map((name) => ({ name, observed: 0, completed: 0, in_progress: 0, errors: 0, daily_errors: days })) })
    }
    if (url.pathname.endsWith('/model-trace-metrics')) return json({
      from_time: url.searchParams.get('from_time'), to_time: url.searchParams.get('to_time'),
      environment: url.searchParams.get('environment'), scope: 'observed-model-generations',
      results: [
        { feature: 'combination.model', model: 'example', observed: 4, completed: 3, errors: 1, warnings: 0, timeouts: 0, timeout_unknown: 0, in_progress: 1 },
        { feature: 'application.model', model: 'example', observed: 1, completed: 1, errors: 0, warnings: 0, timeouts: 0, timeout_unknown: 0, in_progress: 0 },
        { feature: 'gov_agent.model', model: 'example', observed: 1, completed: 1, errors: 0, warnings: 0, timeouts: 0, timeout_unknown: 0, in_progress: 0 },
        { feature: 'search.conversation.model', model: 'example', observed: 1, completed: 1, errors: 0, warnings: 0, timeouts: 0, timeout_unknown: 0, in_progress: 0 },
        { feature: 'assistant.classification.model', model: 'example', observed: 1, completed: 1, errors: 0, warnings: 0, timeouts: 0, timeout_unknown: 0, in_progress: 0 },
      ],
    })
    return json({}, 404)
  }))
})
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals() })
const mount = () => render(<MemoryRouter><MonitoringOverview onExpired={vi.fn()} /></MemoryRouter>)

it('오늘 요청을 불러오는 동안 다른 카드와 같은 문구와 크기로 표시한다', () => {
  mount()
  const today = screen.getByRole('region', { name: '오늘의 요청 현황' })
  const request = screen.getByRole('link', { name: /요청 응답/ })
  const todayLoading = within(today).getByRole('status')
  const requestLoading = within(request).getByText('불러오는 중…')
  expect(todayLoading.textContent).toBe('불러오는 중…')
  expect(todayLoading.className).toBe(requestLoading.className)
})

it('첫 화면에서 실제 집계·기간과 상세 페이지 진입을 보여준다', async () => {
  mount()
  const request = await screen.findByRole('link', { name: /요청 응답/ })
  await waitFor(() => expect(request.textContent).toContain('2건'))
  expect(request.textContent).toContain('정상 응답 18건 · 서버 오류 2건')
  expect(request.querySelector('strong')?.textContent).toBe('20건')
  expect(request.getAttribute('href')).toBe('/ops/usage/requests?view=responses')
  expect(request.textContent).toContain('응답 현황 보기')
  expect(screen.getAllByRole('link', { name: '요청 통계 보기' }).every((link) => link.getAttribute('href') === '/ops/usage/requests')).toBe(true)
  expect((await screen.findByRole('link', { name: /수집된 모델 실행 오류/ })).textContent).toContain('1건')
  expect(screen.getByRole('link', { name: /수집된 모델 실행 오류/ }).textContent).toContain('수집 8건')
  expect(screen.getByRole('link', { name: /수집된 모델 실행 오류/ }).textContent).toContain('최근 24시간')
  expect(screen.getByRole('link', { name: /완료된 작업/ }).textContent).toContain('9건')
  expect(screen.getByRole('link', { name: /완료된 작업/ }).getAttribute('href')).toBe('/ops/usage/jobs')
  expect(screen.getByRole('link', { name: /앱 기록 추정 비용/ }).textContent).toContain('$0.012346')
  expect(screen.getByRole('link', { name: /앱 기록 추정 비용/ }).getAttribute('href')).toBe('/ops/usage/costs')
  const trend = screen.getByRole('region', { name: '날짜별 요청 추세' })
  expect(await within(trend).findByText('20건')).toBeTruthy()
  expect(within(within(trend).getByText('날짜별 수치 보기').closest('details')!).getAllByText('미기록')).toHaveLength(13)
  expect(screen.queryByText(/모델 실행 오류가 반드시 제공자 장애를 뜻하지는 않습니다/)).toBeNull()
  const urls = vi.mocked(globalThis.fetch).mock.calls.map(([input]) => new URL(String(input), 'http://localhost'))
  const jobQuery = urls.find((url) => url.pathname.endsWith('/jobs'))!
  expect(jobQuery.searchParams.get('from')).toBe(jobQuery.searchParams.get('to'))
  expect(jobQuery.searchParams.get('to')).toBe(new Date().toISOString().slice(0, 10))
  const modelQuery = urls.find((url) => url.pathname.endsWith('/model-trace-metrics'))!
  expect(Date.parse(modelQuery.searchParams.get('to_time')!) - Date.parse(modelQuery.searchParams.get('from_time')!)).toBe(86_400_000)
})

it('지표 설명은 도움말을 눌렀을 때만 보이고 수치와 조회 상태는 유지된다', async () => {
  mount()
  const request = await screen.findByRole('link', { name: /요청 응답/ })
  await waitFor(() => expect(request.textContent).toContain('2건'))
  const calls = vi.mocked(globalThis.fetch).mock.calls.length
  const help = screen.getByRole('button', { name: '주요 현황 도움말' })
  expect(help.getAttribute('aria-expanded')).toBe('false')
  expect(screen.queryByText(/모델 실행 오류가 반드시 제공자 장애를 뜻하지는 않습니다/)).toBeNull()
  help.focus()
  expect(document.activeElement).toBe(help)
  fireEvent.click(help)
  expect(help.getAttribute('aria-expanded')).toBe('true')
  expect(screen.getByText(/모델 실행 오류가 반드시 제공자 장애를 뜻하지는 않습니다/)).toBeTruthy()
  expect(request.textContent).toContain('2건')
  expect(vi.mocked(globalThis.fetch)).toHaveBeenCalledTimes(calls)
  fireEvent.click(help)
  expect(help.getAttribute('aria-expanded')).toBe('false')
  expect(screen.queryByText(/모델 실행 오류가 반드시 제공자 장애를 뜻하지는 않습니다/)).toBeNull()
})

it('개별 조회 실패는 다른 수치를 가리지 않고 재조회할 수 있다', async () => {
  const original = globalThis.fetch
  let failed = true
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => failed && input.includes('/ai-request-metrics?')
    ? Promise.resolve(json({}, 503)) : original(input, init)))
  mount()
  await waitFor(() => expect(screen.getByRole('link', { name: /요청 응답/ }).textContent).toContain('조회 실패'))
  expect(await within(screen.getByRole('region', { name: '오늘의 요청 현황' })).findByText('20건')).toBeTruthy()
  expect((await screen.findByRole('link', { name: /완료된 작업/ })).textContent).toContain('9건')
  failed = false
  fireEvent.click(screen.getByRole('button', { name: '현황 새로고침' }))
  await waitFor(() => expect(screen.getByRole('link', { name: /요청 응답/ }).textContent).toContain('2건'))
})

it('예시 데이터는 실제 네트워크를 사용하지 않고 상세 주소에도 유지한다', async () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><MonitoringDemoProvider enabled><MonitoringOverview onExpired={vi.fn()} /></MonitoringDemoProvider></MemoryRouter>)
  expect(screen.queryByText('예시 데이터 · 실제 운영 현황이 아닙니다.')).toBeNull()
  await waitFor(() => expect(screen.getByRole('link', { name: /요청 응답/ }).textContent).toMatch(/정상 응답 [\d,]+건 · 서버 오류 [\d,]+건/))
  expect(screen.getByRole('link', { name: /요청 응답/ }).getAttribute('href')).toBe('/ops/usage/requests?example=1&view=responses')
  expect(screen.getByRole('link', { name: /완료된 작업/ }).getAttribute('href')).toBe('/ops/usage/jobs?example=1')
  expect(screen.getAllByRole('link', { name: '요청 통계 보기' }).every((link) => link.getAttribute('href') === '/ops/usage/requests?example=1')).toBe(true)
  expect(screen.getByRole('link', { name: /앱 기록 추정 비용/ }).getAttribute('href')).toBe('/ops/usage/costs?example=1')
  expect(screen.queryByRole('link', { name: '개별 실행 조사' })).toBeNull()
  expect(fetch).not.toHaveBeenCalled()
})

it('예시 요청 추세의 14일 막대가 날짜별로 다른 높이로 표시된다', async () => {
  vi.stubGlobal('fetch', vi.fn())
  render(<MemoryRouter><MonitoringDemoProvider enabled><MonitoringOverview onExpired={vi.fn()} /></MonitoringDemoProvider></MemoryRouter>)
  const chart = await screen.findByRole('img', { name: /날짜별 요청과 기능 오류 막대 그래프/ })
  const bars = chart.querySelectorAll<HTMLElement>('ol > li > [data-metric="requests"]')
  expect(bars).toHaveLength(14)
  expect(new Set(Array.from(bars, (bar) => bar.style.height)).size).toBeGreaterThan(2)
})

it('미확정 비용과 로컬 테스트 기록이 정상 금액처럼 보이지 않는다', async () => {
  fixtures.cost.mockImplementation(async (from: string, to: string) => ({
    from, to, totals: { calls: 1, unpricedCalls: 1, incompleteUsageCalls: 0, estimatedUsd: '0.000000' },
    krwPerUsd: null, byModel: [{ key: 'demo-local-test' }],
  }))
  mount()
  const cost = await screen.findByRole('link', { name: /앱 기록 추정 비용/ })
  await waitFor(() => expect(cost.textContent).toContain('미확정'))
  expect(cost.textContent).toContain('테스트 기록 포함')
  expect(cost.textContent).not.toContain('$0.000000')
})

it('오늘 요청을 별도 카드에 표시하고 최근 7일 수치와 구분한다', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://localhost')
    return url.pathname.endsWith('/ai-request-metrics')
      ? Promise.resolve(json({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: 'core-http-requests', features: [
        { feature: 'AI_SEARCH', total: 40, success: 34, accepted: 0, clientErrors: 0, serverErrors: 6, other: 0, latencySamples: 40 },
      ] })) : original(input, init)
  }))
  mount()
  const today = await screen.findByRole('region', { name: '오늘의 요청 현황' })
  await waitFor(() => expect(today.textContent).toContain('20건'))
  expect(today.textContent).not.toContain('서버 오류')
  expect(today.textContent).toContain('오늘 요청')
  expect(today.textContent).not.toContain('오늘 (UTC)')
  expect(today.querySelector('strong')?.textContent).toBe('20건')
  const request = screen.getByRole('link', { name: /요청 응답/ })
  expect(request.contains(today)).toBe(false)
  await waitFor(() => expect(request.textContent).toContain('정상 응답 34건 · 서버 오류 6건'))
  expect(request.textContent).toContain('요청 응답 · 최근 7일 (UTC)')
  expect(request.querySelector('strong')?.textContent).toBe('40건')
  expect(request.textContent).toContain('6건')
  expect(today.textContent).not.toContain('조회 완료')
  expect(request.textContent).toContain('조회 완료')
  fireEvent.click(screen.getByRole('button', { name: '주요 현황 도움말' }))
  expect(screen.getByText(/UTC 날짜 기준으로 집계하며/)).toBeTruthy()
  const trend = screen.getByRole('region', { name: '날짜별 요청 추세' })
  const chart = within(trend).getByRole('img', { name: /날짜별 요청과 기능 오류 막대 그래프/ })
  const dates = Array.from(chart.querySelectorAll('time'), (element) => element.dateTime)
  expect(dates).toHaveLength(14)
  expect(dates).toEqual([...dates].sort())
  expect(dates.at(-1)).toBe(new Date().toISOString().slice(0, 10))
})

it('오늘 요청 갱신에 실패하면 이전 수치와 실패 상태를 표시한다', async () => {
  const original = globalThis.fetch
  let failed = false
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => failed && input.includes('/ai-request-metrics/daily?')
    ? Promise.resolve(json({}, 503)) : original(input, init)))
  mount()
  const today = await screen.findByRole('region', { name: '오늘의 요청 현황' })
  await within(today).findByText('20건')
  failed = true
  fireEvent.click(screen.getByRole('button', { name: '현황 새로고침' }))
  await waitFor(() => expect(today.textContent).toContain('갱신 실패 · 이전 조회'))
  expect(today.textContent).toContain('20건')
  expect(screen.getByRole('link', { name: /요청 응답/ }).textContent).toContain('2건')
})

it('오늘 요청 조회 실패는 최근 7일 요청 수치와 다른 현황을 가리지 않는다', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => input.includes('/ai-request-metrics/daily?')
    ? Promise.resolve(json({}, 503)) : original(input, init)))
  mount()
  const today = await screen.findByRole('region', { name: '오늘의 요청 현황' })
  expect(await within(today).findByText('오늘 기록 조회 실패')).toBeTruthy()
  const request = screen.getByRole('link', { name: /요청 응답/ })
  await waitFor(() => expect(request.textContent).toContain('정상 응답 18건 · 서버 오류 2건'))
  expect(screen.getByRole('link', { name: /완료된 작업/ }).textContent).toContain('9건')
})

it('새로고침 중 조회가 실패하면 마지막 성공 수치와 실패 상태를 함께 표시하고 복구한다', async () => {
  const original = globalThis.fetch
  let failed = false
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => failed && input.includes('/ai-request-metrics?')
    ? Promise.resolve(json({}, 503)) : original(input, init)))
  mount()
  const request = await screen.findByRole('link', { name: /요청 응답/ })
  await waitFor(() => expect(request.textContent).toContain('2건'))
  failed = true
  fireEvent.click(screen.getByRole('button', { name: '현황 새로고침' }))
  await waitFor(() => expect(request.textContent).toContain('갱신 실패 · 이전 조회'))
  expect(request.textContent).toContain('2건')
  expect(screen.getByRole('link', { name: /완료된 작업/ }).textContent).toContain('9건')
  failed = false
  fireEvent.click(screen.getByRole('button', { name: '현황 새로고침' }))
  await waitFor(() => expect(request.textContent).not.toContain('갱신 실패'))
  expect(request.textContent).toContain('2건')
})

it('60초마다 갱신하고 숨긴 탭에서는 멈춘 뒤 다시 보일 때 조회한다', async () => {
  vi.useFakeTimers()
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const fetch = vi.mocked(globalThis.fetch)
  await act(async () => { mount() })
  expect(fetch).toHaveBeenCalledTimes(6)
  expect(fixtures.cost).toHaveBeenCalledTimes(1)
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
  expect(fetch).toHaveBeenCalledTimes(12)
  expect(fixtures.cost).toHaveBeenCalledTimes(1)
  for (let i = 0; i < 4; i += 1) await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
  expect(fetch).toHaveBeenCalledTimes(36)
  expect(fixtures.cost).toHaveBeenCalledTimes(2)
  visibility.mockReturnValue('hidden')
  fireEvent(document, new Event('visibilitychange'))
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
  expect(fetch).toHaveBeenCalledTimes(36)
  visibility.mockReturnValue('visible')
  await act(async () => { fireEvent(document, new Event('visibilitychange')) })
  expect(fetch).toHaveBeenCalledTimes(42)
  expect(fixtures.cost).toHaveBeenCalledTimes(3)
})

it('오늘 집계가 없으면 요청이 0건이라고 단정하지 않는다', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://localhost')
    return url.pathname.endsWith('/daily')
      ? Promise.resolve(json({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: 'core-http-requests', days: [] }))
      : original(input, init)
  }))
  mount()
  const today = await screen.findByRole('region', { name: '오늘의 요청 현황' })
  expect(await within(today).findByText('오늘 기록 없음')).toBeTruthy()
  expect(today.textContent).not.toContain('0건')
})

it('요청 추세는 기본 14일을 세로 막대로 표시하고 선택한 기간만 변경한다', async () => {
  mount()
  const trend = screen.getByRole('region', { name: '날짜별 요청 추세' })
  await within(trend).findByText('20건')
  expect(within(trend).queryByText(/최근 14일/)).toBeNull()
  const chart = within(trend).getByRole('img', { name: /날짜별 요청과 기능 오류 막대 그래프/ })
  expect(chart.querySelectorAll('time')).toHaveLength(14)
  const firstDate = (within(trend).getByLabelText('시작일 (UTC)') as HTMLInputElement).value
  expect(chart.querySelector('time')?.textContent).toBe(firstDate.slice(2).replaceAll('-', '.'))
  expect(chart.querySelector('time')?.className).toContain('rotate-45')
  expect(chart.querySelector('.overflow-x-auto')).toBeNull()
  expect(chart.querySelectorAll('ol > li')).toHaveLength(14)
  expect(chart.querySelector('ol > li')?.className).toContain('min-w-0 flex-1')
  expect(chart.querySelectorAll('[data-metric="requests"][data-state="missing"]')).toHaveLength(13)
  expect(chart.querySelectorAll('[data-metric="requests"][data-state="recorded"]')).toHaveLength(1)
  const details = within(trend).getByText('날짜별 수치 보기').closest('details')!
  fireEvent.click(within(trend).getByText('날짜별 수치 보기'))
  expect(details.open).toBe(true)
  const scrollRegion = within(details).getByRole('region', { name: '날짜별 요청 표 가로 스크롤' })
  expect(scrollRegion.tabIndex).toBe(0)
  const table = within(scrollRegion).getByRole('table', { name: '날짜별 요청과 기능 오류 수치' })
  expect(within(table).getAllByRole('columnheader').map((header) => header.textContent)).toEqual(['날짜 (UTC)', '요청', '기능 오류'])
  expect(within(table).getAllByRole('rowheader').map((header) => header.textContent)[0]).toBe((within(trend).getByLabelText('종료일 (UTC)') as HTMLInputElement).value)
  expect(within(details).getAllByText('미기록')).toHaveLength(13)
  expect(within(details).getByText('20건')).toBeTruthy()
  const callsBefore = vi.mocked(globalThis.fetch).mock.calls.length
  fireEvent.change(within(trend).getByLabelText('시작일 (UTC)'), { target: { value: '2026-10-01' } })
  fireEvent.change(within(trend).getByLabelText('종료일 (UTC)'), { target: { value: '2026-10-31' } })
  fireEvent.click(within(trend).getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(within(trend).getByRole('img', { name: /날짜별 요청과 기능 오류 막대 그래프/ }).querySelectorAll('time')).toHaveLength(31))
  expect(within(trend).getByText('2026-10-31')).toBeTruthy()
  expect(within(trend).queryByText(/최근 14일/)).toBeNull()
  const calls = vi.mocked(globalThis.fetch).mock.calls.slice(callsBefore).map(([input]) => new URL(String(input), 'http://localhost'))
  expect(calls).toHaveLength(3)
  const http = calls.find((url) => url.pathname.endsWith('/ai-request-metrics/daily'))!
  expect(http.searchParams.get('from')).toBe('2026-10-01')
  expect(http.searchParams.get('to')).toBe('2026-10-31')
  const traces = calls.filter((url) => url.pathname.endsWith('/trace-metrics')).sort((a, b) => a.searchParams.get('from_time')!.localeCompare(b.searchParams.get('from_time')!))
  expect(traces.map((url) => [url.searchParams.get('from_time'), url.searchParams.get('to_time')])).toEqual([
    ['2026-10-01T00:00:00.000Z', '2026-10-31T00:00:00.000Z'], ['2026-10-31T00:00:00.000Z', '2026-11-01T00:00:00.000Z'],
  ])
  expect(screen.getByRole('region', { name: '오늘의 요청 현황' }).textContent).toContain('20건')
  expect(screen.getByRole('link', { name: /요청 응답/ }).textContent).toContain('최근 7일')
})

it('날짜별 표는 기록된 0건과 기록이 없는 날짜를 구분한다', () => {
  render(<DailyTrend data={{ from: '2026-12-01', to: '2026-12-03', days: [
    { date: '2026-12-01', features: [{ total: 8, serverErrors: 2 }] },
    { date: '2026-12-03', features: [{ total: 0, serverErrors: 0 }] },
  ] }} />)
  fireEvent.click(screen.getByText('날짜별 수치 보기'))
  const table = screen.getByRole('table', { name: '날짜별 요청과 서버 오류 수치' })
  const rows = within(table).getAllByRole('row').slice(1)
  expect(rows.map((row) => within(row).getByRole('rowheader').textContent)).toEqual(['2026-12-03', '2026-12-02', '2026-12-01'])
  expect(within(rows[0]).getAllByText('0건')).toHaveLength(2)
  expect(within(rows[1]).getByText('기록 없음')).toBeTruthy()
  expect(within(rows[2]).getByText('8건')).toBeTruthy()
  expect(within(rows[2]).getByText('2건')).toBeTruthy()
})

it('기능 오류는 요청 오류와 서버 오류에 추적 실행 오류를 더하고 미확인 기록을 구분한다', () => {
  render(<DailyTrend data={{ from: '2026-12-01', to: '2026-12-02', days: [
    { date: '2026-12-01', features: [{ total: 5, clientErrors: 2, serverErrors: 1 }] },
  ] }} functionErrors={{ status: 'ready', complete: false, dailyErrors: [
    { date: '2026-12-01', errors: 5 }, { date: '2026-12-02', errors: 0 },
  ] }} />)
  const chart = screen.getByRole('img', { name: '날짜별 요청과 기능 오류 막대 그래프' })
  const bar = chart.querySelector('[data-date="2026-12-01"]')!
  expect(bar.querySelector('[data-metric="requests"]')?.getAttribute('data-value')).toBe('5')
  expect(bar.querySelector('[data-metric="function-errors"]')?.getAttribute('data-value')).toBe('8')
  expect(bar.querySelector('[data-metric="function-errors"]')?.getAttribute('style')).toContain('height: 100%')
  fireEvent.click(screen.getByText('날짜별 수치 보기'))
  const table = screen.getByRole('table', { name: '날짜별 요청과 기능 오류 수치' })
  const rows = within(table).getAllByRole('row').slice(1)
  expect(within(rows[0]).getByText('미기록')).toBeTruthy()
  expect(within(rows[0]).getByText('0건')).toBeTruthy()
  expect(within(rows[1]).getByText('8건')).toBeTruthy()
  expect(within(table).queryByText('일부 기록 미확인')).toBeNull()
  expect(screen.getByRole('list', { name: '날짜별 요청과 기능 오류 수치' }).textContent).not.toContain('일부 기록 미확인')
  expect(screen.getByText('일부 기록이 없어 기능 오류는 확인된 건수만 표시됩니다.')).toBeTruthy()
})

it('실행 오류 조회가 실패하면 기능 오류를 0건으로 표시하지 않는다', async () => {
  const original = globalThis.fetch
  let failed = true
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => failed && String(input).includes('/ops/trace-metrics?')
    ? Promise.resolve(json({}, 503)) : original(input, init)))
  mount()
  const trend = screen.getByRole('region', { name: '날짜별 요청 추세' })
  expect((await within(trend).findByRole('alert')).textContent).toContain('실행 오류를 조회하지 못해')
  expect(within(trend).queryByText(/^조회 완료 /)).toBeNull()
  fireEvent.click(within(trend).getByText('날짜별 수치 보기'))
  const table = within(trend).getByRole('table', { name: '날짜별 요청과 기능 오류 수치' })
  expect(within(table).getAllByText('조회 불가')).toHaveLength(14)
  failed = false
  fireEvent.click(within(trend).getByRole('button', { name: '기능 오류 다시 조회' }))
  expect(await within(trend).findByText(/^조회 완료 /)).toBeTruthy()
  expect(within(trend).queryByRole('alert')).toBeNull()
})

it('31일 추세는 두 추적 응답을 모두 받은 후 경계 날짜의 기능 오류를 집계한다', async () => {
  const original = globalThis.fetch
  const pending = new Map<string, () => void>()
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://localhost')
    const start = url.searchParams.get('from_time')
    if (!url.pathname.endsWith('/trace-metrics') || !start?.startsWith('2026-10')) return original(input, init)
    const end = Date.parse(url.searchParams.get('to_time')!)
    const startMs = Date.parse(start)
    const daily = Array.from({ length: (end - startMs) / 86_400_000 }, (_, index) => ({
      date: new Date(startMs + index * 86_400_000).toISOString().slice(0, 10),
      errors: index === 0 ? (start.startsWith('2026-10-31') ? 3 : 1) : 0,
    }))
    return new Promise<Response>((resolve) => pending.set(start, () => resolve(json({
      from_time: start, to_time: url.searchParams.get('to_time'), environment: url.searchParams.get('environment'), scope: 'observed-root-traces',
      results: ['search.total', 'evidence.total', 'assistant.total', 'combination.total'].map((name) => {
        const errors = name === 'search.total' ? daily.reduce((sum, day) => sum + day.errors, 0) : 0
        return { name, observed: errors, completed: errors, in_progress: 0, errors, daily_errors: daily.map((day) => ({ ...day, errors: name === 'search.total' ? day.errors : 0 })) }
      }),
    }))))
  }))
  mount()
  const trend = screen.getByRole('region', { name: '날짜별 요청 추세' })
  await within(trend).findByText('20건')
  fireEvent.change(within(trend).getByLabelText('시작일 (UTC)'), { target: { value: '2026-10-01' } })
  fireEvent.change(within(trend).getByLabelText('종료일 (UTC)'), { target: { value: '2026-10-31' } })
  fireEvent.click(within(trend).getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(pending.size).toBe(2))
  await act(async () => { pending.get('2026-10-31T00:00:00.000Z')!() })
  expect(within(trend).getByText('기능 오류를 불러오고 있습니다.')).toBeTruthy()
  expect(within(trend).queryByText(/^조회 완료 /)).toBeNull()
  await act(async () => { pending.get('2026-10-01T00:00:00.000Z')!() })
  expect(within(trend).getByText(/^조회 완료 /)).toBeTruthy()
  const chart = within(trend).getByRole('img', { name: '날짜별 요청과 기능 오류 막대 그래프' })
  expect(chart.querySelector('[data-date="2026-10-01"] [data-metric="function-errors"]')?.getAttribute('data-value')).toBe('1')
  expect(chart.querySelector('[data-date="2026-10-31"] [data-metric="function-errors"]')?.getAttribute('data-value')).toBe('5')
})

it('잘못된 기간과 32일 이상은 조회하지 않는다', async () => {
  mount()
  const trend = screen.getByRole('region', { name: '날짜별 요청 추세' })
  await within(trend).findByText('20건')
  const callsBefore = vi.mocked(globalThis.fetch).mock.calls.length
  fireEvent.change(within(trend).getByLabelText('시작일 (UTC)'), { target: { value: '2026-10-01' } })
  fireEvent.change(within(trend).getByLabelText('종료일 (UTC)'), { target: { value: '2026-11-01' } })
  fireEvent.click(within(trend).getByRole('button', { name: '기간 적용' }))
  expect(within(trend).getByRole('alert').textContent).toContain('최대 31일')
  fireEvent.change(within(trend).getByLabelText('시작일 (UTC)'), { target: { value: '2026-11-02' } })
  fireEvent.click(within(trend).getByRole('button', { name: '기간 적용' }))
  expect(within(trend).getByRole('alert').textContent).toContain('시작일과 종료일')
  expect(vi.mocked(globalThis.fetch)).toHaveBeenCalledTimes(callsBefore)
})

it('기록된 0건과 기록이 없는 날짜를 구별한다', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://localhost')
    if (!url.pathname.endsWith('/daily')) return original(input, init)
    return Promise.resolve(json({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: 'core-http-requests', days: [
      { date: url.searchParams.get('to'), features: [{ feature: 'AI_SEARCH', total: 0, success: 0, accepted: 0, clientErrors: 0, serverErrors: 0, other: 0, latencySamples: 0 }] },
    ] }))
  }))
  mount()
  const trend = screen.getByRole('region', { name: '날짜별 요청 추세' })
  await waitFor(() => expect(within(trend).getAllByText('0건').length).toBeGreaterThan(0))
  const chart = within(trend).getByRole('img', { name: /날짜별 요청과 기능 오류 막대 그래프/ })
  expect(chart.querySelectorAll('[data-metric="requests"][data-state="missing"]')).toHaveLength(13)
  expect(chart.querySelectorAll('[data-metric="requests"][data-state="recorded"]')).toHaveLength(1)
  expect(trend.querySelector('[aria-label="차트 범례"]')?.textContent).toContain('기록 없음')
})

it('기본 14일은 UTC 날짜가 바뀌면 갱신하고 직접 선택한 기간은 유지한다', async () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-05T23:59:30Z'))
  await act(async () => { mount() })
  const trend = screen.getByRole('region', { name: '날짜별 요청 추세' })
  const from = within(trend).getByLabelText('시작일 (UTC)') as HTMLInputElement
  const to = within(trend).getByLabelText('종료일 (UTC)') as HTMLInputElement
  expect([from.value, to.value]).toEqual(['2026-11-22', '2026-12-05'])
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
  expect([from.value, to.value]).toEqual(['2026-11-23', '2026-12-06'])
  fireEvent.change(from, { target: { value: '2026-10-01' } })
  fireEvent.change(to, { target: { value: '2026-10-14' } })
  await act(async () => { fireEvent.click(within(trend).getByRole('button', { name: '기간 적용' })) })
  vi.setSystemTime(new Date('2026-12-07T01:00:00Z'))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '현황 새로고침' })) })
  expect([from.value, to.value]).toEqual(['2026-10-01', '2026-10-14'])
})

it('새 기간의 추세 조회 실패는 오늘 수치를 유지하고 해당 기간으로 다시 조회한다', async () => {
  const original = globalThis.fetch
  let failTrend = true
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://localhost')
    return failTrend && url.pathname.endsWith('/daily') && url.searchParams.get('from') === '2026-10-01'
      ? Promise.resolve(json({}, 503)) : original(input, init)
  }))
  mount()
  const trend = screen.getByRole('region', { name: '날짜별 요청 추세' })
  await within(trend).findByText('20건')
  fireEvent.change(within(trend).getByLabelText('시작일 (UTC)'), { target: { value: '2026-10-01' } })
  fireEvent.change(within(trend).getByLabelText('종료일 (UTC)'), { target: { value: '2026-10-14' } })
  fireEvent.click(within(trend).getByRole('button', { name: '기간 적용' }))
  expect((await within(trend).findByRole('alert')).textContent).toContain('불러오지 못했습니다')
  expect(within(trend).queryByRole('img', { name: /날짜별 요청과 기능 오류 막대 그래프/ })).toBeNull()
  expect(screen.getByRole('region', { name: '오늘의 요청 현황' }).textContent).toContain('20건')
  failTrend = false
  fireEvent.click(within(trend).getByRole('button', { name: '다시 조회' }))
  await waitFor(() => expect(within(trend).getByRole('img', { name: /날짜별 요청과 기능 오류 막대 그래프/ }).querySelectorAll('time')).toHaveLength(14))
  const dates = within(trend).getByRole('img', { name: /날짜별 요청과 기능 오류 막대 그래프/ }).querySelectorAll('time')
  expect(dates[0].getAttribute('datetime')).toBe('2026-10-01')
  expect(dates[13].getAttribute('datetime')).toBe('2026-10-14')
})

it('시간 초과 후 늦게 도착한 인증 오류는 기존 값이나 세션을 덮어쓰지 않는다', async () => {
  vi.useFakeTimers()
  const original = globalThis.fetch
  const onExpired = vi.fn()
  let resolveLate: ((response: Response) => void) | undefined
  let delayed = false
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => delayed && input.includes('/ai-request-metrics?')
    ? new Promise<Response>((resolve) => { resolveLate = resolve }) : original(input, init)))
  await act(async () => { render(<MemoryRouter><MonitoringOverview onExpired={onExpired} /></MemoryRouter>) })
  const request = screen.getByRole('link', { name: /요청 응답/ })
  expect(request.textContent).toContain('2건')
  delayed = true
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '현황 새로고침' })) })
  await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
  expect(request.textContent).toContain('갱신 실패 · 이전 조회')
  expect(request.textContent).toContain('2건')
  await act(async () => { resolveLate?.(json({}, 401)) })
  expect(onExpired).not.toHaveBeenCalled()
  expect(request.textContent).toContain('2건')
})
