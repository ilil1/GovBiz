// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { JobMetricsPanel } from './JobMetricsPanel'
import { MonitoringDemoProvider } from './MonitoringDemoContext'

const row = { feature: 'APPLICATION_DOCUMENT', total: 5, queued: 1, running: 1, succeeded: 2, failed: 1, interrupted: 0, unknown: 0, durationSamples: 3, averageDurationMs: 2500 }
const responseText = (count: number) => (_: string, element: Element | null) => element?.tagName === 'P' && element.textContent === `${count}건 정상 응답`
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
  it('완료된 작업을 먼저 보여주고 다른 상태와 전체 종료 시간은 펼쳐 확인한다', async () => {
    const fetch = mockResult([row])
    const report = vi.fn()
    render(<JobMetricsPanel onExpired={vi.fn()} onSummaryChange={report} />)
    const detail = await screen.findByText('기능별 완료와 정상 응답 보기')
    expect(detail.closest('details')?.open).toBe(false)
    fireEvent.click(detail)
    const card = (await screen.findByRole('heading', { name: '신청 문서 만들기' })).closest('article')!
    expect(within(card).getByText('신청 문서 만들기')).toBeTruthy()
    expect(within(card).getByText('저장 작업')).toBeTruthy()
    expect(within(card).getByText('2')).toBeTruthy()
    const otherStates = within(card).getByText('다른 상태와 전체 처리 시간 보기')
    expect(otherStates.closest('details')?.open).toBe(false)
    fireEvent.click(otherStates)
    expect(otherStates.closest('details')?.open).toBe(true)
    expect(card.textContent).toContain('총 5건 · 대기 1건 · 진행 1건 · 실패 1건')
    expect(within(card).getByText(/종료 작업 전체 평균 2.5초 · 시간 기록 3건/)).toBeTruthy()
    expect(within(card).getByText(/성공과 실패 등 종료된 작업의 평균/)).toBeTruthy()
    expect(screen.queryByText('저장 작업 요약')).toBeNull()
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
    expect(await screen.findAllByText('이 기간에 저장된 작업이 없습니다.')).toHaveLength(3)
    expect(report).toHaveBeenCalledWith({ status: 'empty' })
  })

  it('실패만 있는 작업이나 접수만 된 요청을 완료·정상 응답으로 세지 않는다', async () => {
    mockResult([{ ...row, succeeded: 0, failed: 3 }], 200, [
      { feature: 'AI_SEARCH', total: 2, success: 0, accepted: 2, clientErrors: 0, serverErrors: 0, other: 0 },
    ])
    render(<JobMetricsPanel onExpired={vi.fn()} detailPage />)
    const stored = (await screen.findByRole('heading', { name: '신청 문서 만들기' })).closest('article')!
    const http = (await screen.findByRole('heading', { name: '공고 검색' })).closest('article')!
    expect(within(stored).getByText('0')).toBeTruthy()
    expect(within(stored).getByText('다른 상태와 전체 처리 시간 보기').closest('details')?.open).toBe(false)
    expect(within(http).getByText(responseText(0))).toBeTruthy()
    const otherResponses = within(http).getByText('다른 응답 상태 보기')
    expect(otherResponses.closest('details')?.open).toBe(false)
    fireEvent.click(otherResponses)
    expect(within(http).getByText('접수 2건 · 그 밖의 응답 0건')).toBeTruthy()
  })

  it('불일치한 응답은 결과로 표시하지 않고 다시 조회할 수 있다', async () => {
    const fetch = mockResult([{ ...row, total: 6 }], 200, [
      { feature: 'AI_SEARCH', total: 1, success: 1, accepted: 0, clientErrors: 0, serverErrors: 0, other: 0 },
    ])
    render(<JobMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.getByText('기능별 완료와 정상 응답 보기').closest('details')?.open).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: '저장 작업 다시 조회' }))
    expect(fetch).toHaveBeenCalledTimes(3)
    fireEvent.click(screen.getByText('기능별 완료와 정상 응답 보기'))
    expect(await screen.findByText(responseText(1))).toBeTruthy()
  })
  it('저장 작업이 없어도 한 목록에서 공고와 에이전트의 HTTP 결과를 구분해 표시한다', async () => {
    mockResult([], 200, [
      { feature: 'AI_SEARCH', total: 5, success: 3, accepted: 1, clientErrors: 0, serverErrors: 1, other: 0 },
      { feature: 'EVIDENCE_QUESTION', total: 2, success: 1, accepted: 0, clientErrors: 1, serverErrors: 0, other: 0 },
      { feature: 'APPLICATION_DOCUMENT', total: 99, success: 0, accepted: 99, clientErrors: 0, serverErrors: 0, other: 0 },
    ])
    const report = vi.fn()
    render(<JobMetricsPanel onExpired={vi.fn()} onSummaryChange={report} detailPage />)
    expect(await screen.findAllByText('이 기간에 저장된 작업이 없습니다.')).toHaveLength(3)
    const search = (await screen.findByRole('heading', { name: '공고 검색' })).closest('article')!
    expect(screen.getByRole('heading', { name: '공고 근거 답변' })).toBeTruthy()
    expect(screen.getByRole('heading', { name: 'Gov 에이전트' })).toBeTruthy()
    expect(screen.getAllByRole('article')).toHaveLength(6)
    expect(within(screen.getByRole('group', { name: '작업 종류별 결과' })).getAllByRole('article')).toHaveLength(6)
    expect(within(search).getByText('HTTP 요청')).toBeTruthy()
    expect(within(search).getByText(responseText(3)).className).toContain('text-2xl')
    expect(within(search).getByText('건 정상 응답').className).toContain('text-sm')
    const responses = within(search).getByText('다른 응답 상태 보기')
    expect(responses.closest('details')?.open).toBe(false)
    fireEvent.click(responses)
    expect(responses.closest('details')?.open).toBe(true)
    expect(within(search).getByText('기록된 요청 5건 · 요청 오류 0건 · 서버 오류 1건')).toBeTruthy()
    expect(within(search).getByText('접수 1건 · 그 밖의 응답 0건')).toBeTruthy()
    expect(screen.getByText(/요청이 없었거나 기록되지 않았을 수 있습니다/)).toBeTruthy()
    expect(screen.queryByText('기록된 요청 99건')).toBeNull()
    expect(screen.queryByRole('region', { name: '공고·에이전트 요청 결과' })).toBeNull()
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
    expect(await screen.findByText('기능별 완료와 정상 응답 보기')).toBeTruthy()
    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.getByText('기능별 완료와 정상 응답 보기').closest('details')?.open).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: '요청 결과 다시 조회' }))
    expect(fetch).toHaveBeenCalledTimes(3)
    fireEvent.click(screen.getByText('기능별 완료와 정상 응답 보기'))
    expect(await screen.findByRole('heading', { name: '신청 문서 만들기' })).toBeTruthy()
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
    await screen.findAllByText('이 기간에 저장된 작업이 없습니다.')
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
    await screen.findAllByText('이 기간에 저장된 작업이 없습니다.')
    fireEvent.change(screen.getByLabelText('접수 기간 (UTC)'), { target: { value: '1' } })
    expect(await screen.findByText(responseText(1))).toBeTruthy()
    const queries = fetch.mock.calls.slice(-2).map(([path]) => new URL(path, 'https://govbiz.test').searchParams.toString())
    expect(queries[0]).toBe(queries[1])
    await act(async () => { resolveOld?.(new Response('{}', { status: 401 })); await oldResponse })
    await waitFor(() => expect(onExpired).not.toHaveBeenCalled())
    expect(screen.getByText(responseText(1))).toBeTruthy()
  })
  it('예시 모드는 실제 서버 호출 없이 가상 작업 결과를 표시한다', async () => {
    const liveFetch = vi.fn()
    vi.stubGlobal('fetch', liveFetch)
    render(<MonitoringDemoProvider enabled><JobMetricsPanel onExpired={vi.fn()} /></MonitoringDemoProvider>)
    expect(await screen.findByText('예시 데이터 · 실제 기록 아님')).toBeTruthy()
    fireEvent.click(await screen.findByText('기능별 완료와 정상 응답 보기'))
    expect(await screen.findByText('신청 문서 만들기')).toBeTruthy()
    expect(screen.queryByText('저장 작업 요약')).toBeNull()
    expect(screen.getAllByRole('article')).toHaveLength(6)
    expect(liveFetch).not.toHaveBeenCalled()
  })
  it('작업 결과 상세의 예시 안내는 표시하지 않고 가상 결과를 보여준다', async () => {
    const liveFetch = vi.fn()
    vi.stubGlobal('fetch', liveFetch)
    render(<MonitoringDemoProvider enabled><JobMetricsPanel onExpired={vi.fn()} detailPage /></MonitoringDemoProvider>)
    expect(await screen.findByRole('heading', { name: '신청 문서 만들기' })).toBeTruthy()
    expect(screen.queryByText('예시 데이터 · 실제 기록 아님')).toBeNull()
    expect(liveFetch).not.toHaveBeenCalled()
  })
})
