// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { MonitoringDemoProvider } from './MonitoringDemoContext'
import { ModelTraceMetricsPanel } from './ModelTraceMetricsPanel'

const row = { feature: 'evidence.model', model: 'example-model', observed: 5, completed: 4, errors: 2, warnings: 1, timeouts: 1, timeout_unknown: 1, in_progress: 1, latency_samples: 3, missing_latency: 1, p50_seconds: 1.25, p95_seconds: 2.8 }
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); vi.useRealTimers() })

function setup(results: unknown[], status = 200) {
  const fetch = vi.fn(async (path: string) => {
    const query = new URL(path, 'https://govbiz.test').searchParams
    return new Response(JSON.stringify({ from_time: query.get('from_time'), to_time: query.get('to_time'), environment: query.get('environment'), scope: 'observed-model-generations', results }), { status })
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}

it('예시 모드에서 여러 기능과 모델의 실행을 보여준다', async () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  render(<MonitoringDemoProvider enabled><ModelTraceMetricsPanel onExpired={vi.fn()} /></MonitoringDemoProvider>)
  fireEvent.click(await screen.findByText('기능과 모델별 자세히 보기'))
  for (const feature of ['공고 검색 순위', '검색 대화', '공고 근거 답변', 'AI 도우미', 'AI 도우미 분류', '중복 지원 검토', '신청 준비', '관리자 에이전트']) {
    expect(screen.getAllByRole('heading', { name: feature }).length).toBeGreaterThan(0)
  }
  expect(screen.getAllByText('example-model-a').length).toBeGreaterThan(0)
  expect(screen.getAllByText('example-model-b').length).toBeGreaterThan(0)
  expect(fetch).not.toHaveBeenCalled()
})

it('신청 준비와 관리자 에이전트 모델 실행을 표시한다', async () => {
  setup([{ ...row, feature: 'application.model' }, { ...row, feature: 'gov_agent.model' }])
  render(<ModelTraceMetricsPanel onExpired={vi.fn()} />)
  fireEvent.click(await screen.findByText('기능과 모델별 자세히 보기'))
  expect(screen.getByRole('heading', { name: '신청 준비' })).toBeTruthy()
  expect(screen.getByRole('heading', { name: '관리자 에이전트' })).toBeTruthy()
})

it('중복 지원 검토 모델 실행을 기능별 집계에 표시한다', async () => {
  setup([{ ...row, feature: 'combination.model' }])
  render(<ModelTraceMetricsPanel onExpired={vi.fn()} />)
  fireEvent.click(await screen.findByText('기능과 모델별 자세히 보기'))
  expect(await screen.findByText('중복 지원 검토')).toBeTruthy()
  expect(screen.getByText('example-model')).toBeTruthy()
})

it('수집된 모델 실행의 오류와 표본 시간만 기능·모델별로 보여준다', async () => {
  vi.stubEnv('DEV', true); vi.stubEnv('MODE', 'development')
  const fetch = setup([row])
  render(<ModelTraceMetricsPanel onExpired={vi.fn()} />)
  const panel = await screen.findByRole('region', { name: '수집된 모델 실행 현황' })
  const detail = await within(panel).findByText('기능과 모델별 자세히 보기')
  expect(detail.closest('details')?.open).toBe(false)
  fireEvent.click(detail)
  expect(await within(panel).findByText('공고 근거 답변')).toBeTruthy()
  expect(within(panel).getByText('example-model')).toBeTruthy()
  expect(within(panel).getByText('2건 · 1건')).toBeTruthy()
  expect(within(panel).getByText('1.25초')).toBeTruthy()
  expect(within(panel).getByText('95%가 끝난 시간 (p95)')).toBeTruthy()
  const summary = within(panel).getByLabelText('수집된 모델 실행 요약')
  expect(within(summary).getByText('5건')).toBeTruthy()
  expect(within(summary).getByText('4건')).toBeTruthy()
  expect(within(summary).getByText('2건')).toBeTruthy()
  expect(within(panel).getByText(/시간 초과 여부 미기록 1건/)).toBeTruthy()
  const help = within(panel).getByRole('button', { name: '모델 실행 현황 도움말' })
  expect(help.getAttribute('aria-expanded')).toBe('false')
  fireEvent.click(help)
  expect(help.getAttribute('aria-expanded')).toBe('true')
  expect(screen.getByText(/시간 초과는 오류에 포함됩니다/)).toBeTruthy()
  expect(new URL(fetch.mock.calls[0][0], 'https://govbiz.test').searchParams.get('environment')).toBe('development')
  fireEvent.click(within(panel).getByText('기간과 실행 환경 바꾸기'))
  fireEvent.change(within(panel).getByLabelText('모델 실행 환경'), { target: { value: 'all' } })
  fireEvent.change(within(panel).getByLabelText('모델 실행 기간'), { target: { value: '1' } })
  expect(within(panel).getByText(/조회 조건을 바꿨습니다/)).toBeTruthy()
  fireEvent.click(within(panel).getByRole('button', { name: '모델 실행 조회' }))
  const query = new URL(fetch.mock.calls.at(-1)![0], 'https://govbiz.test').searchParams
  expect(query.get('environment')).toBe('all')
  expect(Date.parse(query.get('to_time')!) - Date.parse(query.get('from_time')!)).toBe(86_400_000)
  expect(await within(panel).findByText(/조회 환경: 전체 환경/)).toBeTruthy()
  expect(within(panel).queryByText(/조회 조건을 바꿨습니다/)).toBeNull()
})

it('기능별 관측값만 합산하고 전체 p95를 만들어 내지 않는다', async () => {
  setup([row, { ...row, feature: 'assistant.model', model: 'another-model', observed: 3, completed: 2, errors: 1, warnings: 0, timeouts: 0, timeout_unknown: 1, in_progress: 1, latency_samples: 2, missing_latency: 0, p50_seconds: 0.5, p95_seconds: 4 }])
  render(<ModelTraceMetricsPanel onExpired={vi.fn()} />)
  const summary = await screen.findByLabelText('수집된 모델 실행 요약')
  expect(within(summary).getByText('8건')).toBeTruthy()
  expect(within(summary).getByText('6건')).toBeTruthy()
  expect(within(summary).getByText('3건')).toBeTruthy()
  expect(within(summary).queryByText(/p95/)).toBeNull()
  fireEvent.click(screen.getByText('기능과 모델별 자세히 보기'))
  expect(screen.getByText('4초')).toBeTruthy()
})

it('기록이 없어도 모델 호출이 없었다고 단정하지 않는다', async () => {
  setup([])
  render(<ModelTraceMetricsPanel onExpired={vi.fn()} />)
  expect(await screen.findByText('수집된 모델 실행이 없습니다.')).toBeTruthy()
  expect(screen.getByText(/실제 호출이 없었다는 뜻은 아닙니다/)).toBeTruthy()
})

it('잘못된 시간 초과 집계는 정상 수치로 표시하지 않는다', async () => {
  setup([{ ...row, timeouts: 2, timeout_unknown: 1 }])
  render(<ModelTraceMetricsPanel onExpired={vi.fn()} />)
  expect(await screen.findByRole('alert')).toBeTruthy()
  expect(screen.queryByText('example-model')).toBeNull()
})

it('예시 모드는 서버에 연결하지 않고 예시임을 표시한다', async () => {
  const fetch = vi.fn(); vi.stubGlobal('fetch', fetch)
  render(<MonitoringDemoProvider enabled><ModelTraceMetricsPanel onExpired={vi.fn()} /></MonitoringDemoProvider>)
  expect(await screen.findByText(/예시 데이터 · 실제 모델 실행 기록이 아닙니다/)).toBeTruthy()
  fireEvent.click(await screen.findByText('기능과 모델별 자세히 보기'))
  expect((await screen.findAllByText('공고 검색 순위')).length).toBeGreaterThan(0)
  expect(fetch).not.toHaveBeenCalled()
})

it('상세 화면은 기본 14일과 선택한 UTC 날짜·환경을 적용하고 같은 기간도 다시 조회한다', async () => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(new Date('2026-12-09T13:43:48Z'))
  vi.stubEnv('DEV', true); vi.stubEnv('MODE', 'development')
  const fetch = setup([row])
  render(<ModelTraceMetricsPanel onExpired={vi.fn()} detailPage />)
  expect(await screen.findByText(/조회 환경:/)).toBeTruthy()
  expect(screen.queryByText(/조회 완료.*한국 시간/)).toBeNull()
  const query = () => new URL(fetch.mock.calls.at(-1)![0], 'https://govbiz.test').searchParams
  expect(query().get('from_time')).toBe('2026-11-26T00:00:00.000Z')
  expect(query().get('to_time')).toBe('2026-12-10T00:00:00.000Z')
  expect(query().get('environment')).toBe('development')
  expect(screen.getByLabelText('시작일 (UTC)')).toHaveProperty('value', '2026-11-26')
  expect(screen.getByLabelText('종료일 (UTC)')).toHaveProperty('value', '2026-12-09')
  fireEvent.change(screen.getByLabelText('시작일 (UTC)'), { target: { value: '2026-11-01' } })
  fireEvent.change(screen.getByLabelText('종료일 (UTC)'), { target: { value: '2026-11-30' } })
  fireEvent.change(screen.getByLabelText('모델 실행 환경'), { target: { value: 'all' } })
  expect(fetch).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
  expect(query().get('from_time')).toBe('2026-11-01T00:00:00.000Z')
  expect(query().get('to_time')).toBe('2026-12-01T00:00:00.000Z')
  expect(query().get('environment')).toBe('all')
  await screen.findByText(/조회 환경: 전체 환경/)
  fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
})

it('상세 화면은 빈 날짜·역순·30일 초과를 조회하지 않는다', async () => {
  const fetch = setup([row])
  render(<ModelTraceMetricsPanel onExpired={vi.fn()} detailPage />)
  await screen.findByText(/조회 환경:/)
  const start = screen.getByLabelText('시작일 (UTC)')
  const end = screen.getByLabelText('종료일 (UTC)')
  for (const [from, to] of [['', '2026-12-09'], ['2026-12-10', '2026-12-09'], ['2026-11-01', '2026-12-01']]) {
    fireEvent.change(start, { target: { value: from } }); fireEvent.change(end, { target: { value: to } })
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    expect(screen.getByRole('alert').textContent).toContain('최대 30일')
    expect(fetch).toHaveBeenCalledTimes(1)
  }
})

it('상세 조회가 실패하거나 지연되는 동안 이전 조회 결과를 표시하지 않는다', async () => {
  let finish: ((value: Response) => void) | undefined
  const fetch = setup([row])
  render(<ModelTraceMetricsPanel onExpired={vi.fn()} detailPage />)
  await screen.findByText(/조회 환경:/)
  fetch.mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve }))
  fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
  expect(screen.queryByText(/조회 환경:/)).toBeNull()
  finish!(new Response('{}', { status: 503 }))
  expect(await screen.findByRole('alert')).toBeTruthy()
  expect(screen.queryByText(/조회 환경:/)).toBeNull()
})

it('상세 조회의 이전 응답이 늦게 도착해도 선택된 기간의 결과를 유지한다', async () => {
  let finishOld: ((value: Response) => void) | undefined
  const fetch = setup([row])
  fetch.mockImplementationOnce(() => new Promise<Response>((resolve) => { finishOld = resolve }))
  render(<ModelTraceMetricsPanel onExpired={vi.fn()} detailPage />)
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1))
  const oldQuery = new URL(fetch.mock.calls[0][0], 'https://govbiz.test').searchParams
  fireEvent.change(screen.getByLabelText('시작일 (UTC)'), { target: { value: '2026-11-01' } })
  fireEvent.change(screen.getByLabelText('종료일 (UTC)'), { target: { value: '2026-11-02' } })
  fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
  await screen.findByText(/조회 환경:/)
  finishOld!(new Response(JSON.stringify({ from_time: oldQuery.get('from_time'), to_time: oldQuery.get('to_time'), environment: oldQuery.get('environment'), scope: 'observed-model-generations', results: [{ ...row, model: 'old-model' }] })))
  await waitFor(() => expect(screen.getByText(/조회 환경:/).textContent).toContain('2026'))
  fireEvent.click(screen.getByText('기능과 모델별 자세히 보기'))
  expect(await screen.findByText('example-model')).toBeTruthy()
  expect(screen.queryByText('old-model')).toBeNull()
})

it('상세 예시 화면의 기간과 환경은 서버 연결 없이 적용된다', async () => {
  const fetch = vi.fn(); vi.stubGlobal('fetch', fetch)
  render(<MonitoringDemoProvider enabled><ModelTraceMetricsPanel onExpired={vi.fn()} detailPage /></MonitoringDemoProvider>)
  await screen.findByText(/조회 환경:/)
  fireEvent.change(screen.getByLabelText('시작일 (UTC)'), { target: { value: '2026-11-01' } })
  fireEvent.change(screen.getByLabelText('종료일 (UTC)'), { target: { value: '2026-11-02' } })
  fireEvent.change(screen.getByLabelText('모델 실행 환경'), { target: { value: 'all' } })
  fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
  expect(await screen.findByText(/조회 환경: 전체 환경/)).toBeTruthy()
  expect(fetch).not.toHaveBeenCalled()
})
