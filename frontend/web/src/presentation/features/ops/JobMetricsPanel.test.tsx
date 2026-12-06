// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { JobMetricsPanel } from './JobMetricsPanel'
import { MonitoringDemoProvider } from './MonitoringDemoContext'

const row = { feature: 'APPLICATION_DOCUMENT', total: 5, queued: 1, running: 1, succeeded: 2, failed: 1, interrupted: 0, unknown: 0, durationSamples: 3, averageDurationMs: 2500 }
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

function mockResult(features: unknown[], status = 200, requestFeatures: unknown[] = []) {
  const fetch = vi.fn(async (path: string) => {
    const url = new URL(path, 'https://govbiz.test')
    const jobs = url.pathname.endsWith('/jobs')
    return new Response(JSON.stringify({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: jobs ? 'stored-ai-jobs' : 'core-http-requests', features: jobs ? features : requestFeatures }), { status: jobs ? status : 200 })
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}

describe('접수된 작업 결과', () => {
  it('접수와 완료를 구별하고 현재 상태와 시간 표본을 보여준다', async () => {
    const fetch = mockResult([row])
    const report = vi.fn()
    render(<JobMetricsPanel onExpired={vi.fn()} onSummaryChange={report} />)
    const detail = await screen.findByText('작업 종류별 결과와 소요 시간 보기')
    expect(detail.closest('details')?.open).toBe(false)
    fireEvent.click(detail)
    const card = await screen.findByRole('article')
    expect(within(card).getByText('신청 문서 만들기')).toBeTruthy()
    expect(within(card).getByText('총 5건')).toBeTruthy()
    expect(within(card).getByText('2')).toBeTruthy()
    expect(card.textContent).toContain('대기 1건 · 진행 1건 · 실패 1건')
    expect(within(card).getByText(/평균 소요 2.5초 · 시간 기록 3건/)).toBeTruthy()
    expect(screen.getByRole('region', { name: '작업 결과' }).textContent).toContain('저장된 작업')
    const help = screen.getByRole('button', { name: '작업 결과 도움말' })
    expect(help.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(help)
    expect(help.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText(/같은 작업을 다시 접수해도 한 건으로 세며/)).toBeTruthy()
    expect(report).toHaveBeenCalledWith(expect.objectContaining({ status: 'ready', succeeded: 2, failed: 1 }))
    fireEvent.change(screen.getByLabelText('접수 기간 (UTC)'), { target: { value: '1' } })
    const path = fetch.mock.calls.at(-1)![0]
    const query = new URL(path, 'https://govbiz.test').searchParams
    expect(query.get('from')).toBe(query.get('to'))
  })

  it('기록이 없는 작업을 성공이나 실패로 단정하지 않는다', async () => {
    mockResult([{ ...row, total: 0, queued: 0, running: 0, succeeded: 0, failed: 0, durationSamples: 0, averageDurationMs: null }])
    const report = vi.fn()
    render(<JobMetricsPanel onExpired={vi.fn()} onSummaryChange={report} />)
    expect(await screen.findByText('이 기간에 저장된 작업이 없습니다.')).toBeTruthy()
    expect(report).toHaveBeenCalledWith({ status: 'empty' })
  })

  it('불일치한 응답은 결과로 표시하지 않고 다시 조회할 수 있다', async () => {
    const fetch = mockResult([{ ...row, total: 6 }])
    render(<JobMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByRole('alert')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '다시 조회' }))
    expect(fetch).toHaveBeenCalledTimes(3)
  })
  it('저장 작업이 없어도 공고와 에이전트의 HTTP 결과를 별도로 표시한다', async () => {
    mockResult([], 200, [
      { feature: 'AI_SEARCH', total: 5, success: 3, accepted: 1, clientErrors: 0, serverErrors: 1, other: 0 },
      { feature: 'EVIDENCE_QUESTION', total: 2, success: 1, accepted: 0, clientErrors: 1, serverErrors: 0, other: 0 },
      { feature: 'APPLICATION_DOCUMENT', total: 99, success: 0, accepted: 99, clientErrors: 0, serverErrors: 0, other: 0 },
    ])
    const report = vi.fn()
    render(<JobMetricsPanel onExpired={vi.fn()} onSummaryChange={report} />)
    expect(await screen.findByText('이 기간에 저장된 작업이 없습니다.')).toBeTruthy()
    const results = await screen.findByRole('region', { name: '공고·에이전트 요청 결과' })
    expect(within(results).getByText('공고 검색')).toBeTruthy()
    expect(within(results).getByText('공고 근거 답변')).toBeTruthy()
    expect(within(results).getByText('관리자 에이전트')).toBeTruthy()
    expect(within(results).getByText('기록된 요청 5건')).toBeTruthy()
    expect(within(results).getByText('접수 1건 · 그 밖의 응답 0건')).toBeTruthy()
    expect(within(results).getByText(/요청이 없었거나 기록되지 않았을 수 있습니다/)).toBeTruthy()
    expect(within(results).queryByText('기록된 요청 99건')).toBeNull()
    expect(report).toHaveBeenCalledWith({ status: 'empty' })
  })
  it('요청 결과 조회에 실패해도 저장 작업은 표시하고 별도로 재시도한다', async () => {
    const fetch = vi.fn(async (path: string) => {
      const url = new URL(path, 'https://govbiz.test')
      const jobs = url.pathname.endsWith('/jobs')
      return new Response(JSON.stringify({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: jobs ? 'stored-ai-jobs' : 'core-http-requests', features: jobs ? [row] : [] }), { status: jobs ? 200 : 503 })
    })
    vi.stubGlobal('fetch', fetch)
    render(<JobMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByText('작업 종류별 결과와 소요 시간 보기')).toBeTruthy()
    const results = screen.getByRole('region', { name: '공고·에이전트 요청 결과' })
    expect(await within(results).findByRole('alert')).toBeTruthy()
    fireEvent.click(within(results).getByRole('button', { name: '요청 결과 다시 조회' }))
    expect(fetch).toHaveBeenCalledTimes(3)
  })
  it('요청 통계의 인증 오류를 상위로 전달한다', async () => {
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      const url = new URL(path, 'https://govbiz.test')
      return url.pathname.endsWith('/jobs')
        ? new Response(JSON.stringify({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: 'stored-ai-jobs', features: [] }))
        : new Response('{}', { status: 401 })
    }))
    const onExpired = vi.fn()
    render(<JobMetricsPanel onExpired={onExpired} />)
    await screen.findByText('이 기간에 저장된 작업이 없습니다.')
    expect(onExpired).toHaveBeenCalledTimes(1)
  })
  it('기간을 바꾸면 같은 기간을 조회하고 이전 요청 응답과 인증 오류는 무시한다', async () => {
    let resolveOld: ((response: Response) => void) | undefined
    const oldResponse = new Promise<Response>((resolve) => { resolveOld = resolve })
    let requestCount = 0
    const fetch = vi.fn((path: string) => {
      const url = new URL(path, 'https://govbiz.test')
      const from = url.searchParams.get('from'), to = url.searchParams.get('to')
      if (url.pathname.endsWith('/jobs')) return Promise.resolve(new Response(JSON.stringify({ from, to, scope: 'stored-ai-jobs', features: [] })))
      if (++requestCount === 1) return oldResponse
      return Promise.resolve(new Response(JSON.stringify({ from, to, scope: 'core-http-requests', features: [
        { feature: 'AI_SEARCH', total: 1, success: 1, accepted: 0, clientErrors: 0, serverErrors: 0, other: 0 },
      ] })))
    })
    vi.stubGlobal('fetch', fetch)
    const onExpired = vi.fn()
    render(<JobMetricsPanel onExpired={onExpired} />)
    await screen.findByText('이 기간에 저장된 작업이 없습니다.')
    fireEvent.change(screen.getByLabelText('접수 기간 (UTC)'), { target: { value: '1' } })
    expect(await screen.findByText('기록된 요청 1건')).toBeTruthy()
    const queries = fetch.mock.calls.slice(-2).map(([path]) => new URL(path, 'https://govbiz.test').searchParams.toString())
    expect(queries[0]).toBe(queries[1])
    await act(async () => { resolveOld?.(new Response('{}', { status: 401 })); await oldResponse })
    await waitFor(() => expect(onExpired).not.toHaveBeenCalled())
    expect(screen.getByText('기록된 요청 1건')).toBeTruthy()
  })
  it('예시 모드는 실제 서버 호출 없이 가상 작업 결과를 표시한다', async () => {
    const liveFetch = vi.fn()
    vi.stubGlobal('fetch', liveFetch)
    render(<MonitoringDemoProvider enabled><JobMetricsPanel onExpired={vi.fn()} /></MonitoringDemoProvider>)
    expect(await screen.findByText('예시 데이터 · 실제 기록 아님')).toBeTruthy()
    fireEvent.click(await screen.findByText('작업 종류별 결과와 소요 시간 보기'))
    expect(await screen.findByText('신청 문서 만들기')).toBeTruthy()
    expect(liveFetch).not.toHaveBeenCalled()
  })
})
