// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createAppStore } from '../../../app/store'
import { AdminAiCostsPage } from '../admin/view/AdminAiCostsPage'
import { exampleCostUseCases, MonitoringDemoProvider, useMonitoringDemo } from './MonitoringDemoContext'

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.unstubAllEnvs() })

function Probe() {
  const { isExample, monitoringFetch } = useMonitoringDemo()
  return <>
    <p>{isExample ? '예시 데이터' : '실제 데이터'}</p>
    <button onClick={async () => {
      const response = await monitoringFetch('/api/v1/admin/ai-request-metrics?from=2026-11-01&to=2026-11-02')
      const body = await response.json()
      document.getElementById('result')!.textContent = String(body.features[0].total)
    }}>요청 조회</button>
    <button onClick={async () => {
      try { await monitoringFetch('/api/v1/admin/ai-costs/sync', { method: 'POST' }) }
      catch { document.getElementById('result')!.textContent = '쓰기 차단' }
    }}>쓰기 시도</button>
    <button onClick={async () => {
      try { await monitoringFetch('/api/v1/ops/private') }
      catch { document.getElementById('result')!.textContent = '알 수 없는 경로 차단' }
    }}>다른 경로</button>
    <output id="result" />
  </>
}

describe('실사용 화면의 예시 모드', () => {
  it('예시 GET은 실제 네트워크 없이 반환하고 쓰기·다른 경로를 차단한다', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    render(<MonitoringDemoProvider enabled><Probe /></MonitoringDemoProvider>)
    expect(screen.getByText('예시 데이터')).toBeTruthy()
    fireEvent.click(screen.getByText('요청 조회'))
    expect(await screen.findByText('47')).toBeTruthy()
    fireEvent.click(screen.getByText('쓰기 시도'))
    expect(await screen.findByText('쓰기 차단')).toBeTruthy()
    fireEvent.click(screen.getByText('다른 경로'))
    expect(await screen.findByText('알 수 없는 경로 차단')).toBeTruthy()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('선택하지 않은 기본 모드는 기존 실제 fetch를 사용한다', async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ features: [{ total: 7 }] })))
    vi.stubGlobal('fetch', fetch)
    render(<MonitoringDemoProvider enabled={false}><Probe /></MonitoringDemoProvider>)
    expect(screen.getByText('실제 데이터')).toBeTruthy()
    fireEvent.click(screen.getByText('요청 조회'))
    expect(await screen.findByText('7')).toBeTruthy()
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('실제 Core 집계는 설정된 Core 주소와 쿠키를 쓰고 Ops 집계는 같은 origin을 사용한다', async () => {
    vi.stubEnv('VITE_CORE_API_BASE_URL', 'https://core.example.test/')
    const fetch = vi.fn().mockResolvedValue(new Response('{}'))
    vi.stubGlobal('fetch', fetch)
    const captured: { request: typeof globalThis.fetch | null } = { request: null }
    function Capture() { captured.request = useMonitoringDemo().monitoringFetch; return null }
    render(<MonitoringDemoProvider enabled={false}><Capture /></MonitoringDemoProvider>)
    await captured.request!('/api/v1/admin/ai-request-metrics?from=2026-11-01&to=2026-11-02', { credentials: 'same-origin' })
    expect(fetch).toHaveBeenNthCalledWith(1, 'https://core.example.test/api/v1/admin/ai-request-metrics?from=2026-11-01&to=2026-11-02', { credentials: 'include' })
    await captured.request!('/api/v1/ops/trace-metrics', { credentials: 'same-origin' })
    expect(fetch).toHaveBeenNthCalledWith(2, '/api/v1/ops/trace-metrics', { credentials: 'same-origin' })
  })

  it('각 예시 집계가 기간·합계에 맞고 취소된 요청을 처리한다', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const captured: { request: typeof globalThis.fetch | null } = { request: null }
    function Capture() { captured.request = useMonitoringDemo().monitoringFetch; return null }
    render(<MonitoringDemoProvider enabled><Capture /></MonitoringDemoProvider>)
    const request = captured.request!
    const query = 'from=2026-11-01&to=2026-11-02'
    const summary = await (await request(`/api/v1/admin/ai-request-metrics?${query}`)).json()
    const daily = await (await request(`/api/v1/admin/ai-request-metrics/daily?${query}`)).json()
    expect(daily.days).toHaveLength(2)
    expect(summary.features[0].total).toBe(daily.days.reduce((sum: number, day: { features: { total: number }[] }) => sum + day.features[0].total, 0))
    const jobs = await (await request(`/api/v1/admin/ai-request-metrics/jobs?${query}`)).json()
    for (const job of jobs.features) expect(job.total).toBe(job.queued + job.running + job.succeeded + job.failed + job.interrupted + job.unknown)
    const coverage = await (await request(`/api/v1/admin/ai-costs/trace-coverage?${query}`)).json()
    expect(coverage.features.every((item: { calls: number; linkedCalls: number }) => item.linkedCalls <= item.calls)).toBe(true)
    const trace = await (await request('/api/v1/ops/trace-metrics?from_time=2026-11-01T00%3A00%3A00Z&to_time=2026-11-02T00%3A00%3A00Z&environment=production')).json()
    expect(trace.environment).toBe('production')
    const controller = new AbortController(); controller.abort()
    await expect(request(`/api/v1/admin/ai-request-metrics?${query}`, { signal: controller.signal })).rejects.toMatchObject({ name: 'AbortError' })
    expect(fetch).not.toHaveBeenCalled()
  })

  it('날짜별 예시 요청과 오류가 달라지고 모든 기간 집계와 일치한다', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const captured: { request: typeof globalThis.fetch | null } = { request: null }
    function Capture() { captured.request = useMonitoringDemo().monitoringFetch; return null }
    render(<MonitoringDemoProvider enabled><Capture /></MonitoringDemoProvider>)
    const request = captured.request!
    const query = 'from=2026-11-01&to=2026-11-14'
    const daily = await (await request(`/api/v1/admin/ai-request-metrics/daily?${query}`)).json()
    const summary = await (await request(`/api/v1/admin/ai-request-metrics?${query}`)).json()
    const singleDay = await (await request('/api/v1/admin/ai-request-metrics/daily?from=2026-11-04&to=2026-11-04')).json()
    expect(singleDay.days[0]).toEqual(daily.days[3])

    type Row = { feature: string; total: number; success: number; accepted: number; clientErrors: number; serverErrors: number; other: number; latencySamples: number }
    const expectedFeatures = ['AI_SEARCH', 'EVIDENCE_QUESTION', 'SEARCH_CONVERSATION', 'ASSISTANT', 'GOV_AGENT', 'APPLICATION_DISCOVERY', 'APPLICATION_SECTION', 'APPLICATION_DOCUMENT', 'COMBINATION_REVIEW']
    expect((summary.features as Row[]).map((row) => row.feature).sort()).toEqual(expectedFeatures.toSorted())
    const counts = daily.days.map((day: { features: Row[] }) => day.features.reduce((sum, row) => sum + row.total, 0))
    const errors = daily.days.map((day: { features: Row[] }) => day.features.reduce((sum, row) => sum + row.serverErrors, 0))
    expect((summary.features as Row[]).find((row) => row.feature === 'GOV_AGENT')?.success).toBeGreaterThan(0)
    expect(new Set(counts).size).toBeGreaterThan(2)
    expect(new Set(errors).size).toBeGreaterThan(1)
    for (const day of daily.days as { features: Row[] }[]) {
      expect(day.features.map((row) => row.feature).sort()).toEqual(expectedFeatures.toSorted())
      expect(day.features.find((row) => row.feature === 'GOV_AGENT')?.success).toBeGreaterThan(0)
      for (const feature of ['APPLICATION_DISCOVERY', 'APPLICATION_DOCUMENT', 'COMBINATION_REVIEW']) {
        expect(day.features.find((row) => row.feature === feature)?.accepted).toBeGreaterThan(0)
      }
      for (const row of day.features) {
        expect(row.total).toBe(row.success + row.accepted + row.clientErrors + row.serverErrors + row.other)
        expect(row.serverErrors).toBeLessThanOrEqual(row.total)
        expect(row.latencySamples).toBeLessThanOrEqual(row.total)
      }
    }
    for (const row of summary.features as Row[]) {
      for (const field of ['total', 'success', 'accepted', 'clientErrors', 'serverErrors', 'other', 'latencySamples'] as const) {
        const sum = (daily.days as { features: Row[] }[]).reduce((value, day) => value + day.features.find((feature) => feature.feature === row.feature)![field], 0)
        expect(row[field]).toBe(sum)
      }
    }
    expect(fetch).not.toHaveBeenCalled()
  })

  it('예시 실행 오류는 UTC 날짜별 값을 누락 없이 제공하고 겹치는 기간에도 동일하다', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const captured: { request: typeof globalThis.fetch | null } = { request: null }
    function Capture() { captured.request = useMonitoringDemo().monitoringFetch; return null }
    render(<MonitoringDemoProvider enabled><Capture /></MonitoringDemoProvider>)
    const request = captured.request!
    const path = '/api/v1/ops/trace-metrics?environment=development&include_daily=true&'
    const full = await (await request(`${path}from_time=2026-11-01T00%3A00%3A00Z&to_time=2026-11-15T00%3A00%3A00Z`)).json()
    const overlap = await (await request(`${path}from_time=2026-11-04T00%3A00%3A00Z&to_time=2026-11-10T00%3A00%3A00Z`)).json()
    type Row = { name: string; errors: number; daily_errors: Array<{ date: string; errors: number }> }
    expect(full.results).toHaveLength(4)
    for (const row of full.results as Row[]) {
      expect(row.daily_errors).toHaveLength(14)
      expect(row.errors).toBe(row.daily_errors.reduce((sum, day) => sum + day.errors, 0))
      const sameFeature = (overlap.results as Row[]).find((item) => item.name === row.name)!
      expect(sameFeature.daily_errors).toEqual(row.daily_errors.slice(3, 9))
    }
    expect(fetch).not.toHaveBeenCalled()
  })

  it('예시 요청과 실행은 같은 가상 기록을 사용하고 임의 시각과 환경별 조회에도 일치한다', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const captured: { request: typeof globalThis.fetch | null } = { request: null }
    function Capture() { captured.request = useMonitoringDemo().monitoringFetch; return null }
    render(<MonitoringDemoProvider enabled><Capture /></MonitoringDemoProvider>)
    const request = captured.request!
    const daily = await (await request('/api/v1/admin/ai-request-metrics/daily?from=2026-11-01&to=2026-11-02')).json()
    const trace = async (from: string, to: string, environment = 'all') => {
      const query = new URLSearchParams({ from_time: from, to_time: to, environment, include_daily: 'true' })
      return (await request(`/api/v1/ops/trace-metrics?${query}`)).json()
    }
    const start = '2026-11-01T00:00:00Z'; const middle = '2026-11-01T12:00:00Z'; const end = '2026-11-03T00:00:00Z'
    const full = await trace(start, end)
    const first = await trace(start, middle)
    const second = await trace(middle, end)
    const production = await trace(start, end, 'production')
    const development = await trace(start, end, 'development')
    const unknown = await trace(start, end, 'unknown')
    const other = await trace(start, end, 'other')
    const mappings = [
      ['search.total', 'AI_SEARCH'], ['evidence.total', 'EVIDENCE_QUESTION'],
      ['assistant.total', 'ASSISTANT'], ['combination.total', 'COMBINATION_REVIEW'],
    ] as const
    for (const [name, feature] of mappings) {
      const result = full.results.find((row: { name: string }) => row.name === name)
      const requests = daily.days.map((day: { features: Array<{ feature: string; total: number; success: number; accepted: number; serverErrors: number }> }) => day.features.find((row) => row.feature === feature)!)
      const successful = requests.reduce((sum: number, row: { success: number }) => sum + row.success, 0)
      const traceable = requests.reduce((sum: number, row: { success: number; accepted: number; serverErrors: number }) => sum + row.success + row.accepted + row.serverErrors, 0)
      const serverErrors = requests.reduce((sum: number, row: { serverErrors: number }) => sum + row.serverErrors, 0)
      expect(result.observed).toBeGreaterThanOrEqual(successful)
      expect(result.observed).toBeLessThanOrEqual(traceable)
      expect(result.errors).toBeLessThanOrEqual(serverErrors)
      expect(result.observed).toBe(result.completed + result.in_progress)
      expect(result.errors + result.warnings).toBeLessThanOrEqual(result.completed)
      expect(result.latency_samples + result.missing_latency).toBe(result.completed)
      expect(result.errors).toBe(result.daily_errors.reduce((sum: number, day: { errors: number }) => sum + day.errors, 0))
      expect(result.observed).toBe(first.results.find((row: { name: string }) => row.name === name).observed + second.results.find((row: { name: string }) => row.name === name).observed)
      expect(result.observed).toBe([production, development, unknown, other].reduce((sum, part) => sum + part.results.find((row: { name: string }) => row.name === name).observed, 0))
    }
    expect(fetch).not.toHaveBeenCalled()
  })

  it('예시 비용은 실제 조회와 동기화·가격 쓰기 없이 제공된다', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const result = await exampleCostUseCases.getSummary.execute('2026-11-01', '2026-11-02')
    expect(result.from).toBe('2026-11-01')
    expect(result.totals.calls).toBeGreaterThan(0)
    expect(result.byFeature.length).toBeGreaterThan(1)
    expect(result.byModel.length).toBeGreaterThan(1)
    expect(result.topAccounts.length).toBeGreaterThan(1)
    expect(result.comparison?.days).toHaveLength(2)
    for (const groups of [result.byFeature, result.byModel, result.topAccounts]) {
      expect(groups.reduce((sum, group) => sum + group.totals.calls, 0)).toBe(result.totals.calls)
      expect(groups.reduce((sum, group) => sum + Math.round(Number(group.totals.estimatedUsd) * 1_000_000), 0)).toBe(Math.round(Number(result.totals.estimatedUsd) * 1_000_000))
    }
    expect(result.comparison?.days.reduce((sum, day) => sum + day.totals.calls, 0)).toBe(result.totals.calls)
    expect(result.comparison?.days.reduce((sum, day) => sum + Math.round(Number(day.totals.estimatedUsd) * 1_000_000), 0)).toBe(Math.round(Number(result.totals.estimatedUsd) * 1_000_000))
    expect(result.comparison?.days.reduce((sum, day) => sum + Math.round(Number(day.actualUsd) * 1_000_000), 0)).toBe(Math.round(Number(result.actualUsd) * 1_000_000))
    const overlapping = await exampleCostUseCases.getSummary.execute('2026-11-02', '2026-11-03')
    expect(result.comparison?.days[1]).toEqual(overlapping.comparison?.days[0])
    expect(result.comparison?.days[0].totals.calls).not.toBe(result.comparison?.days[1].totals.calls)
    await expect(exampleCostUseCases.sync.execute()).rejects.toThrow('read only')
    await expect(exampleCostUseCases.addPrice.execute()).rejects.toThrow('read only')
    expect(fetch).not.toHaveBeenCalled()
  })

  it('실제 비용 화면도 예시 모드에서는 읽기 전용으로 렌더링한다', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    render(<Provider store={createAppStore()}><MemoryRouter><MonitoringDemoProvider enabled><AdminAiCostsPage /></MonitoringDemoProvider></MemoryRouter></Provider>)
    expect(await screen.findByText(/예시 데이터 · 아래 사용량과 비용/)).toBeTruthy()
    expect((await screen.findAllByText(/example-model/)).length).toBeGreaterThan(1)
    expect(screen.queryByRole('button', { name: '사용량·비용 가져오기' })).toBeNull()
    expect(screen.queryByRole('button', { name: /가격 추가/ })).toBeNull()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('모니터링 비용 상세는 내용을 바로 보여주고 예시 상태로 돌아간다', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    render(<Provider store={createAppStore()}><MemoryRouter><MonitoringDemoProvider enabled><AdminAiCostsPage title="사용량과 비용" monitoringDetail monitoringBackTo="/ops/usage?example=1"><p>예시 모드 안내</p></AdminAiCostsPage></MonitoringDemoProvider></MemoryRouter></Provider>)
    expect(screen.getByRole('heading', { level: 1, name: '사용량과 비용' })).toBeTruthy()
    expect(screen.getByText('예시 모드 안내')).toBeTruthy()
    const back = screen.getByRole('link', { name: '실사용 모니터링으로 돌아가기' })
    expect(back.getAttribute('href')).toBe('/ops/usage?example=1')
    const costs = await screen.findByRole('region', { name: 'AI 사용량과 비용' })
    expect(costs.closest('details')).toBeNull()
    expect(await within(costs).findByRole('region', { name: '앱 사용량 요약' })).toBeTruthy()
    expect(within(costs).getByRole('region', { name: '기능별' })).toBeTruthy()
    expect(within(costs).getByRole('region', { name: '모델별' })).toBeTruthy()
    expect(within(costs).getByRole('region', { name: '날짜별' })).toBeTruthy()
    const account = within(costs).getByText('minji@example.invalid')
    expect(account.closest('a')).toBeNull()
    expect(screen.queryByText(/예시 데이터 · 아래 사용량과 비용/)).toBeNull()
    const help = within(costs).getByRole('button', { name: '비용 계산 기준 도움말' })
    expect(help.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText(/선택된 OpenAI 프로젝트·조직 범위의 Core 밖 호출도 포함/)).toBeNull()
    fireEvent.click(help)
    expect(help.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText(/선택된 OpenAI 프로젝트·조직 범위의 Core 밖 호출도 포함/)).toBeTruthy()
    fireEvent.click(help)
    expect(help.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByRole('button', { name: '사용량·비용 가져오기' })).toBeNull()
    expect(screen.queryByRole('button', { name: /가격 추가/ })).toBeNull()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('모니터링 비용 화면은 앱 기록을 먼저 보여주고 조회된 기간을 표시한다', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    render(<Provider store={createAppStore()}><MemoryRouter><MonitoringDemoProvider enabled><AdminAiCostsPage compact /></MonitoringDemoProvider></MemoryRouter></Provider>)
    const title = screen.getByText('비용은 얼마나 들었나요?')
    expect(title.closest('details')?.open).toBe(false)
    fireEvent.click(title)
    expect(title.closest('details')?.open).toBe(true)
    const application = await screen.findByRole('region', { name: '앱 사용량 요약' })
    const comparison = await screen.findByRole('region', { name: '비용 요약' })
    const from = (screen.getByLabelText('시작일 (UTC)') as HTMLInputElement).value
    const to = (screen.getByLabelText('종료일 (UTC)') as HTMLInputElement).value
    const sample = await exampleCostUseCases.getSummary.execute(from, to)
    expect(application.compareDocumentPosition(comparison) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(application).getByText('앱 기록 추정 비용')).toBeTruthy()
    expect(within(application).getByText(`$${sample.totals.estimatedUsd}`)).toBeTruthy()
    expect(within(comparison).getByText('실제 비용(OpenAI)')).toBeTruthy()
    expect(within(comparison).getByText(`$${sample.actualUsd}`)).toBeTruthy()
    expect(screen.queryByText(/최종 청구액이 아닐 수 있습니다/)).toBeNull()
    expect(screen.queryByText(/진행 중인 UTC 날짜를 포함해요/)).toBeNull()
    expect(screen.queryByText(/^\d{4}-\d{2}-\d{2} ~ \d{4}-\d{2}-\d{2} · UTC$/)).toBeNull()
    const period = screen.getByText(/조회된 기간:/)
    expect(screen.getByRole('form', { name: '기간' }).parentElement?.nextElementSibling).toBe(period)
    const appliedPeriod = period.textContent
    fireEvent.change(screen.getByLabelText('시작일 (UTC)'), { target: { value: '2020-01-01' } })
    fireEvent.change(screen.getByLabelText('종료일 (UTC)'), { target: { value: '2020-01-05' } })
    expect(screen.getByText(/조회된 기간:/).textContent).toBe(appliedPeriod)
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    expect(await screen.findByText('조회된 기간: 2020-01-01 ~ 2020-01-05')).toBeTruthy()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('불러온 OpenAI 비용이 없을 때 0원이 아닌 미확인으로 표시한다', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const sample = await exampleCostUseCases.getSummary.execute('2026-11-01', '2026-11-02')
    vi.spyOn(exampleCostUseCases.getSummary, 'execute').mockResolvedValue({ ...sample, comparison: null, actualUsd: null, actualConfigured: false, actualFetchedAt: null })
    render(<Provider store={createAppStore()}><MemoryRouter><MonitoringDemoProvider enabled><AdminAiCostsPage compact /></MonitoringDemoProvider></MemoryRouter></Provider>)
    fireEvent.click(screen.getByText('비용은 얼마나 들었나요?'))
    const comparison = await screen.findByRole('region', { name: '비용 요약' })
    expect(within(comparison).getAllByText('미확인')).toHaveLength(4)
    expect(within(comparison).queryByText('$0.000000')).toBeNull()
    expect(within(screen.getByRole('region', { name: '앱 사용량 요약' })).getByText(`$${sample.totals.estimatedUsd}`)).toBeTruthy()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('접힌 비용 영역에서도 조회 실패를 알리고 열어서 재시도할 수 있다', async () => {
    vi.spyOn(exampleCostUseCases.getSummary, 'execute').mockRejectedValue(new Error('unavailable'))
    render(<Provider store={createAppStore()}><MemoryRouter><MonitoringDemoProvider enabled><AdminAiCostsPage compact /></MonitoringDemoProvider></MemoryRouter></Provider>)
    expect(await screen.findByText('조회하지 못했습니다. 열어서 다시 시도해 주세요.')).toBeTruthy()
    const title = screen.getByText('비용은 얼마나 들었나요?')
    expect(title.closest('details')?.open).toBe(false)
    fireEvent.click(title)
    expect(title.closest('details')?.open).toBe(true)
    expect(await screen.findByRole('button', { name: '다시 시도' })).toBeTruthy()
  })
})
