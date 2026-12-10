// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { TraceMetricsPanel } from './TraceMetricsPanel'
import { MonitoringDemoProvider } from './MonitoringDemoContext'

const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const metrics = { from_time: '2026-11-01T00:00:00Z', to_time: '2026-11-08T00:00:00Z', scope: 'observed-root-traces', environment: 'production', results: [{ name: 'search.total', observed: 5, completed: 4, in_progress: 1, errors: 1, warnings: 0, latency_samples: 3, missing_latency: 1, p50_seconds: 1.25, p95_seconds: 2.8 }] }
const withRequestedPeriod = (path: string, body: Record<string, unknown>) => {
  const query = new URL(path, 'https://govbiz.test').searchParams
  return { ...body, from_time: query.get('from_time'), to_time: query.get('to_time') }
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.unstubAllEnvs() })

describe('추적된 실행 집계', () => {
  it('요청 오류와 실행 오류를 합치지 않고 각각 표시한다', async () => {
    const requests = [{ feature: 'AI_SEARCH', total: 100, success: 90, accepted: 0, clientErrors: 0, serverErrors: 10, other: 0, latencySamples: 100, p50UpperMs: 1000, p95UpperMs: 5000 }]
    vi.stubGlobal('fetch', vi.fn((path: string) => {
      const url = new URL(path, 'https://govbiz.test')
      if (url.pathname.endsWith('/jobs')) return Promise.resolve(response({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: 'stored-ai-jobs', features: [{ feature: 'APPLICATION_DOCUMENT', total: 0, queued: 0, running: 0, succeeded: 0, failed: 0, interrupted: 0, unknown: 0, durationSamples: 0, averageDurationMs: null }] }))
      return Promise.resolve(response(withRequestedPeriod(path, metrics)))
    }))
    render(<TraceMetricsPanel embedded requestFeatures={requests} onExpired={vi.fn()} />)
    const search = (await screen.findByRole('heading', { name: '공고 검색' })).closest('article')!
    const value = (label: string) => within(search).getByText(label).closest('div')?.textContent
    expect(value('기록된 요청')).toContain('100건')
    expect(value('정상 응답')).toContain('90건')
    expect(value('오류 응답')).toContain('10건')
    await waitFor(() => expect(value('실행 오류')).toContain('1건'))
    expect(within(search).queryByText('기능 오류')).toBeNull()
  })

  it('문서 생성의 완료 작업을 정상 응답으로 표시한다', async () => {
    const requests = [{ feature: 'APPLICATION_DOCUMENT', total: 8, success: 0, accepted: 8, clientErrors: 0, serverErrors: 0, other: 0, latencySamples: 8, p50UpperMs: 1000, p95UpperMs: 5000 }]
    vi.stubGlobal('fetch', vi.fn((path: string) => {
      const url = new URL(path, 'https://govbiz.test')
      if (url.pathname.endsWith('/jobs')) return Promise.resolve(response({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: 'stored-ai-jobs', features: [{ feature: 'APPLICATION_DOCUMENT', total: 8, queued: 1, running: 0, succeeded: 6, failed: 1, interrupted: 0, unknown: 0, durationSamples: 7, averageDurationMs: 1000 }] }))
      return Promise.resolve(response(withRequestedPeriod(path, metrics)))
    }))
    render(<TraceMetricsPanel embedded requestFeatures={requests} onExpired={vi.fn()} />)
    const document = (await screen.findByRole('heading', { name: '신청 문서 생성' })).closest('article')!
    const value = (label: string) => within(document).getByText(label).closest('div')?.textContent
    expect(await within(document).findByText('6건')).toBeTruthy()
    expect(within(document).getAllByText('정상 응답')).toHaveLength(1)
    expect(within(document).getByText('정상 응답').closest('dt')?.nextElementSibling?.textContent).toContain('6건')
    expect(within(document).queryByText('완료된 작업')).toBeNull()
    expect(value('오류 응답')).toContain('0건')
    expect(value('실행 오류')).toContain('미기록')
  })

  it('수집된 실행이 없으면 실행 오류를 0건으로 단정하지 않는다', async () => {
    const requests = [{ feature: 'AI_SEARCH', total: 2, success: 2, accepted: 0, clientErrors: 0, serverErrors: 0, other: 0, latencySamples: 2, p50UpperMs: 1000, p95UpperMs: 5000 }]
    const onErrorSummary = vi.fn()
    vi.stubGlobal('fetch', vi.fn((path: string) => {
      const url = new URL(path, 'https://govbiz.test')
      if (url.pathname.endsWith('/jobs')) return Promise.resolve(response({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: 'stored-ai-jobs', features: [{ feature: 'APPLICATION_DOCUMENT', total: 0, queued: 0, running: 0, succeeded: 0, failed: 0, interrupted: 0, unknown: 0, durationSamples: 0, averageDurationMs: null }] }))
      const empty = { ...metrics.results[0], observed: 0, completed: 0, in_progress: 0, errors: 0, latency_samples: 0, missing_latency: 0, p50_seconds: null, p95_seconds: null }
      return Promise.resolve(response(withRequestedPeriod(path, { ...metrics, results: [empty] })))
    }))
    render(<TraceMetricsPanel embedded requestFeatures={requests} onErrorSummary={onErrorSummary} onExpired={vi.fn()} />)
    const search = (await screen.findByRole('heading', { name: '공고 검색' })).closest('article')!
    await waitFor(() => expect(within(search).getByText('실행 오류').closest('div')?.textContent).toContain('미기록'))
    expect(onErrorSummary).toHaveBeenCalledWith(expect.objectContaining({ status: 'ready', observed: 0, total: 0 }))
  })

  it('중복 지원 검토 실행을 집계에 표시한다', async () => {
    vi.stubGlobal('fetch', vi.fn((path: string) => Promise.resolve(response(withRequestedPeriod(path, { ...metrics, results: [{ ...metrics.results[0], name: 'combination.total' }] })))))
    render(<TraceMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByText('중복 지원 검토')).toBeTruthy()
    expect(screen.getByText('5건')).toBeTruthy()
    expect(screen.getByText('종료 / 진행 중')).toBeTruthy()
    expect(screen.getByText('4건 / 1건')).toBeTruthy()
  })
  it('로컬 개발 서버에서는 개발 환경의 추적을 기본으로 조회한다', async () => {
    vi.stubEnv('DEV', true)
    vi.stubEnv('MODE', 'development')
    const fetch = vi.fn((path: string) => Promise.resolve(response(withRequestedPeriod(path, { ...metrics, environment: 'development' }))))
    vi.stubGlobal('fetch', fetch)
    render(<TraceMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByText(/조회 환경: 개발/)).toBeTruthy()
    expect(screen.getByLabelText('실행 환경')).toHaveProperty('value', 'development')
    expect(new URL(fetch.mock.calls[0][0], 'https://govbiz.test').searchParams.get('environment')).toBe('development')
  })

  it.each([{ dev: false, mode: 'production' }, { dev: true, mode: 'connected' }])('배포 및 연결 모드($mode)는 운영 환경을 기본으로 조회한다', async ({ dev, mode }) => {
    vi.stubEnv('DEV', dev)
    vi.stubEnv('MODE', mode)
    const fetch = vi.fn((path: string) => Promise.resolve(response(withRequestedPeriod(path, metrics))))
    vi.stubGlobal('fetch', fetch)
    render(<TraceMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByText(/조회 환경: 운영/)).toBeTruthy()
    expect(screen.getByLabelText('실행 환경')).toHaveProperty('value', 'production')
    expect(new URL(fetch.mock.calls[0][0], 'https://govbiz.test').searchParams.get('environment')).toBe('production')
  })

  it('예시 모드에서는 실제 추적 서버에 연결하지 않는다', async () => {
    vi.stubEnv('DEV', true)
    vi.stubEnv('MODE', 'development')
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    render(<MonitoringDemoProvider enabled><TraceMetricsPanel onExpired={vi.fn()} /></MonitoringDemoProvider>)
    expect(await screen.findByText(/예시 데이터 · 실제 실행 기록이 아닙니다/)).toBeTruthy()
    const search = (await screen.findByRole('heading', { name: '공고 검색' })).closest('article')!
    expect(within(search).getByText(/기록된 실행/).textContent).toMatch(/기록된 실행\s*[1-9]\d*건/)
    expect(screen.getByText(/조회 환경: 개발/)).toBeTruthy()
    expect(fetch).not.toHaveBeenCalled()
  })
  it('집계 범위와 누락을 분명히 표시하고 선택 기간을 요청한다', async () => {
    const fetch = vi.fn().mockImplementation((path: string) => Promise.resolve(response(withRequestedPeriod(path, { ...metrics, environment: new URL(path, 'https://govbiz.test').searchParams.get('environment') }))))
    vi.stubGlobal('fetch', fetch)
    render(<TraceMetricsPanel onExpired={vi.fn()} />)
    const panel = await screen.findByRole('region', { name: '추적된 실행 집계' })
    expect(within(panel).getByText(/전체 사용자 요청의 실패율이 아닙니다/)).toBeTruthy()
    const help = within(panel).getByRole('button', { name: '기록된 실행 도움말' })
    expect(help.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(help)
    expect(help.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText(/환경이 기록되지 않은 실행은 전체 환경 또는 환경 미기록을 선택하면 볼 수 있습니다/)).toBeTruthy()
    expect(new URL(fetch.mock.calls[0][0], 'https://govbiz.test').searchParams.get('environment')).toBe('production')
    expect(await within(panel).findByText(/조회 환경: 운영/)).toBeTruthy()
    expect(within(panel).getByText('5건')).toBeTruthy()
    expect(within(panel).getByText('4건 / 1건')).toBeTruthy()
    expect(within(panel).getByText('1건 (25%)')).toBeTruthy()
    expect(within(panel).getByText('2.8초')).toBeTruthy()
    expect(within(panel).queryByText('측정 정보 더 보기')).toBeNull()
    fireEvent.change(within(panel).getByLabelText('집계 기간'), { target: { value: '1' } })
    fireEvent.change(within(panel).getByLabelText('실행 환경'), { target: { value: 'unknown' } })
    fireEvent.click(within(panel).getByRole('button', { name: '집계 조회' }))
    const query = new URL(fetch.mock.calls.at(-1)![0], 'https://govbiz.test').searchParams
    expect(Date.parse(query.get('to_time')!) - Date.parse(query.get('from_time')!)).toBe(86_400_000)
    expect(query.get('environment')).toBe('unknown')
    expect(await within(panel).findByText(/조회 환경: 환경 미기록/)).toBeTruthy()
  })

  it('집계 오류에는 일부 수치를 표시하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response({}, 503)))
    render(<TraceMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.queryByText('5건')).toBeNull()
  })

  it.each(['all', undefined])('서버의 환경 정보가 %s이면 운영 수치를 표시하지 않는다', async (environment) => {
    vi.stubGlobal('fetch', vi.fn((path: string) => Promise.resolve(response(withRequestedPeriod(path, { ...metrics, environment })))))
    render(<TraceMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.queryByText('5건')).toBeNull()
  })

  it('서버의 조회 기간이 요청 기간과 다르면 합계에 사용하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn((path: string) => {
      const body = withRequestedPeriod(path, metrics)
      return Promise.resolve(response({ ...body, from_time: '2020-01-01T00:00:00Z' }))
    }))
    render(<TraceMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.queryByText('5건')).toBeNull()
  })

  it('같은 실행 기능이 중복된 응답은 합계에 사용하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn((path: string) => Promise.resolve(response(withRequestedPeriod(path, { ...metrics, results: [metrics.results[0], metrics.results[0]] })))))
    render(<TraceMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.queryByText('5건')).toBeNull()
  })

  it('시간이 없는 실행을 0초로 표시하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn((path: string) => Promise.resolve(response(withRequestedPeriod(path, { ...metrics, results: [{ ...metrics.results[0], observed: 0, completed: 0, in_progress: 0, errors: 0, latency_samples: 0, missing_latency: 0, p50_seconds: null, p95_seconds: null }] })))))
    render(<TraceMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByText(/선택한 기간과 환경에 기록된 실행이 없습니다/)).toBeTruthy()
    expect(screen.getByText(/기록이 없으면 오류 비율과 걸린 시간을 계산할 수 없습니다/)).toBeTruthy()
  })
})
