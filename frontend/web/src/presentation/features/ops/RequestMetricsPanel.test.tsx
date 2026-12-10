// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useEffect } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { RequestFeatureDetails, RequestMetricsPanel } from './RequestMetricsPanel'
import type { TraceErrorSummary } from './RequestMetricsPanel'
import { MonitoringDemoProvider } from './MonitoringDemoContext'

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

function mockResult(features: unknown[], status = 200) {
  const fetch = vi.fn(async (path: string) => {
    const query = new URL(path, 'https://govbiz.test').searchParams
    const result = { from: query.get('from'), to: query.get('to'), scope: 'core-http-requests' }
    return new Response(JSON.stringify(path.includes('/daily?') ? { ...result, days: [] } : { ...result, features }), { status })
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}

const row = { feature: 'AI_SEARCH', total: 10, success: 5, accepted: 1, clientErrors: 2, serverErrors: 1, other: 1, latencySamples: 9, p50UpperMs: 1000, p95UpperMs: null }

function ReportTraceErrors({ report, value }: { report: (value: TraceErrorSummary) => void; value: TraceErrorSummary }) {
  useEffect(() => { report(value) }, [report, value])
  return null
}

describe('AI 기능 HTTP 요청 집계', () => {
  it('지정한 세 기능에서 요청 오류를 숨기고 다른 기능과 서버 오류는 유지한다', () => {
    const features = ['AI_SEARCH', 'EVIDENCE_QUESTION', 'GOV_AGENT', 'COMBINATION_REVIEW']
    render(<>{features.map((feature) => <article key={feature} aria-label={feature}><RequestFeatureDetails row={{ ...row, feature, clientErrors: feature === 'EVIDENCE_QUESTION' ? 0 : 2 }} /></article>)}</>)
    for (const feature of features.slice(0, 3)) {
      const details = within(screen.getByRole('article', { name: feature }))
      expect(details.queryByText('요청 오류 (4xx)')).toBeNull()
      expect(details.getByText('서버 오류 (5xx)').parentElement?.textContent).toContain('1건')
    }
    expect(within(screen.getByRole('article', { name: 'COMBINATION_REVIEW' })).getByText('요청 오류 (4xx)').parentElement?.textContent).toContain('2건')
  })
  it('응답과 접수를 구분하고 지연 구간의 상한 및 오류 비율을 표시한다', async () => {
    const fetch = mockResult([row])
    const report = vi.fn()
    render(<RequestMetricsPanel onExpired={vi.fn()} onSummaryChange={report} />)
    await screen.findByLabelText('요청 요약')
    const summary = within(screen.getByLabelText('요청 요약'))
    for (const [label, value] of [['기록된 요청', '10건'], ['정상 응답', '5건'], ['서버 오류 (5xx)', '1건'], ['그 밖의 응답', '1건']] as const) {
      expect(summary.getByText(label).closest('dt')?.parentElement?.textContent).toContain(value)
    }
    expect(summary.queryByText('작업 접수')).toBeNull()
    expect(summary.queryByText('요청 오류 (4xx)')).toBeNull()
    expect(summary.queryByText('서비스가 기록한 응답')).toBeNull()
    expect(summary.queryByText('서버의 정상 응답 · 202 제외')).toBeNull()
    expect(summary.queryByText(/기록된 요청의 .*%/)).toBeNull()
    const detail = screen.getByText('기능별 요청과 응답 시간 보기')
    expect(detail.closest('details')?.open).toBe(false)
    fireEvent.click(detail)
    expect(await screen.findByText('기록된 요청 10건')).toBeTruthy()
    const help = screen.getByRole('button', { name: '요청 통계 도움말' })
    expect(help.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText(/Core 도착 전의 실패/)).toBeNull()
    fireEvent.click(help)
    expect(help.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText(/Core 도착 전의 실패/)).toBeTruthy()
    fireEvent.click(help)
    expect(screen.queryByText(/Core 도착 전의 실패/)).toBeNull()
    expect(screen.getByText(/전체 기록 중 10%/)).toBeTruthy()
    expect(screen.getByText(/절반의 요청/).textContent).toContain('1초 이하')
    expect(screen.getByText(/대부분의 요청/).textContent).toContain('120초 초과')
    expect(screen.queryByText(/접수\(202\)는 작업 완료가 아닙니다/)).toBeNull()
    await waitFor(() => expect(report).toHaveBeenCalledWith(expect.objectContaining({ status: 'ready', total: 10, serverErrors: 1 })))
    fireEvent.change(screen.getByLabelText('확인 기간'), { target: { value: '1' } })
    fireEvent.click(screen.getByRole('button', { name: '요청 현황 보기' }))
    const query = new URL(fetch.mock.calls.at(-1)![0], 'https://govbiz.test').searchParams
    expect(query.get('from')).toBe(query.get('to'))
  })
  it('표본이 없으면 지연과 오류 비율을 미측정으로 표시한다', async () => {
    mockResult([{ ...row, total: 0, success: 0, accepted: 0, clientErrors: 0, serverErrors: 0, other: 0, latencySamples: 0, p50UpperMs: null }])
    render(<RequestMetricsPanel onExpired={vi.fn()} />)
    const detail = await screen.findByText('기능별 요청과 응답 시간 보기')
    fireEvent.click(detail)
    expect(await screen.findByText('오류 비율 미측정')).toBeTruthy()
    expect(screen.getByText(/절반의 요청/).textContent).toContain('미측정')
    expect(screen.getByText(/대부분의 요청/).textContent).toContain('미측정')
  })
  it('조회 실패나 불일치한 집계를 정상 결과로 표시하지 않는다', async () => {
    mockResult([{ ...row, total: 11 }])
    const report = vi.fn()
    render(<RequestMetricsPanel onExpired={vi.fn()} onSummaryChange={report} />)
    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.queryByText('기록된 요청 11건')).toBeNull()
    expect(report).toHaveBeenCalledWith({ status: 'error' })
  })
  it('조회 API가 없는 경우 서버 버전을 확인하도록 안내하고 다시 조회한다', async () => {
    const fetch = mockResult([], 404)
    render(<RequestMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByText(/조회 기능이 서버에 없습니다/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '다시 조회' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
  })
  it('AbortSignal 확장 기능이 없는 브라우저에서도 요청을 조회한다', async () => {
    vi.stubGlobal('AbortSignal', undefined)
    mockResult([row])
    render(<RequestMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByText('기록된 요청 10건')).toBeTruthy()
  })
  it('기록이 없으면 0건을 정상 상태로 보고하지 않는다', async () => {
    mockResult([])
    const report = vi.fn()
    render(<RequestMetricsPanel onExpired={vi.fn()} onSummaryChange={report} />)
    expect(await screen.findByText('이 기간에 저장된 요청 기록이 없습니다.')).toBeTruthy()
    expect(report).toHaveBeenCalledWith({ status: 'empty' })
  })
  it('예시 모드는 실제 서버 호출 없이 예시임을 표시한다', async () => {
    const liveFetch = vi.fn()
    vi.stubGlobal('fetch', liveFetch)
    const report = vi.fn()
    render(<MonitoringDemoProvider enabled><RequestMetricsPanel onExpired={vi.fn()} onSummaryChange={report} /></MonitoringDemoProvider>)
    expect(await screen.findByText('예시 데이터 · 실제 기록 아님')).toBeTruthy()
    await waitFor(() => expect(report).toHaveBeenCalledWith(expect.objectContaining({ status: 'ready' })))
    expect(liveFetch).not.toHaveBeenCalled()
  })
  it('요청 통계 상세의 예시 데이터는 안내 문구 없이 표시한다', async () => {
    const liveFetch = vi.fn()
    vi.stubGlobal('fetch', liveFetch)
    const report = vi.fn()
    render(<MonitoringDemoProvider enabled><RequestMetricsPanel onExpired={vi.fn()} onSummaryChange={report} detailPage /></MonitoringDemoProvider>)
    await waitFor(() => expect(report).toHaveBeenCalledWith(expect.objectContaining({ status: 'ready' })))
    expect(screen.queryByText('예시 데이터 · 실제 기록 아님')).toBeNull()
    expect(liveFetch).not.toHaveBeenCalled()
  })
  it('날짜별 기록이 없는 날을 0건으로 채우지 않는다', async () => {
    const fetch = mockResult([row])
    render(<RequestMetricsPanel onExpired={vi.fn()} />)
    await screen.findByText('기록된 요청 10건')
    expect(fetch.mock.calls.some(([path]) => path.includes('/daily?'))).toBe(false)
    fireEvent.click(screen.getByText('날짜별 요청 기록 보기'))
    const chart = await screen.findByRole('region', { name: '날짜별 요청 추세' })
    const graph = within(chart).getByRole('img', { name: /날짜별 요청과 서버 오류 \(5xx\) 막대 그래프/ })
    expect(graph.querySelectorAll('[data-state="missing"]')).toHaveLength(7)
    fireEvent.click(screen.getByText('날짜·기능별 상세 보기'))
    const table = screen.getByRole('table', { name: '날짜와 기능별 기록된 요청 및 오류' })
    expect(within(table).getAllByText('기록 없음')).toHaveLength(7)
  })
  it('기록된 0건과 기록이 없는 날짜를 그래프에서 구분한다', async () => {
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      const query = new URL(path, 'https://govbiz.test').searchParams
      const meta = { from: query.get('from'), to: query.get('to'), scope: 'core-http-requests' }
      const zero = { ...row, total: 0, success: 0, accepted: 0, clientErrors: 0, serverErrors: 0, other: 0, latencySamples: 0, p50UpperMs: null }
      return new Response(JSON.stringify(path.includes('/daily?') ? { ...meta, days: [{ date: meta.to, features: [zero] }] } : { ...meta, features: [row] }))
    }))
    render(<RequestMetricsPanel onExpired={vi.fn()} />)
    fireEvent.click(screen.getByText('날짜별 요청 기록 보기'))
    const chart = await screen.findByRole('region', { name: '날짜별 요청 추세' })
    const graph = within(chart).getByRole('img', { name: /날짜별 요청과 서버 오류 \(5xx\) 막대 그래프/ })
    expect(graph.querySelectorAll('[data-state="missing"]')).toHaveLength(6)
    expect(graph.querySelectorAll('[data-state="recorded"]')).toHaveLength(1)
    expect(within(chart).queryByText('날짜별 수치 보기')).toBeNull()
    expect(graph.querySelector('[data-state="recorded"]')?.getAttribute('title')).toMatch(/요청 0건 · 서버 오류 \(5xx\) 0건/)
    expect(graph.getAttribute('aria-label')).toContain('날짜·기능별 상세 보기')
  })
  it('날짜별 기능과 오류 및 상한을 보여준다', async () => {
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      const query = new URL(path, 'https://govbiz.test').searchParams
      const meta = { from: query.get('from'), to: query.get('to'), scope: 'core-http-requests' }
      const another = { ...row, feature: 'EVIDENCE_QUESTION', total: 5, success: 4, accepted: 0, clientErrors: 0, serverErrors: 1, other: 0, latencySamples: 5 }
      return new Response(JSON.stringify(path.includes('/daily?') ? { ...meta, days: [{ date: meta.to, features: [row, another] }] } : { ...meta, features: [row] }))
    }))
    render(<RequestMetricsPanel onExpired={vi.fn()} />)
    fireEvent.click(screen.getByText('날짜별 요청 기록 보기'))
    const chart = await screen.findByRole('region', { name: '날짜별 요청 추세' })
    const graph = within(chart).getByRole('img', { name: /날짜별 요청과 서버 오류 \(5xx\) 막대 그래프/ })
    expect(graph.querySelectorAll('[data-state="missing"]')).toHaveLength(6)
    expect(graph.querySelectorAll('[data-state="recorded"]')).toHaveLength(1)
    expect(graph.querySelectorAll('time')).toHaveLength(7)
    expect(graph.outerHTML).not.toContain('overflow-x-auto')
    expect(within(chart).queryByText('날짜별 수치 보기')).toBeNull()
    expect(graph.querySelector('[data-state="recorded"]')?.getAttribute('title')).toMatch(/요청 15건 · 서버 오류 \(5xx\) 2건/)
    fireEvent.click(screen.getByText('날짜·기능별 상세 보기'))
    const table = screen.getByRole('table', { name: '날짜와 기능별 기록된 요청 및 오류' })
    expect(within(table).getByText('10건')).toBeTruthy()
    expect(within(table).getByRole('columnheader', { name: '정상 응답' })).toBeTruthy()
    const searchRow = within(table).getByText('공고 검색').closest('tr')!
    expect(within(searchRow).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['공고 검색', '10건', '5건', '1건', '2건', '1건', '1건', '120초 초과'])
    expect(within(table).getAllByText('기록 없음')).toHaveLength(6)
  })
  it('날짜별 조회가 실패해도 기간 합계는 계속 보여준다', async () => {
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      const query = new URL(path, 'https://govbiz.test').searchParams
      if (path.includes('/daily?')) return new Response('', { status: 503 })
      return new Response(JSON.stringify({ from: query.get('from'), to: query.get('to'), scope: 'core-http-requests', features: [row] }))
    }))
    render(<RequestMetricsPanel onExpired={vi.fn()} />)
    expect(await screen.findByText('기록된 요청 10건')).toBeTruthy()
    fireEvent.click(screen.getByText('날짜별 요청 기록 보기'))
    expect(await screen.findByText(/날짜별 기록을 불러오지 못했습니다/)).toBeTruthy()
    expect(screen.getByRole('button', { name: '날짜별 기록 다시 조회' })).toBeTruthy()
  })

  it('요청 오류와 실행 오류를 합산하지 않고 요약과 날짜별 표에 구분한다', async () => {
    const date = new Date().toISOString().slice(0, 10)
    const traceSummary: TraceErrorSummary = { status: 'ready', total: 4, observed: 12, complete: true,
      dailyErrors: [{ date, errors: 4 }], dailyFeatures: [{ date, feature: 'AI_SEARCH', errors: 4 }, { date, feature: 'ASSISTANT', errors: 2 }] }
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      const query = new URL(path, 'https://govbiz.test').searchParams
      const meta = { from: query.get('from'), to: query.get('to'), scope: 'core-http-requests' }
      return new Response(JSON.stringify(path.includes('/daily?') ? { ...meta, days: [{ date, features: [row] }] } : { ...meta, features: [row] }))
    }))
    render(<RequestMetricsPanel onExpired={vi.fn()} detailPage traceMetrics={(_features, _dates, _apply, _target, _status, report) => <ReportTraceErrors report={report} value={traceSummary} />} />)
    const summary = await screen.findByLabelText('요청 요약')
    await waitFor(() => expect(within(summary).getByText('실행 오류').closest('div')?.textContent).toContain('4건'))
    expect(within(summary).getByText('기록된 요청').closest('div')?.textContent).toContain('10건')
    expect(within(summary).getByText('정상 응답').closest('div')?.textContent).toContain('5건')
    expect(within(summary).getByText('오류 응답').closest('dt')?.parentElement?.textContent).toContain('3건')
    expect(within(summary).queryByText('기능 오류')).toBeNull()
    fireEvent.click(await screen.findByText('날짜·기능별 상세 보기'))
    const table = screen.getByRole('table', { name: '날짜와 기능별 기록된 요청 및 오류' })
    const headers = within(table).getAllByRole('columnheader').map((header) => header.textContent)
    const searchRow = within(table).getByText('공고 검색').closest('tr')!
    const searchCells = within(searchRow).getAllByRole('cell').map((cell) => cell.textContent)
    expect(searchCells[headers.indexOf('오류 응답') - 1]).toBe('3건')
    expect(searchCells[headers.indexOf('실행 오류') - 1]).toBe('4건')
    const assistantRow = within(table).getByText('AI 도우미').closest('tr')!
    const assistantCells = within(assistantRow).getAllByRole('cell').map((cell) => cell.textContent)
    expect(assistantCells[headers.indexOf('오류 응답') - 1]).toBe('미기록')
    expect(assistantCells[headers.indexOf('실행 오류') - 1]).toBe('2건')
  })

  it('실행 오류 조회가 실패해도 오류 응답을 정상적으로 표시한다', async () => {
    const traceSummary: TraceErrorSummary = { status: 'error' }
    mockResult([row])
    render(<RequestMetricsPanel onExpired={vi.fn()} traceMetrics={(_features, _dates, _apply, _target, _status, report) => <ReportTraceErrors report={report} value={traceSummary} />} />)
    const summary = await screen.findByLabelText('요청 요약')
    await waitFor(() => expect(within(summary).getByText('실행 오류').closest('div')?.textContent).toContain('조회 불가'))
    await waitFor(() => expect(within(summary).getByText('오류 응답').closest('dt')?.parentElement?.textContent).toContain('3건'))
  })

  it('실행 기록이 없으면 오류 0건이 아닌 미기록으로 표시한다', async () => {
    const traceSummary: TraceErrorSummary = { status: 'ready', total: 0, observed: 0, complete: true, dailyErrors: [], dailyFeatures: [] }
    mockResult([row])
    const { rerender } = render(<RequestMetricsPanel onExpired={vi.fn()} traceMetrics={(_features, _dates, _apply, _target, _status, report) => <ReportTraceErrors report={report} value={traceSummary} />} />)
    const summary = await screen.findByLabelText('요청 요약')
    await waitFor(() => expect(within(summary).getByText('실행 오류').closest('dt')?.parentElement?.textContent).toContain('미기록'))
    const withExecution: TraceErrorSummary = { ...traceSummary, observed: 5 }
    rerender(<RequestMetricsPanel onExpired={vi.fn()} traceMetrics={(_features, _dates, _apply, _target, _status, report) => <ReportTraceErrors report={report} value={withExecution} />} />)
    await waitFor(() => expect(within(summary).getByText('실행 오류').closest('dt')?.parentElement?.textContent).toContain('0건'))
  })
})
