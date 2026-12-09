// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { MonitoringDemoProvider } from './MonitoringDemoContext'
import { MonitoringDetailPage } from './MonitoringDetailPage'

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('실사용 모니터링 상세 페이지', () => {
  it.each([
    ['requests', '요청 통계', 'AI 기능 HTTP 요청 집계'],
    ['jobs', '완료된 작업과 정상 응답', '작업 종류별 결과'],
    ['models', '모델 실행', '수집된 모델 실행 요약'],
    ['traces', '추적 수집과 연결', '기능별 추적 번호 기록 표'],
  ] as const)('예시 %s 상세는 해당 집계만 열고 예시 상태로 돌아간다', async (section, title, label) => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDemoProvider enabled><MonitoringDetailPage section={section} onExpired={vi.fn()} modeBanner={<p>예시 화면을 보고 있습니다</p>} /></MonitoringDemoProvider></MemoryRouter>)
    expect(screen.getByRole('heading', { level: 1, name: title })).toBeTruthy()
    expect(screen.getByText('예시 화면을 보고 있습니다')).toBeTruthy()
    expect(screen.getByRole('link', { name: '실사용 모니터링으로 돌아가기', hidden: true }).getAttribute('href')).toBe('/ops/usage?example=1')
    if (section !== 'requests') expect(screen.getByRole('link', { name: '전체 현황으로 돌아가기' }).getAttribute('href')).toBe('/ops/usage?example=1')
    expect(await screen.findByLabelText(label)).toBeTruthy()
    if (section === 'jobs') {
      const jobs = within(screen.getByRole('region', { name: '작업 결과' }))
      expect(jobs.getByRole('link', { name: '전체 현황으로 돌아가기' }).getAttribute('href')).toBe('/ops/usage?example=1')
      expect(jobs.getByLabelText('시작일 (UTC)')).toBeTruthy()
      expect(jobs.getByLabelText('종료일 (UTC)')).toBeTruthy()
      expect(jobs.getByRole('button', { name: '기간 적용' })).toBeTruthy()
      const header = screen.getByRole('region', { name: '작업 결과' }).firstElementChild as HTMLElement
      expect(within(header).getByRole('link', { name: '전체 현황으로 돌아가기' })).toBeTruthy()
      expect(within(header).queryByLabelText('시작일 (UTC)')).toBeNull()
      expect(header.nextElementSibling?.contains(jobs.getByLabelText('시작일 (UTC)'))).toBe(true)
      expect(header.nextElementSibling?.contains(jobs.getByRole('button', { name: '기간 적용' }))).toBe(true)
      expect(await screen.findByRole('heading', { name: '신청 문서 만들기' })).toBeTruthy()
      expect(await screen.findByRole('heading', { name: '공고 검색' })).toBeTruthy()
      expect(screen.queryByText('저장 작업 요약')).toBeNull()
      expect(screen.getByText('기능별 완료와 정상 응답 보기').closest('details')?.open).toBe(true)
      expect(await jobs.findByText(/조회 완료.*한국 시간/)).toBeTruthy()
      expect(screen.queryByRole('region', { name: 'AI 기능 HTTP 요청 집계' })).toBeNull()
    }
    if (section === 'requests') {
      expect(screen.queryByRole('region', { name: '작업 결과' })).toBeNull()
      const requests = within(screen.getByRole('region', { name: 'AI 기능 HTTP 요청 집계' }))
      expect(requests.queryByLabelText('요청 조회 기간 (UTC)')).toBeNull()
      expect(requests.queryByRole('button', { name: '요청 새로고침' })).toBeNull()
      const featureDetails = (await screen.findByText('기능별 요청과 실행 살펴보기')).closest('details')!
      expect(featureDetails.open).toBe(true)
      const title = requests.getByRole('heading', { name: '요청 통계' })
      const filterForm = requests.getByRole('button', { name: '집계 조회' }).closest('form')!
      const summary = await requests.findByLabelText('요청 요약')
      expect(title.compareDocumentPosition(filterForm) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(filterForm.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(summary.compareDocumentPosition(featureDetails) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(within(featureDetails).queryByRole('button', { name: '집계 조회' })).toBeNull()
      expect(await screen.findByRole('region', { name: '날짜별 요청 추세' })).toBeTruthy()
      const merged = await within(featureDetails).findByRole('region', { name: '기능별 요청과 실행 집계' })
      const search = (await within(merged).findByRole('heading', { name: '공고 검색' })).closest('article')!
      expect(search.textContent).toContain('기록된 요청')
      await waitFor(() => expect(search.textContent).toContain('기록된 실행'))
      const document = (await within(merged).findByRole('heading', { name: '신청 문서 생성' })).closest('article')!
      expect(within(document).queryByText('접수')).toBeNull()
      expect(within(document).getByText('정상 응답').parentElement?.textContent).toContain('0건')
      expect(within(document).getByText('서버 오류 (5xx)')).toBeTruthy()
      expect(await screen.findByRole('region', { name: '추적 연결 현황' })).toBeTruthy()
    }
    if (section === 'models') {
      const model = within(screen.getByRole('region', { name: '수집된 모델 실행 현황' }))
      expect(model.getByLabelText('시작일 (UTC)')).toBeTruthy()
      expect(model.getByLabelText('종료일 (UTC)')).toBeTruthy()
      expect(model.getByLabelText('모델 실행 환경')).toBeTruthy()
      expect(model.getByRole('button', { name: '기간 적용' })).toBeTruthy()
      expect(await model.findByText(/조회 완료.*한국 시간/)).toBeTruthy()
      expect(screen.getByText('기능과 모델별 자세히 보기').closest('details')?.open).toBe(true)
    }
    expect(fetch).not.toHaveBeenCalled()
    if (section === 'traces' || section === 'requests') expect(screen.queryByRole('link', { name: 'AI 실행 추적' })).toBeNull()
  })

  it('요청 통계는 상단에서 전체 현황으로 돌아간다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 503 })))
    render(<MemoryRouter><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MemoryRouter>)
    expect(screen.getByRole('link', { name: '실사용 모니터링' }).getAttribute('href')).toBe('/ops/usage')
    expect(screen.getByRole('link', { name: '실사용 모니터링으로 돌아가기', hidden: true }).getAttribute('href')).toBe('/ops/usage')
    expect(screen.queryByRole('link', { name: '전체 현황으로 돌아가기' })).toBeNull()
    expect(screen.queryByText(/이 화면은 기록된 HTTP 요청을 집계합니다/)).toBeNull()
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(4))
    expect(within(screen.getByText('기능별 요청과 실행 살펴보기').closest('details')!).getByText(/실행 기록을/)).toBeTruthy()
    expect(screen.getByRole('link', { name: 'AI 실행 추적' }).getAttribute('href')).toBe('/ops/traces')
  })

  it('요청 조회가 실패해도 통합 영역에서 추적 실행을 확인한다', async () => {
    const fetch = vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      if (url.pathname.endsWith('/trace-metrics')) return new Response(JSON.stringify({
        from_time: url.searchParams.get('from_time'), to_time: url.searchParams.get('to_time'),
        environment: url.searchParams.get('environment'), scope: 'observed-root-traces',
        results: [{ name: 'search.total', observed: 2, completed: 2, in_progress: 0, errors: 0, warnings: 0, latency_samples: 2, missing_latency: 0, p50_seconds: 1, p95_seconds: 2 }],
      }))
      return new Response('{}', { status: 503 })
    })
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MemoryRouter>)
    const features = screen.getByText('기능별 요청과 실행 살펴보기').closest('details')!
    expect(await within(features).findByText('기록된 실행')).toBeTruthy()
    expect(within(features).getByText('2건')).toBeTruthy()
    const feature = within(features).getByRole('heading', { name: '공고 검색' }).closest('article')!
    expect(within(feature).getByText('실행 중 발생한 오류')).toBeTruthy()
    expect(within(feature).queryByText('정상 응답')).toBeNull()
    expect(within(feature).queryByText('서버 오류 (5xx)')).toBeNull()
    expect(screen.getByText(/요청 현황을 불러오지 못했습니다/)).toBeTruthy()
  })

  it('같은 기능의 요청과 실행을 하나의 항목에 표시하고 요청 전용 기능도 유지한다', async () => {
    const requests = ['AI_SEARCH', 'EVIDENCE_QUESTION', 'ASSISTANT', 'COMBINATION_REVIEW', 'GOV_AGENT', 'UNKNOWN_FEATURE']
    const traces = ['search.total', 'evidence.total', 'assistant.total', 'combination.total']
    const fetch = vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      if (url.pathname.endsWith('/trace-metrics')) return new Response(JSON.stringify({
        from_time: url.searchParams.get('from_time'), to_time: url.searchParams.get('to_time'),
        environment: url.searchParams.get('environment'), scope: 'observed-root-traces',
        results: traces.map((name, index) => ({ name, observed: index + 1, completed: index + 1, in_progress: 0, errors: 0, warnings: 0, latency_samples: index + 1, missing_latency: 0, p50_seconds: 1, p95_seconds: 2 })),
      }))
      if (url.pathname.endsWith('/ai-request-metrics')) return new Response(JSON.stringify({
        from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: 'core-http-requests',
        features: requests.map((feature, index) => ({ feature, total: 10 + index, success: 10 + index - (index === 0 ? 1 : 0), accepted: 0, clientErrors: 0, serverErrors: 0, other: index === 0 ? 1 : 0, latencySamples: 10 + index, p50UpperMs: 1000, p95UpperMs: 2000 })),
      }))
      return new Response('{}', { status: 503 })
    })
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MemoryRouter>)
    const features = screen.getByText('기능별 요청과 실행 살펴보기').closest('details')!
    const mappings = [['공고 검색', 10, 1], ['공고 근거 답변', 11, 2], ['AI 도우미', 12, 3], ['중복 지원 검토', 13, 4]] as const
    for (const [name, requestCount, traceCount] of mappings) {
      const heading = await within(features).findByRole('heading', { name })
      expect(within(features).getAllByRole('heading', { name })).toHaveLength(1)
      const item = heading.closest('article')!
      expect(item.textContent).toMatch(new RegExp(`기록된 요청\\s*${requestCount}건`))
      await waitFor(() => expect(item.textContent).toMatch(new RegExp(`기록된 실행\\s*${traceCount}건`)))
    }
    for (const name of ['관리자 에이전트', 'UNKNOWN_FEATURE']) {
      expect(await within(features).findByRole('heading', { name })).toBeTruthy()
    }
    const search = within(features).getByRole('heading', { name: '공고 검색' }).closest('article')!
    expect(within(search).queryByText('서버 오류 비율')).toBeNull()
    expect(within(search).queryByText('절반의 요청')).toBeNull()
    expect(within(search).queryByText('대부분의 요청')).toBeNull()
    expect(within(search).queryByText(/50%, 95% 구간 상한 근삿값/)).toBeNull()
    expect(within(search).getByText('서버 오류 (5xx)')).toBeTruthy()
    expect(within(search).getByText('실행 절반이 끝난 시간 (p50)')).toBeTruthy()
    const metricLabels = ['정상 응답', '서버 오류 (5xx)', '종료 / 진행 중', '실행 중 발생한 오류', '실행 절반이 끝난 시간 (p50)', '실행 95%가 끝난 시간 (p95)']
    const metricGrid = within(search).getByText(metricLabels[0]).closest('.grid')!
    expect(metricGrid.className).toMatch(/(?:lg|xl):grid-cols-6/)
    for (const label of metricLabels) expect(within(search).getByText(label).closest('.grid')).toBe(metricGrid)
    expect(within(search).queryByText('종료 중 오류')).toBeNull()
    expect(within(search).queryByText('접수')).toBeNull()
    expect(within(search).queryByText('요청 오류 (4xx)')).toBeNull()
    expect(within(search).getByText('그 밖의 응답 1건')).toBeTruthy()
    for (const name of ['AI 도우미', '중복 지원 검토']) {
      const feature = within(features).getByRole('heading', { name }).closest('article')!
      const grid = within(feature).getByText('정상 응답').closest('.grid')!
      expect(within(feature).getByText('요청 오류 (4xx)').closest('.grid')).toBe(grid)
      expect(within(feature).getByText('실행 중 발생한 오류').closest('.grid')).toBe(grid)
      expect(grid.children).toHaveLength(7)
      expect(within(feature).queryByText('접수')).toBeNull()
    }
    const today = new Date().toISOString().slice(0, 10)
    fireEvent.change(screen.getByLabelText('시작일 (UTC)'), { target: { value: today } })
    fireEvent.change(screen.getByLabelText('종료일 (UTC)'), { target: { value: today } })
    fireEvent.change(screen.getByLabelText('실행 환경'), { target: { value: 'unknown' } })
    fireEvent.click(screen.getByRole('button', { name: '집계 조회' }))
    await waitFor(() => {
      const urls = fetch.mock.calls.map(([input]) => new URL(input, 'http://localhost'))
      const request = urls.findLast((url) => url.pathname.endsWith('/trace-metrics'))!
      expect(request.searchParams.get('environment')).toBe('unknown')
      expect(Date.parse(request.searchParams.get('to_time')!) - Date.parse(request.searchParams.get('from_time')!)).toBe(86_400_000)
      expect(request.searchParams.get('from_time')).toBe(`${today}T00:00:00.000Z`)
    })
  })

  it('기능별 현황의 날짜는 UTC 종료일을 포함하고 잘못된 기간은 조회하지 않는다', async () => {
    const fetch = vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      if (url.pathname.endsWith('/trace-metrics')) return new Response(JSON.stringify({
        from_time: url.searchParams.get('from_time'), to_time: url.searchParams.get('to_time'),
        environment: url.searchParams.get('environment'), scope: 'observed-root-traces', results: [],
      }))
      return new Response('{}', { status: 503 })
    })
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MemoryRouter>)
    const features = within(screen.getByRole('region', { name: '기능별 요청과 실행 집계' }))
    const filters = within(screen.getByRole('region', { name: 'AI 기능 HTTP 요청 집계' }))
    await features.findByText('선택한 기간과 환경에 기록된 실행이 없습니다.')
    expect(features.queryByText(/조회 환경:/)).toBeNull()
    const today = new Date().toISOString().slice(0, 10)
    const todayMs = Date.parse(`${today}T00:00:00Z`)
    const earlier = (days: number) => new Date(todayMs - days * 86_400_000).toISOString().slice(0, 10)
    const traceCalls = () => fetch.mock.calls.filter(([input]) => new URL(input, 'http://localhost').pathname.endsWith('/trace-metrics'))
    const before = traceCalls().length
    fireEvent.change(filters.getByLabelText('시작일 (UTC)'), { target: { value: earlier(30) } })
    fireEvent.change(filters.getByLabelText('종료일 (UTC)'), { target: { value: today } })
    fireEvent.click(filters.getByRole('button', { name: '집계 조회' }))
    expect(filters.getByText(/최대 30일/)).toBeTruthy()
    expect(traceCalls()).toHaveLength(before)
    fireEvent.change(filters.getByLabelText('시작일 (UTC)'), { target: { value: today } })
    fireEvent.change(filters.getByLabelText('종료일 (UTC)'), { target: { value: earlier(1) } })
    fireEvent.click(filters.getByRole('button', { name: '집계 조회' }))
    expect(filters.getByText(/시작일과 종료일을 확인/)).toBeTruthy()
    expect(traceCalls()).toHaveLength(before)
    fireEvent.change(filters.getByLabelText('종료일 (UTC)'), { target: { value: new Date(todayMs + 86_400_000).toISOString().slice(0, 10) } })
    fireEvent.submit(filters.getByRole('button', { name: '집계 조회' }).closest('form')!)
    expect(filters.getByText(/오늘까지/)).toBeTruthy()
    expect(traceCalls()).toHaveLength(before)
    fireEvent.change(filters.getByLabelText('시작일 (UTC)'), { target: { value: earlier(29) } })
    fireEvent.change(filters.getByLabelText('종료일 (UTC)'), { target: { value: today } })
    fireEvent.click(filters.getByRole('button', { name: '집계 조회' }))
    await waitFor(() => expect(traceCalls()).toHaveLength(before + 1))
    const query = new URL(traceCalls().at(-1)![0], 'http://localhost').searchParams
    expect(query.get('from_time')).toBe(`${earlier(29)}T00:00:00.000Z`)
    expect(query.get('to_time')).toBe(new Date(todayMs + 86_400_000).toISOString())
    expect(filters.queryByText(/최대 30일/)).toBeNull()
  })

  it('날짜 입력을 적용한 후 요청 요약·일별 추세·실행 집계를 같은 UTC 날짜로 조회한다', async () => {
    const fetch = vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      const from = url.searchParams.get('from'); const to = url.searchParams.get('to')
      if (url.pathname.endsWith('/trace-metrics')) return new Response(JSON.stringify({
        from_time: url.searchParams.get('from_time'), to_time: url.searchParams.get('to_time'),
        environment: url.searchParams.get('environment'), scope: 'observed-root-traces', results: [],
      }))
      if (url.pathname.endsWith('/ai-request-metrics/daily')) return new Response(JSON.stringify({ from, to, scope: 'core-http-requests', days: [] }))
      if (url.pathname.endsWith('/ai-request-metrics')) return new Response(JSON.stringify({ from, to, scope: 'core-http-requests', features: [] }))
      return new Response('{}', { status: 503 })
    })
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MemoryRouter>)
    await screen.findByText('선택한 기간과 환경에 기록된 실행이 없습니다.')
    await screen.findByRole('region', { name: '날짜별 요청 추세' })
    const queryUrls = () => fetch.mock.calls.map(([input]) => new URL(input, 'http://localhost'))
      .filter((url) => ['/trace-metrics', '/ai-request-metrics', '/ai-request-metrics/daily'].some((path) => url.pathname.endsWith(path)))
    await waitFor(() => {
      const urls = queryUrls()
      for (const path of ['/trace-metrics', '/ai-request-metrics', '/ai-request-metrics/daily']) {
        expect(urls.some((url) => url.pathname.endsWith(path))).toBe(true)
      }
    })
    const beforeEdit = queryUrls().length
    const todayMs = Date.parse(`${new Date().toISOString().slice(0, 10)}T00:00:00Z`)
    const from = new Date(todayMs - 5 * 86_400_000).toISOString().slice(0, 10)
    const to = new Date(todayMs - 2 * 86_400_000).toISOString().slice(0, 10)
    fireEvent.change(screen.getByLabelText('시작일 (UTC)'), { target: { value: from } })
    fireEvent.change(screen.getByLabelText('종료일 (UTC)'), { target: { value: to } })
    expect(queryUrls()).toHaveLength(beforeEdit)
    fireEvent.click(screen.getByRole('button', { name: '집계 조회' }))
    await waitFor(() => {
      const urls = queryUrls()
      for (const path of ['/ai-request-metrics', '/ai-request-metrics/daily']) {
        const request = urls.findLast((url) => url.pathname.endsWith(path))!
        expect(request.searchParams.get('from')).toBe(from)
        expect(request.searchParams.get('to')).toBe(to)
      }
      const trace = urls.findLast((url) => url.pathname.endsWith('/trace-metrics'))!
      expect(trace.searchParams.get('from_time')).toBe(`${from}T00:00:00.000Z`)
      expect(trace.searchParams.get('to_time')).toBe(new Date(Date.parse(`${to}T00:00:00Z`) + 86_400_000).toISOString())
    })
    const beforeRefresh = queryUrls().length
    const featureDetails = screen.getByText('기능별 요청과 실행 살펴보기').closest('details')!
    fireEvent.click(within(featureDetails).getByText('기능별 요청과 실행 살펴보기'))
    expect(featureDetails.open).toBe(false)
    expect(screen.getByLabelText('시작일 (UTC)')).toHaveProperty('value', from)
    fireEvent.click(screen.getByRole('button', { name: '집계 조회' }))
    await waitFor(() => expect(queryUrls().length).toBeGreaterThanOrEqual(beforeRefresh + 3))
    const refreshed = queryUrls().slice(beforeRefresh)
    for (const path of ['/ai-request-metrics', '/ai-request-metrics/daily']) {
      const latest = refreshed.find((url) => url.pathname.endsWith(path))!
      expect(latest.searchParams.get('from')).toBe(from)
      expect(latest.searchParams.get('to')).toBe(to)
    }
    const trace = refreshed.find((url) => url.pathname.endsWith('/trace-metrics'))!
    expect(trace.searchParams.get('from_time')).toBe(`${from}T00:00:00.000Z`)
    expect(trace.searchParams.get('to_time')).toBe(new Date(Date.parse(`${to}T00:00:00Z`) + 86_400_000).toISOString())
  })

  it('추적 실행 조회가 실패해도 요청 기능과 응답 시간을 확인한다', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      if (url.pathname.endsWith('/ai-request-metrics')) return new Response(JSON.stringify({
        from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: 'core-http-requests',
        features: [{ feature: 'AI_SEARCH', total: 5, success: 5, accepted: 0, clientErrors: 0, serverErrors: 0, other: 0, latencySamples: 5, p50UpperMs: 100, p95UpperMs: 200 }],
      }))
      return new Response('{}', { status: 503 })
    }))
    render(<MemoryRouter><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MemoryRouter>)
    const features = screen.getByText('기능별 요청과 실행 살펴보기').closest('details')!
    const feature = (await within(features).findByRole('heading', { name: '공고 검색' })).closest('article')!
    expect(feature.textContent).toMatch(/기록된 요청\s*5건/)
    expect(await within(features).findByText(/실행 기록을/)).toBeTruthy()
    expect(within(feature).getByText('정상 응답')).toBeTruthy()
    expect(within(feature).getByText('서버 오류 (5xx)')).toBeTruthy()
    expect(within(feature).queryByText('실행 중 발생한 오류')).toBeNull()
  })

  it('작업 상세의 날짜 범위를 양쪽 집계에 적용하고 같은 기간도 다시 조회한다', async () => {
    const fetch = vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      const from = url.searchParams.get('from'); const to = url.searchParams.get('to')
      const body = url.pathname.endsWith('/jobs')
        ? { from, to, scope: 'stored-ai-jobs', features: [] }
        : url.pathname.endsWith('/daily')
          ? { from, to, scope: 'core-http-requests', days: [] }
          : { from, to, scope: 'core-http-requests', features: [{ feature: 'AI_SEARCH', total: 5, success: 3, accepted: 2, clientErrors: 0, serverErrors: 0, other: 0, latencySamples: 5, p50UpperMs: 100, p95UpperMs: 200 }] }
      return new Response(JSON.stringify(body), { status: 200 })
    })
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDetailPage section="jobs" onExpired={vi.fn()} /></MemoryRouter>)
    expect(screen.getByRole('heading', { level: 1, name: '완료된 작업과 정상 응답' })).toBeTruthy()
    await waitFor(() => expect(screen.getByRole('group', { name: '작업 종류별 결과' }).textContent).toContain('3건 정상 응답'))
    expect(screen.getByRole('group', { name: '작업 종류별 결과' }).textContent).toContain('접수 2건')
    expect(screen.queryByRole('region', { name: 'AI 기능 HTTP 요청 집계' })).toBeNull()
    expect(fetch.mock.calls.every(([input]) => !new URL(input, 'http://localhost').pathname.endsWith('/daily'))).toBe(true)
    const beforeDraft = fetch.mock.calls.length
    fireEvent.change(screen.getByLabelText('시작일 (UTC)'), { target: { value: '2026-11-09' } })
    fireEvent.change(screen.getByLabelText('종료일 (UTC)'), { target: { value: '2026-12-09' } })
    expect(fetch.mock.calls.length).toBe(beforeDraft)
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    await waitFor(() => {
      const urls = fetch.mock.calls.map(([input]) => new URL(input, 'http://localhost'))
      expect(urls.some((url) => url.pathname.endsWith('/jobs') && url.searchParams.get('from') === '2026-11-09' && url.searchParams.get('to') === '2026-12-09')).toBe(true)
      expect(urls.some((url) => url.pathname.endsWith('/ai-request-metrics') && url.searchParams.get('from') === '2026-11-09' && url.searchParams.get('to') === '2026-12-09')).toBe(true)
    })
    await screen.findByText(/조회 완료.*한국 시간/)
    const before = fetch.mock.calls.length
    const jobsDetail = screen.getByText('기능별 완료와 정상 응답 보기').closest('details')!
    fireEvent.click(screen.getByText('기능별 완료와 정상 응답 보기'))
    expect(jobsDetail.open).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    await waitFor(() => expect(fetch.mock.calls.length).toBeGreaterThanOrEqual(before + 2))
    expect(jobsDetail.open).toBe(false)
  })

  it('작업 날짜가 비었거나 역전되거나 31일을 넘으면 조회하지 않는다', async () => {
    const fetch = vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      return new Response(JSON.stringify({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: url.pathname.endsWith('/jobs') ? 'stored-ai-jobs' : 'core-http-requests', features: [] }))
    })
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDetailPage section="jobs" onExpired={vi.fn()} /></MemoryRouter>)
    await screen.findByText(/조회 완료.*한국 시간/)
    const count = fetch.mock.calls.length
    const from = screen.getByLabelText('시작일 (UTC)')
    const to = screen.getByLabelText('종료일 (UTC)')
    for (const [start, end] of [['', '2026-12-09'], ['2026-12-10', '2026-12-09'], ['2026-11-08', '2026-12-09']]) {
      fireEvent.change(from, { target: { value: start } }); fireEvent.change(to, { target: { value: end } })
      fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
      expect(screen.getByRole('alert').textContent).toContain('최대 31일')
      expect(fetch.mock.calls.length).toBe(count)
    }
  })

  it('두 작업 집계가 모두 성공할 때만 조회 완료를 표시하고 실패 후 재시도하면 복구한다', async () => {
    let requestsFail = true
    const fetch = vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      if (!url.pathname.endsWith('/jobs') && requestsFail) return new Response('{}', { status: 503 })
      return new Response(JSON.stringify({ from: url.searchParams.get('from'), to: url.searchParams.get('to'), scope: url.pathname.endsWith('/jobs') ? 'stored-ai-jobs' : 'core-http-requests', features: [] }))
    })
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDetailPage section="jobs" onExpired={vi.fn()} /></MemoryRouter>)
    await screen.findByText(/HTTP 요청:/)
    expect(screen.queryByText(/조회 완료.*한국 시간/)).toBeNull()
    requestsFail = false
    fireEvent.click(screen.getByRole('button', { name: '요청 결과 다시 조회' }))
    expect(await screen.findByText(/조회 완료.*한국 시간/)).toBeTruthy()
    requestsFail = true
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    expect(screen.queryByText(/조회 완료.*한국 시간/)).toBeNull()
    await screen.findByText(/HTTP 요청:/)
    expect(screen.queryByText(/조회 완료.*한국 시간/)).toBeNull()
  })

  it('이전 기간의 늦은 응답은 새 기간의 결과와 조회 완료를 덮어쓰지 않는다', async () => {
    const pending: Array<() => void> = []
    const fetch = vi.fn((input: string) => {
      const url = new URL(input, 'http://localhost')
      const isNew = url.searchParams.get('from') === '2026-11-01'
      const response = () => new Response(JSON.stringify({
        from: url.searchParams.get('from'), to: url.searchParams.get('to'),
        scope: url.pathname.endsWith('/jobs') ? 'stored-ai-jobs' : 'core-http-requests', features: [],
      }))
      return isNew ? Promise.resolve(response()) : new Promise<Response>((resolve) => { pending.push(() => resolve(response())) })
    })
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDetailPage section="jobs" onExpired={vi.fn()} /></MemoryRouter>)
    await waitFor(() => expect(pending).toHaveLength(2))
    expect(screen.queryByText(/조회 완료.*한국 시간/)).toBeNull()
    fireEvent.change(screen.getByLabelText('시작일 (UTC)'), { target: { value: '2026-11-01' } })
    fireEvent.change(screen.getByLabelText('종료일 (UTC)'), { target: { value: '2026-11-14' } })
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    expect(await screen.findByText(/조회 완료.*한국 시간/)).toBeTruthy()
    pending.forEach((resolve) => resolve())
    await waitFor(() => expect(screen.getByLabelText('시작일 (UTC)')).toHaveProperty('value', '2026-11-01'))
    expect(screen.getByText(/조회 완료.*한국 시간/)).toBeTruthy()
  })

  it('실제 추적 상세는 실제 목록과 현황으로만 이동한다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 503 })))
    render(<MemoryRouter><MonitoringDetailPage section="traces" onExpired={vi.fn()} /></MemoryRouter>)
    expect(screen.getByRole('link', { name: '전체 현황으로 돌아가기' }).getAttribute('href')).toBe('/ops/usage')
    expect(screen.getByRole('link', { name: 'AI 실행 추적' }).getAttribute('href')).toBe('/ops/traces')
    expect(await screen.findAllByRole('alert')).toHaveLength(2)
  })

  it('서버 오류 전용 화면에는 추적 집계를 표시하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn())
    render(<MemoryRouter initialEntries={['/ops/usage/requests?view=server-errors']}><MonitoringDemoProvider enabled><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MonitoringDemoProvider></MemoryRouter>)
    const panel = within(await screen.findByRole('region', { name: '서버 오류 응답' }))
    const today = new Date().toISOString().slice(0, 10)
    const start = panel.getByLabelText('시작일 (UTC)')
    const end = panel.getByLabelText('종료일 (UTC)')
    expect(start).toHaveProperty('value', new Date(Date.parse(`${today}T00:00:00Z`) - 13 * 86_400_000).toISOString().slice(0, 10))
    expect(end).toHaveProperty('value', today)
    expect(panel.queryByLabelText('조회 기간 (UTC)')).toBeNull()
    fireEvent.change(start, { target: { value: today } })
    fireEvent.click(panel.getByRole('button', { name: '기간 적용' }))
    await panel.findByText(new RegExp(`${today} ~ ${today} UTC`))
    expect(await panel.findByText(/조회 완료 .*\(한국 시간\)/)).toBeTruthy()
    expect(screen.queryByRole('region', { name: '추적된 실행 집계' })).toBeNull()
    expect(screen.queryByRole('region', { name: '추적 연결 현황' })).toBeNull()
  })

  it('상세 조회의 세션 만료를 상위로 전달한다', async () => {
    const onExpired = vi.fn()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 401 })))
    render(<MemoryRouter><MonitoringDetailPage section="models" onExpired={onExpired} /></MemoryRouter>)
    await waitFor(() => expect(onExpired).toHaveBeenCalledTimes(1))
  })
})
