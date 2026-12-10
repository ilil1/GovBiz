// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'

import { MonitoringDemoProvider } from './MonitoringDemoContext'
import { MonitoringDetailPage } from './MonitoringDetailPage'
import { ServerErrorPanel } from './ServerErrorPanel'

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers() })

const row = (feature: string, total: number, serverErrors: number) => ({
  feature, total, serverErrors, success: total - serverErrors, accepted: 0, clientErrors: 0, other: 0,
  latencySamples: total, p50UpperMs: 100, p95UpperMs: 200,
})
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const date = new Date('2026-12-06T12:00:00Z')
function setup(rows = [row('AI_SEARCH', 10, 2), row('GOV_AGENT', 4, 0)]) {
  return vi.fn(async (input: string) => {
    const url = new URL(input, 'http://localhost')
    const from = url.searchParams.get('from'); const to = url.searchParams.get('to')
    const scope = 'core-http-requests'
    return url.pathname.endsWith('/daily')
      ? json({ from, to, scope, days: rows.length ? [{ date: '2026-12-05', features: rows }] : [] })
      : json({ from, to, scope, features: rows })
  })
}
function mount() {
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} /></MemoryRouter>)
}

it('서버 오류가 있는 기능만 표시하고 응답 전체를 오류 전용 지연으로 오인하지 않는다', async () => {
  vi.stubGlobal('fetch', setup()); mount()
  const section = await screen.findByRole('region', { name: '서버 오류 응답' })
  await waitFor(() => expect(section.textContent).toContain('서버 오류 2건 · 기록된 요청 14건 중 14.3%'))
  expect(within(section).getByRole('heading', { name: '공고 검색' })).toBeTruthy()
  expect(within(section).queryByRole('heading', { name: '관리자 에이전트' })).toBeNull()
  expect(within(section).queryByText('정상 응답')).toBeNull()
  expect(within(section).queryByText('접수')).toBeNull()
  expect(within(section).queryByText(/절반의 요청/)).toBeNull()
  const daily = await screen.findByRole('region', { name: '날짜별 서버 오류' })
  expect(await within(daily).findByRole('img', { name: /날짜별 서버 오류 막대 그래프/ })).toBeTruthy()
  fireEvent.click(within(daily).getByText('날짜별 수치 보기'))
  expect(within(daily).getByText('2026-12-05').parentElement?.textContent).toContain('서버 오류 2건')
  expect(within(daily).getByText('2026-12-06').parentElement?.textContent).toContain('요청 기록 없음')
  expect(within(section).getByRole('link', { name: '전체 요청 통계 보기' }).getAttribute('href')).toBe('/ops/usage/requests')
})

it.each([
  [[], '이 기간에 기록된 요청이 없습니다.'],
  [[row('AI_SEARCH', 0, 0)], '기록된 요청 0건 · 서버 오류 0건'],
  [[row('AI_SEARCH', 5, 0)], '이 기간에 기록된 서버 오류가 없습니다.'],
])('기록이 없는 기간과 오류가 0인 기간을 구분한다', async (rows, message) => {
  vi.stubGlobal('fetch', setup(rows)); mount()
  expect(await screen.findByText(message, { exact: false })).toBeTruthy()
})

it('일별 실제 0건은 기록 누락과 다르게 표시한다', async () => {
  vi.stubGlobal('fetch', setup([row('AI_SEARCH', 0, 0)])); mount()
  const daily = await screen.findByRole('region', { name: '날짜별 서버 오류' })
  await within(daily).findByRole('img', { name: /날짜별 서버 오류 막대 그래프/ })
  fireEvent.click(within(daily).getByText('날짜별 수치 보기'))
  await waitFor(() => expect(within(daily).getByText('2026-12-05').parentElement?.textContent).toContain('서버 오류 0건 · 기록된 요청 0건'))
  expect(within(daily).getByText('2026-12-06').parentElement?.textContent).toContain('요청 기록 없음')
})

it('긴 조회 기간에도 각 날짜의 오류 수에 비례한 막대를 가로 스크롤 없이 표시한다', async () => {
  const fetch = vi.fn(async (input: string) => {
    const url = new URL(input, 'http://localhost')
    const from = url.searchParams.get('from'); const to = url.searchParams.get('to')
    const scope = 'core-http-requests'
    return url.pathname.endsWith('/daily')
      ? json({ from, to, scope, days: [{ date: '2026-12-04', features: [row('AI_SEARCH', 10, 2)] }, { date: '2026-12-05', features: [row('AI_SEARCH', 10, 4)] }] })
      : json({ from, to, scope, features: [row('AI_SEARCH', 20, 6)] })
  })
  vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="30" asOf={date} revision={0} /></MemoryRouter>)
  const daily = await screen.findByRole('region', { name: '날짜별 서버 오류' })
  const graph = await within(daily).findByRole('img', { name: /날짜별 서버 오류 막대 그래프/ })
  expect(graph.querySelectorAll('li')).toHaveLength(30)
  expect(graph.querySelector('[title="2026-12-04 · 서버 오류 2건"]')?.firstElementChild?.getAttribute('style')).toContain('height: 50%')
  expect(graph.querySelector('[title="2026-12-05 · 서버 오류 4건"]')?.firstElementChild?.getAttribute('style')).toContain('height: 100%')
  expect(graph.querySelector('[title="2026-12-06 · 요청 기록 없음"]')?.getAttribute('data-state')).toBe('missing')
  expect(graph.querySelector('[datetime="2026-12-05"]')?.textContent).toBe('26.12.05')
  expect(graph.outerHTML).not.toContain('overflow-x-auto')
  fireEvent.click(within(daily).getByText('날짜별 수치 보기'))
  expect(within(daily).getByText('2026-12-04').parentElement?.textContent).toContain('서버 오류 2건')
  expect(within(daily).getByText('2026-12-05').parentElement?.textContent).toContain('서버 오류 4건')
})

it('개요와 날짜별 조회는 독립적으로 실패하고 다시 조회한다', async () => {
  let summaryFails = true
  const normal = setup()
  const fetch = vi.fn(async (input: string) => input.includes('/daily') || !summaryFails ? normal(input) : json({}, 503))
  vi.stubGlobal('fetch', fetch); mount()
  expect((await screen.findByRole('alert')).textContent).toContain('서버 오류 현황을')
  expect(await screen.findByRole('region', { name: '날짜별 서버 오류' })).toBeTruthy()
  summaryFails = false
  fireEvent.click(screen.getByRole('button', { name: '서버 오류 다시 조회' }))
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
  expect(screen.getByRole('heading', { name: '공고 검색' })).toBeTruthy()
})

it('예시 서버 오류 보기에서는 예시 데이터를 유지하고 네트워크를 사용하지 않는다', async () => {
  const fetch = vi.fn(); vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter initialEntries={['/ops/usage/requests?example=1&view=server-errors']}><MonitoringDemoProvider enabled><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MonitoringDemoProvider></MemoryRouter>)
  expect(screen.getByRole('heading', { level: 1, name: '서버 오류 응답' })).toBeTruthy()
  expect(await screen.findByText('예시 데이터 · 실제 기록 아님')).toBeTruthy()
  expect(screen.getByRole('link', { name: '전체 요청 통계 보기' }).getAttribute('href')).toBe('/ops/usage/requests?example=1')
  expect(fetch).not.toHaveBeenCalled()
})

it('예시 요청 응답 현황에서는 안내 문구 없이 예시 데이터를 표시한다', async () => {
  const fetch = vi.fn(); vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter initialEntries={['/ops/usage/requests?example=1&view=responses']}><MonitoringDemoProvider enabled><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} showAllResponses /></MonitoringDemoProvider></MemoryRouter>)
  const panel = screen.getByRole('region', { name: '요청 응답 현황' })
  expect(await within(panel).findByLabelText('응답 상태 요약')).toBeTruthy()
  expect(within(panel).queryByText('예시 데이터 · 실제 기록 아님')).toBeNull()
  expect(within(panel).getByRole('link', { name: '전체 요청 통계 보기' }).getAttribute('href')).toBe('/ops/usage/requests?example=1')
  expect(fetch).not.toHaveBeenCalled()
})

it('직접 선택한 UTC 기간을 두 집계에 적용하고 같은 기간도 다시 조회한다', async () => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(date)
  const fetch = setup(); vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} detailPage /></MemoryRouter>)
  const panel = within(screen.getByRole('region', { name: '서버 오류 응답' }))
  expect(panel.getByLabelText('시작일 (UTC)')).toHaveProperty('value', '2026-11-23')
  expect(panel.getByLabelText('종료일 (UTC)')).toHaveProperty('value', '2026-12-06')
  await panel.findByText(/조회 완료 .*\(한국 시간\)/)
  fireEvent.change(panel.getByLabelText('시작일 (UTC)'), { target: { value: '2026-12-04' } })
  fireEvent.change(panel.getByLabelText('종료일 (UTC)'), { target: { value: '2026-12-06' } })
  fireEvent.click(panel.getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(4))
  expect(fetch.mock.calls.slice(-2).map(([input]) => new URL(input, 'http://localhost').searchParams.toString())).toEqual(['from=2026-12-04&to=2026-12-06', 'from=2026-12-04&to=2026-12-06'])
  await panel.findByText(/조회 완료 .*\(한국 시간\)/)
  fireEvent.click(panel.getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(6))
  expect((panel.getByLabelText('시작일 (UTC)') as HTMLInputElement).value).toBe('2026-12-04')
})

it('31일까지 허용하고 역순·32일·빈 날짜는 조회하지 않는다', async () => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(date)
  const fetch = setup(); vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} detailPage /></MemoryRouter>)
  const panel = within(screen.getByRole('region', { name: '서버 오류 응답' }))
  await panel.findByText(/조회 완료 .*\(한국 시간\)/)
  const start = panel.getByLabelText('시작일 (UTC)')
  const end = panel.getByLabelText('종료일 (UTC)')
  fireEvent.change(start, { target: { value: '2026-11-06' } })
  fireEvent.click(panel.getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(4))
  await panel.findByText(/조회 완료 .*\(한국 시간\)/)
  for (const invalid of ['2026-11-05', '2026-12-07', '']) {
    fireEvent.change(start, { target: { value: invalid } })
    fireEvent.click(panel.getByRole('button', { name: '기간 적용' }))
    expect(panel.getByRole('alert').textContent).toContain('최대 31일')
    expect(fetch).toHaveBeenCalledTimes(4)
  }
  expect(end).toHaveProperty('value', '2026-12-06')
})

it('부분 실패 또는 재조회 중 완료 시각을 숨기고 양쪽 성공 후 표시한다', async () => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(date)
  let failDaily = true
  const normal = setup()
  const fetch = vi.fn(async (input: string) => input.includes('/daily') && failDaily ? json({}, 503) : normal(input))
  vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} detailPage /></MemoryRouter>)
  const panel = within(screen.getByRole('region', { name: '서버 오류 응답' }))
  await panel.findByRole('button', { name: '날짜별 오류 다시 조회' })
  expect(panel.queryByText(/조회 완료/)).toBeNull()
  failDaily = false
  fireEvent.click(panel.getByRole('button', { name: '날짜별 오류 다시 조회' }))
  expect(panel.queryByText(/조회 완료/)).toBeNull()
  await panel.findByText(/조회 완료 .*\(한국 시간\)/)
})

it('이전 기간의 늦은 응답은 현재 결과나 완료 시각을 덮어쓰지 않는다', async () => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(date)
  const pending: Array<(value: Response) => void> = []
  const fetch = vi.fn((input: string) => {
    const url = new URL(input, 'http://localhost')
    const from = url.searchParams.get('from'); const to = url.searchParams.get('to')
    const result = url.pathname.endsWith('/daily')
      ? { from, to, scope: 'core-http-requests', days: [] }
      : { from, to, scope: 'core-http-requests', features: [row('AI_SEARCH', 10, 2)] }
    return from === '2026-11-23' ? new Promise<Response>((resolve) => pending.push(resolve)) : Promise.resolve(json(result))
  })
  vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} detailPage /></MemoryRouter>)
  const panel = within(screen.getByRole('region', { name: '서버 오류 응답' }))
  expect(pending).toHaveLength(2)
  expect(panel.queryByText(/조회 완료/)).toBeNull()
  fireEvent.change(panel.getByLabelText('시작일 (UTC)'), { target: { value: '2026-12-04' } })
  fireEvent.click(panel.getByRole('button', { name: '기간 적용' }))
  await panel.findByText(/조회 완료 .*\(한국 시간\)/)
  await act(async () => {
    pending[0](json({ from: '2026-11-23', to: '2026-12-06', scope: 'core-http-requests', features: [row('AI_SEARCH', 90, 9)] }))
    pending[1](json({ from: '2026-11-23', to: '2026-12-06', scope: 'core-http-requests', days: [] }))
  })
  expect(panel.getByText(/2026-12-04 ~ 2026-12-06 UTC/)).toBeTruthy()
  expect(panel.queryByText(/기록된 요청 90건/)).toBeNull()
  expect(panel.getByText(/조회 완료 .*\(한국 시간\)/)).toBeTruthy()
})

it('전체 응답은 그 밖의 응답을 포함하되 별도 항목 없이 기능별로 보여준다', async () => {
  const mixed = { feature: 'AI_SEARCH', total: 10, success: 5, accepted: 1, clientErrors: 2, serverErrors: 1, other: 1, latencySamples: 10, p50UpperMs: 100, p95UpperMs: 200 }
  const fetch = setup([mixed, row('GOV_AGENT', 4, 0)])
  vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} showAllResponses /></MemoryRouter>)
  const section = await screen.findByRole('region', { name: '요청 응답 현황' })
  const summary = within(await within(section).findByLabelText('응답 상태 요약'))
  for (const [label, count] of [['전체 응답', '14건'], ['정상 응답', '9건'], ['요청 오류 (4xx)', '2건'], ['서버 오류 (5xx)', '1건']] as const) {
    expect(summary.getByText(label).parentElement?.textContent).toContain(count)
  }
  const byFeature = within(section).getByLabelText('기능별 응답')
  expect(within(section).queryByText('그 밖의 응답')).toBeNull()
  expect(within(section).queryByText('작업 접수')).toBeNull()
  const search = within(byFeature).getByRole('heading', { name: '공고 검색' }).closest('article')!
  for (const [label, count] of [['정상 응답', '5건'], ['요청 오류 (4xx)', '2건'], ['서버 오류 (5xx)', '1건']] as const) {
    expect(within(search).getByText(label).parentElement?.textContent).toContain(count)
  }
  expect(within(byFeature).getByRole('heading', { name: '관리자 에이전트' })).toBeTruthy()
})

it('전체 응답 화면의 그래프는 응답 상태에 따라 날짜별 값을 바꾼다', async () => {
  const mixed = { feature: 'AI_SEARCH', total: 10, success: 5, accepted: 1, clientErrors: 2, serverErrors: 1, other: 1, latencySamples: 10, p50UpperMs: 100, p95UpperMs: 200 }
  const fetch = setup([mixed]); vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} showAllResponses /></MemoryRouter>)
  const daily = await screen.findByRole('region', { name: '날짜별 응답' })
  const status = within(daily).getByLabelText('응답 상태')
  const graph = await within(daily).findByRole('img')
  const bar = graph.querySelector('[data-state="recorded"]')!
  expect(bar.getAttribute('title')).toBe('2026-12-05 · 전체 응답 10건 · 오류 외 응답 7건 · 요청 오류 (4xx) 2건 · 서버 오류 (5xx) 1건')
  expect(bar.firstElementChild?.getAttribute('style')).toContain('height: 100%')
  for (const [key, height] of [['nonError', '70%'], ['clientErrors', '20%'], ['serverErrors', '10%']] as const) {
    expect(bar.querySelector(`[data-response-type="${key}"]`)?.getAttribute('style')).toContain(`height: ${height}`)
  }
  const legend = within(daily).getByLabelText('차트 범례')
  for (const label of ['오류 외 응답', '요청 오류 (4xx)', '서버 오류 (5xx)']) expect(legend.textContent).toContain(label)
  expect(legend.textContent).not.toContain('그 밖의 응답')
  fireEvent.click(within(daily).getByText('날짜별 수치 보기'))
  const scrollRegion = within(daily).getByRole('region', { name: '날짜별 응답 표 가로 스크롤' })
  expect(scrollRegion.tabIndex).toBe(0)
  const table = within(scrollRegion).getByRole('table', { name: '날짜별 전체 응답 수치' })
  expect(within(table).getAllByRole('columnheader').map((header) => header.textContent)).toEqual(['날짜 (UTC)', '전체 응답', '오류 외 응답', '요청 오류 (4xx)', '서버 오류 (5xx)'])
  const rows = within(table).getAllByRole('row')
  expect(rows[1].textContent).toContain('2026-12-06')
  expect(rows[1].textContent).toContain('요청 기록 없음')
  const detail = within(table).getByText('2026-12-05').closest('tr')!
  expect(within(detail).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['10건', '7건', '2건', '1건'])
  expect(within(status).queryByRole('option', { name: '그 밖의 응답' })).toBeNull()
  expect(within(status).queryByRole('option', { name: '작업 접수' })).toBeNull()
  fireEvent.change(status, { target: { value: 'success' } })
  expect(within(daily).getByRole('img').querySelector('[title="2026-12-05 · 정상 응답 5건"]')).toBeTruthy()
  const successTable = within(scrollRegion).getByRole('table', { name: '날짜별 정상 응답 수치' })
  expect(within(successTable).getAllByRole('columnheader').map((header) => header.textContent)).toEqual(['날짜 (UTC)', '정상 응답'])
  expect(within(successTable).getByText('2026-12-05').closest('tr')?.textContent).toContain('5건')
  fireEvent.change(status, { target: { value: 'clientErrors' } })
  expect(within(daily).getByRole('img').querySelector('[title="2026-12-05 · 요청 오류 (4xx) 2건"]')).toBeTruthy()
  fireEvent.change(status, { target: { value: 'serverErrors' } })
  expect(within(daily).getByRole('img').querySelector('[title="2026-12-05 · 서버 오류 (5xx) 1건"]')).toBeTruthy()
  expect(within(daily).getByRole('img').querySelector('[data-state="missing"]')).toBeTruthy()
  expect(fetch).toHaveBeenCalledTimes(2)
})

it('전체 응답의 31일 그래프는 기능별 응답을 합산하고 가로 스크롤 없이 표시한다', async () => {
  const mixed = { feature: 'AI_SEARCH', total: 10, success: 5, accepted: 1, clientErrors: 2, serverErrors: 1, other: 1, latencySamples: 10, p50UpperMs: 100, p95UpperMs: 200 }
  vi.stubGlobal('fetch', setup([mixed, row('GOV_AGENT', 4, 1)]))
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="31" asOf={date} revision={0} showAllResponses /></MemoryRouter>)
  const daily = await screen.findByRole('region', { name: '날짜별 응답' })
  const graph = await within(daily).findByRole('img')
  expect(graph.querySelectorAll('li')).toHaveLength(31)
  expect(graph.querySelector('[data-state="recorded"]')?.getAttribute('title')).toBe('2026-12-05 · 전체 응답 14건 · 오류 외 응답 10건 · 요청 오류 (4xx) 2건 · 서버 오류 (5xx) 2건')
  expect(graph.outerHTML).not.toContain('overflow-x-auto')
})

it('전체 응답 화면에서도 기록된 0건과 기록이 없는 날짜를 구분한다', async () => {
  vi.stubGlobal('fetch', setup([row('AI_SEARCH', 0, 0)]))
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} showAllResponses /></MemoryRouter>)
  const section = await screen.findByRole('region', { name: '요청 응답 현황' })
  const summary = within(await within(section).findByLabelText('응답 상태 요약'))
  expect(summary.getByText('전체 응답').parentElement?.textContent).toContain('0건')
  const daily = await screen.findByRole('region', { name: '날짜별 응답' })
  const graph = await within(daily).findByRole('img')
  expect(graph.querySelector('[title^="2026-12-05 · 전체 응답 0건"]')?.getAttribute('data-state')).toBe('recorded')
  expect(graph.querySelector('[title="2026-12-06 · 요청 기록 없음"]')?.getAttribute('data-state')).toBe('missing')
  fireEvent.click(within(daily).getByText('날짜별 수치 보기'))
  const table = within(daily).getByRole('table', { name: '날짜별 전체 응답 수치' })
  expect(within(table).getByText('2026-12-05').closest('tr')?.textContent).toContain('0건')
  expect(within(table).getByText('2026-12-06').closest('tr')?.textContent).toContain('요청 기록 없음')
})

it('전체 응답 화면의 요약 조회 실패와 날짜별 그래프는 독립적으로 복구한다', async () => {
  let summaryFails = true
  const normal = setup()
  const fetch = vi.fn(async (input: string) => input.includes('/daily') || !summaryFails ? normal(input) : json({}, 503))
  vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} showAllResponses /></MemoryRouter>)
  expect((await screen.findByRole('alert')).textContent).toContain('응답 현황을')
  expect(await screen.findByRole('region', { name: '날짜별 응답' })).toBeTruthy()
  summaryFails = false
  fireEvent.click(screen.getByRole('button', { name: '응답 현황 다시 조회' }))
  expect(await screen.findByLabelText('응답 상태 요약')).toBeTruthy()
  expect(screen.queryByRole('alert')).toBeNull()
})

it('전체 응답 상세는 예시 모드와 이전 서버 오류 주소를 구분한다', async () => {
  const fetch = vi.fn(); vi.stubGlobal('fetch', fetch)
  const view = render(<MemoryRouter initialEntries={['/ops/usage/requests?example=1&view=responses']}><MonitoringDemoProvider enabled><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MonitoringDemoProvider></MemoryRouter>)
  expect(screen.getByRole('heading', { level: 1, name: '요청 응답 현황' })).toBeTruthy()
  expect(await screen.findByRole('region', { name: '요청 응답 현황' })).toBeTruthy()
  const featureList = await screen.findByLabelText('기능별 응답')
  for (const feature of ['공고 검색', '공고 근거 답변', '검색 대화', 'AI 도우미', '관리자 에이전트', '신청 양식 탐색', '신청서 문항 작성', '신청 문서 생성', '중복 지원 검토']) {
    expect(within(featureList).getByRole('heading', { name: feature })).toBeTruthy()
  }
  expect(screen.getByRole('link', { name: '전체 요청 통계 보기' }).getAttribute('href')).toBe('/ops/usage/requests?example=1')
  expect(fetch).not.toHaveBeenCalled()
  view.unmount()
  render(<MemoryRouter initialEntries={['/ops/usage/requests?example=1&view=server-errors']}><MonitoringDemoProvider enabled><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MonitoringDemoProvider></MemoryRouter>)
  expect(screen.getByRole('heading', { level: 1, name: '서버 오류 응답' })).toBeTruthy()
  expect(await screen.findByRole('region', { name: '서버 오류 응답' })).toBeTruthy()
  expect(fetch).not.toHaveBeenCalled()
})

it('전체 응답 상세에서 선택한 UTC 기간은 두 집계에 적용되고 재조회해도 유지된다', async () => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(date)
  const fetch = setup(); vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><ServerErrorPanel onExpired={vi.fn()} days="7" asOf={date} revision={0} detailPage showAllResponses /></MemoryRouter>)
  const panel = within(screen.getByRole('region', { name: '요청 응답 현황' }))
  await panel.findByLabelText('응답 상태 요약')
  await panel.findByRole('img')
  expect(panel.getByText(/2026-11-23 ~ 2026-12-06 UTC · Core에 기록된 HTTP 응답 기준/)).toBeTruthy()
  expect(panel.queryByText(/조회 완료/)).toBeNull()
  fireEvent.change(panel.getByLabelText('시작일 (UTC)'), { target: { value: '2026-12-04' } })
  fireEvent.change(panel.getByLabelText('종료일 (UTC)'), { target: { value: '2026-12-06' } })
  fireEvent.click(panel.getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(4))
  expect(fetch.mock.calls.slice(-2).map(([input]) => new URL(input, 'http://localhost').searchParams.toString())).toEqual(['from=2026-12-04&to=2026-12-06', 'from=2026-12-04&to=2026-12-06'])
  await panel.findByLabelText('응답 상태 요약')
  await panel.findByRole('img')
  expect(panel.getByText(/2026-12-04 ~ 2026-12-06 UTC · Core에 기록된 HTTP 응답 기준/)).toBeTruthy()
  expect(panel.queryByText(/조회 완료/)).toBeNull()
  fireEvent.click(panel.getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(6))
  expect(panel.getByLabelText('시작일 (UTC)')).toHaveProperty('value', '2026-12-04')
  await panel.findByLabelText('응답 상태 요약')
  await panel.findByRole('img')
  expect(panel.queryByText(/조회 완료/)).toBeNull()
  fireEvent.change(panel.getByLabelText('시작일 (UTC)'), { target: { value: '2026-11-05' } })
  fireEvent.click(panel.getByRole('button', { name: '기간 적용' }))
  expect(panel.getByRole('alert').textContent).toContain('최대 31일')
  expect(fetch).toHaveBeenCalledTimes(6)
})
