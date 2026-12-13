// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { TraceDetailPage, TraceListPage } from './TracePages'

const from = '2026-10-07T00:00:00Z'
const to = '2026-10-14T00:00:00Z'
const traceId = 'abcdef1234567890abcdef1234567890'
const root = {
  id: 'root-001', trace_id: traceId, name: 'search.total', type: 'SPAN',
  started_at: '2026-10-13T09:00:00Z', ended_at: null, level: 'DEFAULT', status_message: null, model: null,
  latency_seconds: null, total_cost: null, environment: 'production',
}
const child = {
  ...root, id: 'child-02', name: 'search.ranking.model', type: 'GENERATION', parent_observation_id: root.id,
  input: '<img src=x onerror=alert(1)>', output: '<script>alert(2)</script>',
  metadata: { source: '정부지원사업' }, usage_details: { input: 123, output: 42 }, model: 'gpt-6-luna',
}
const callSummary = { models: ['gpt-6-luna'], call_count: 1, missing_model_count: 0, recorded_cost: 0.0001952, missing_cost_count: 0, status: 'complete' }
const listRoot = { ...root, call_summary: callSummary }
const page = { results: [listRoot], from_time: from, to_time: to, next_cursor: 'page-2' }
const detail = {
  trace_id: traceId, next_cursor: null,
  observations: [{ ...root, parent_observation_id: null, input: null, output: null, metadata: null, usage_details: null }, child],
}
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
function mount(url = '/ops/traces', onExpired = vi.fn()) {
  return render(<MemoryRouter initialEntries={[url]}><Routes>
    <Route path="/ops/traces" element={<TraceListPage onExpired={onExpired} />} />
    <Route path="/ops/traces/:traceId" element={<TraceDetailPage onExpired={onExpired} />} />
  </Routes></MemoryRouter>)
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('관리자 AI 실행 추적', () => {
  it('실행 목록에서 기본 상태 배지는 숨기고 오류와 주의는 표시한다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...page, results: [
      listRoot,
      { ...listRoot, id: 'root-002', level: 'default' },
      { ...listRoot, id: 'root-003', level: 'ERROR' },
      { ...listRoot, id: 'root-004', level: 'WARNING' },
    ] })))
    mount()
    await screen.findByRole('link', { name: '공고 검색 · root-001' })
    const list = screen.getByRole('region', { name: 'AI 실행 목록' })
    expect(within(list).queryByText(/default/i)).toBeNull()
    expect(within(list).getByText('오류')).toBeTruthy()
    expect(within(list).getByText('주의')).toBeTruthy()
  })

  it('동일 trace의 루트 단계를 각각 표시하고 다음 페이지에 고정 기간과 필터를 유지한다', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(json({ ...page, results: [listRoot, { ...listRoot, id: 'root-002' }] })).mockResolvedValue(json({ ...page, results: [], next_cursor: null }))
    vi.stubGlobal('fetch', fetch)
    mount('/ops/traces?name=support-program-search')
    expect(await screen.findByRole('link', { name: '공고 검색 · root-001' })).toBeTruthy()
    const form = screen.getByRole('form', { name: '실행 추적 필터' })
    expect(Array.from(form.querySelectorAll('label'), (label) => label.textContent?.split('전체 실행')[0])).toEqual(['시작일 (UTC)', '종료일 (UTC)', '실행 이름'])
    expect(screen.queryByRole('region', { name: '적용된 조회 기간' })).toBeNull()
    expect(form.parentElement?.querySelector('.border-t')).toBeNull()
    expect(within(form.parentElement!).getByText(/^조회 완료 .+ \(한국 시간\)$/)).toBeTruthy()
    const list = screen.getByRole('region', { name: 'AI 실행 목록' })
    expect(within(list).getByText('2건')).toBeTruthy()
    const rows = within(list).getAllByRole('article')
    expect(rows).toHaveLength(2)
    expect(rows[0].closest('ul')).toBe(rows[1].closest('ul'))
    expect(within(rows[0]).getByRole('link', { name: '호출 상세 보기 →' }).getAttribute('href')).toContain(traceId)
    expect(within(list).getByRole('navigation', { name: '실행 추적 페이지' })).toBeTruthy()
    expect(screen.getByRole('link', { name: '공고 검색 · root-002' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '다음 페이지' }))
    await screen.findByRole('heading', { name: '이 기간에 기록된 실행이 없습니다.' })
    expect(within(screen.getByRole('region', { name: 'AI 실행 목록' })).getByText('0건')).toBeTruthy()
    const query = new URL(fetch.mock.calls[1][0], 'https://govbiz.test').searchParams
    expect(Object.fromEntries(query)).toEqual({ name: 'support-program-search', from_time: from, to_time: to, cursor: 'page-2' })
    expect(fetch.mock.calls[0][1]).toMatchObject({ credentials: 'same-origin', cache: 'no-store' })
    expect(screen.getByRole('button', { name: '다음 페이지' })).toHaveProperty('disabled', true)
  })

  it('실제 조회 완료 시각을 서울 시간으로 표시하고 재조회 중에는 이전 시각을 숨긴다', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-12-10T07:52:20Z'))
    let finish: (response: Response) => void = () => { throw new Error('요청이 시작되지 않았습니다.') }
    const fetch = vi.fn().mockResolvedValueOnce(json(page)).mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve }))
    vi.stubGlobal('fetch', fetch)
    mount()
    expect(await screen.findByText('조회 완료 2026. 12. 10. 16:52:20 (한국 시간)')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '다음 페이지' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    expect(screen.queryByText(/^조회 완료/)).toBeNull()
    now.mockReturnValue(Date.parse('2026-12-10T07:53:01Z'))
    finish(json({ ...page, results: [], next_cursor: null }))
    expect(await screen.findByText('조회 완료 2026. 12. 10. 16:53:01 (한국 시간)')).toBeTruthy()
  })

  it('조회가 실패하면 이전 완료 시각을 표시하지 않는다', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(json(page)).mockResolvedValueOnce(json({}, 500))
    vi.stubGlobal('fetch', fetch)
    mount()
    await screen.findByText(/^조회 완료/)
    fireEvent.click(screen.getByRole('button', { name: '다음 페이지' }))
    await screen.findByRole('alert')
    expect(screen.queryByText(/^조회 완료/)).toBeNull()
  })

  it.each([
    ['support-program-search', '공고 검색', 'search.total'],
    ['assistant-agent', 'AI 도우미 에이전트', 'assistant.agent'],
    ['combination-review', '중복 지원 검토', 'combination.review'],
    ['support-program-evidence', '공고 근거 답변', 'evidence.answer'],
  ])('%s 업무·기간을 조회하면 페이지를 초기화하고 해당 업무 결과를 표시한다', async (name, label, observationName) => {
    const results = [
      listRoot,
      { ...listRoot, id: 'agent-01', name: 'assistant.agent' },
      { ...listRoot, id: 'answer-1', name: 'evidence.answer' },
      { ...listRoot, id: 'review-1', name: 'combination.review' },
    ]
    const filterNames: Record<string, string> = {
      'support-program-search': 'search.total', 'assistant-agent': 'assistant.agent', 'support-program-evidence': 'evidence.answer',
      'combination-review': 'combination.review',
    }
    const fetch = vi.fn(async (url: string) => {
      const selected = new URL(url, 'https://govbiz.test').searchParams.get('name')
      return json({ ...page, results: selected ? results.filter((item) => item.name === filterNames[selected]) : results })
    })
    vi.stubGlobal('fetch', fetch)
    mount(`/ops/traces?${new URLSearchParams({ from_time: from, to_time: to, cursor: 'old-cursor' })}`)
    await screen.findByRole('link', { name: '공고 검색 · root-001' })
    expect(screen.getAllByRole('article')).toHaveLength(4)
    fireEvent.change(screen.getByLabelText('실행 이름'), { target: { value: name } })
    fireEvent.change(screen.getByLabelText('시작일 (UTC)'), { target: { value: '2026-10-07' } })
    fireEvent.change(screen.getByLabelText('종료일 (UTC)'), { target: { value: '2026-11-05' } })
    expect(screen.queryByText(/조건이 변경되었습니다/)).toBeNull()
    expect(within(screen.getByRole('region', { name: 'AI 실행 목록' })).getByText('4건')).toBeTruthy()
    expect(screen.getByText(/^조회 완료 .+ \(한국 시간\)$/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    const query = new URL(fetch.mock.calls[1][0], 'https://govbiz.test').searchParams
    expect(query.get('name')).toBe(name)
    expect(query.has('cursor')).toBe(false)
    expect(query.get('from_time')).toBe('2026-10-07T00:00:00.000Z')
    expect(query.get('to_time')).toBe('2026-11-06T00:00:00.000Z')
    expect(Date.parse(query.get('to_time')!) - Date.parse(query.get('from_time')!)).toBe(30 * 86_400_000)
    const selected = results.find((item) => item.name === observationName)!
    await screen.findByRole('link', { name: `${label} · ${selected.id}` })
    expect(screen.getAllByRole('article')).toHaveLength(1)
    expect(screen.getByRole('article').textContent).toContain(observationName)
    expect(within(screen.getByRole('region', { name: 'AI 실행 목록' })).getByText('1건')).toBeTruthy()
  })

  it('유효한 날짜를 포함하여 UTC 하루로 조회하고 잘못된 기간은 전송하지 않는다', async () => {
    const fetch = vi.fn().mockResolvedValue(json(page))
    vi.stubGlobal('fetch', fetch)
    mount()
    await screen.findByRole('link', { name: '공고 검색 · root-001' })
    const start = screen.getByLabelText('시작일 (UTC)')
    const end = screen.getByLabelText('종료일 (UTC)')
    expect(start).toHaveProperty('value', '2026-10-07')
    expect(end).toHaveProperty('value', '2026-10-13')
    fireEvent.change(start, { target: { value: '2026-10-31' } })
    fireEvent.change(end, { target: { value: '2026-10-01' } })
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    expect(screen.getByRole('alert').textContent).toContain('최대 30일')
    expect(fetch).toHaveBeenCalledTimes(1)
    fireEvent.change(start, { target: { value: '2026-10-01' } })
    fireEvent.change(end, { target: { value: '2026-10-31' } })
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    expect(fetch).toHaveBeenCalledTimes(1)
    fireEvent.change(end, { target: { value: '2026-10-01' } })
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    const query = new URL(fetch.mock.calls[1][0], 'https://govbiz.test').searchParams
    expect(query.get('from_time')).toBe('2026-10-01T00:00:00.000Z')
    expect(query.get('to_time')).toBe('2026-10-02T00:00:00.000Z')
  })

  it('기존 시각 URL을 유지하고 날짜 범위를 다시 적용하면 같은 조건도 재조회한다', async () => {
    const initial = { name: 'support-program-search', from_time: '2026-10-07T04:30:00.000Z', to_time: '2026-10-14T04:30:00.000Z' }
    const fetch = vi.fn(async (_url: string) => json({ ...page, from_time: initial.from_time, to_time: initial.to_time }))
    vi.stubGlobal('fetch', fetch)
    mount(`/ops/traces?${new URLSearchParams(initial)}`)
    const link = await screen.findByRole('link', { name: '공고 검색 · root-001' })
    expect(screen.getByLabelText('시작일 (UTC)')).toHaveProperty('value', '2026-10-07')
    expect(screen.getByLabelText('종료일 (UTC)')).toHaveProperty('value', '2026-10-14')
    // 상세 화면 복귀는 기존 시각을 보존하며 날짜 입력만으로 조회를 바꾸지 않는다.
    expect(new URL(link.getAttribute('href')!, 'https://govbiz.test').searchParams.get('to_time')).toBe(initial.to_time)
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    const applied = new URL(fetch.mock.calls[1][0], 'https://govbiz.test').searchParams
    expect(applied.get('from_time')).toBe('2026-10-07T00:00:00.000Z')
    expect(applied.get('to_time')).toBe('2026-10-15T00:00:00.000Z')
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
  })

  it('제목 옆 도움말에서 실행 추적 안내를 확인하고 전체 현황으로 이동한다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json(page)))
    mount()
    await screen.findByRole('link', { name: '공고 검색 · root-001' })
    const heading = screen.getByRole('heading', { level: 1, name: 'AI 실행 추적' })
    const help = screen.getByRole('button', { name: 'AI 실행 추적 도움말' })
    expect(heading.parentElement?.contains(help)).toBe(true)
    expect(help.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText(/선택 업무의 서비스별 시작 단계를 최신순으로 조회/)).toBeNull()
    expect(screen.getByRole('link', { name: '전체 현황 보기' }).getAttribute('href')).toBe('/ops/usage')
    fireEvent.click(help)
    expect(help.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText(/선택 업무의 서비스별 시작 단계를 최신순으로 조회/)).toBeTruthy()
    expect(screen.getByText(/페이지를 이동해도 조회 기간은 유지됩니다/)).toBeTruthy()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(help.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText(/선택 업무의 서비스별 시작 단계를 최신순으로 조회/)).toBeNull()
    expect(document.activeElement).toBe(help)
  })

  it('상세에서 부모 단계와 입력·출력을 안전한 텍스트로 읽고 같은 목록으로 복귀한다', async () => {
    const fetch = vi.fn(async (url: string) => json(url.startsWith(`/api/v1/ops/traces/${traceId}`) ? detail : page))
    vi.stubGlobal('fetch', fetch)
    mount(`/ops/traces?${new URLSearchParams({ name: 'support-program-search', from_time: from, to_time: to, cursor: 'list-2' })}`)
    fireEvent.click(await screen.findByRole('link', { name: '공고 검색 · root-001' }))
    const stages = await screen.findByRole('region', { name: '실행 단계' })
    expect(within(stages).getByText(/상위 단계: 공고 검색 \(root-001\)/)).toBeTruthy()
    expect(within(stages).getByText(child.input)).toBeTruthy()
    expect(within(stages).getByText(child.output)).toBeTruthy()
    expect(stages.querySelectorAll('img,script,iframe').length).toBe(0)
    const back = screen.getByRole('link', { name: '← 조회하던 실행 목록으로' })
    expect(new URL(back.getAttribute('href')!, 'https://govbiz.test').searchParams.get('from_time')).toBe(from)
    fireEvent.click(back)
    await screen.findByRole('link', { name: '공고 검색 · root-001' })
    const query = new URL(fetch.mock.calls.at(-1)![0], 'https://govbiz.test').searchParams
    expect(Object.fromEntries(query)).toEqual({ name: 'support-program-search', from_time: from, to_time: to, cursor: 'list-2' })
  })

  it('상세 페이지 이동은 별도 커서를 사용하고 목록의 커서를 보존한다', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(json({ ...detail, next_cursor: 'stage-2' })).mockResolvedValue(json({ ...detail, observations: [child] }))
    vi.stubGlobal('fetch', fetch)
    mount(`/ops/traces/${traceId}?${new URLSearchParams({ name: 'support-program-search', from_time: from, to_time: to, cursor: 'list-2' })}`)
    await screen.findByRole('region', { name: '실행 단계' })
    fireEvent.click(screen.getByRole('button', { name: '다음 단계' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    expect(fetch.mock.calls[1][0]).toBe(`/api/v1/ops/traces/${traceId}?cursor=stage-2`)
    const back = new URL(screen.getByRole('link', { name: '← 조회하던 실행 목록으로' }).getAttribute('href')!, 'https://govbiz.test')
    expect(Object.fromEntries(back.searchParams)).toEqual({ name: 'support-program-search', from_time: from, to_time: to, cursor: 'list-2' })
    expect(back.searchParams.has('detail_cursor')).toBe(false)
  })

  it('표본에서 이동한 추적은 원래 표본과 조건으로 돌아가는 링크를 제공한다', async () => {
    const sample = '10000000-0000-4000-8000-000000000001'
    const fetch = vi.fn().mockResolvedValueOnce(json({ ...detail, next_cursor: 'stage-2' })).mockResolvedValue(json({ ...detail, observations: [child] }))
    vi.stubGlobal('fetch', fetch)
    mount(`/ops/traces/${traceId}?${new URLSearchParams({ sample, page: '2', scope: 'support-program-evidence-answer', from: '2026-11-27', to: '2026-12-10' })}`)
    await screen.findByRole('region', { name: '실행 단계' })
    fireEvent.click(screen.getByRole('button', { name: '다음 단계' }))
    await waitFor(() => expect(fetch.mock.calls.some(([url]) => String(url).includes('cursor=stage-2'))).toBe(true))
    expect(screen.getByText('작성 중인 검토 내용은 원래 탭에 유지됩니다. 이 링크는 표본을 다시 불러옵니다.')).toBeTruthy()
    const back = new URL(screen.getByRole('link', { name: '← 운영 표본 다시 열기' }).getAttribute('href')!, 'https://govbiz.test')
    expect(back.pathname).toBe('/ops/production-quality')
    expect(Object.fromEntries(back.searchParams)).toEqual({ sample, page: '2', scope: 'support-program-evidence-answer', from: '2026-11-27', to: '2026-12-10' })
  })

  it('잘못된 표본 복귀 경로는 실행 목록으로 돌아간다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json(detail)))
    mount(`/ops/traces/${traceId}?${new URLSearchParams({ sample: 'https://evil.example', page: '2' })}`)
    await screen.findByRole('region', { name: '실행 단계' })
    expect(screen.getByRole('link', { name: '← 조회하던 실행 목록으로' }).getAttribute('href')).toBe('/ops/traces')
  })

  it.each([null, '', '   ', '상위 단계 모델'])('SPAN의 모델(%s) 대신 하위 모델과 실행별 Langfuse 비용을 구분한다', async (model) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...page, results: [{ ...listRoot, model, total_cost: 99 }] })))
    mount(`/ops/traces?${new URLSearchParams({ name: 'support-program-search', from_time: from, to_time: to, cursor: 'list-2' })}`)
    const article = await screen.findByRole('article')
    expect(within(article).getByText('모델').nextElementSibling?.textContent).toBe('gpt-6-luna')
    expect(within(article).getByText('이 실행의 Langfuse 비용 (USD)').nextElementSibling?.textContent).toBe('$0.0001952')
    expect(within(article).getByText('모델 호출 1건')).toBeTruthy()
    expect(within(article).queryByText('모델 호출 단계에서 확인')).toBeNull()
    expect(within(article).queryByText('$0')).toBeNull()
    expect(within(article).queryByText('$99')).toBeNull()
    expect(within(article).getByText('운영 (production)')).toBeTruthy()
    const link = within(article).getByRole('link', { name: '호출 상세 보기 →' })
    const destination = new URL(link.getAttribute('href')!, 'https://govbiz.test')
    expect(destination.pathname).toBe(`/ops/traces/${traceId}`)
    expect(Object.fromEntries(destination.searchParams)).toEqual({ name: 'support-program-search', from_time: from, to_time: to, cursor: 'list-2' })
  })

  it('복수 모델과 8자리 소액 합계를 표시하고 비용 미기록 호출을 구분한다', async () => {
    const call_summary = { ...callSummary, models: ['gpt-6-luna', 'text-embedding-3-small'], call_count: 4, missing_model_count: 1, recorded_cost: 0.00000001, missing_cost_count: 2 }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...page, results: [{ ...listRoot, call_summary }] })))
    mount()
    const article = await screen.findByRole('article')
    expect(within(article).getByText('gpt-6-luna')).toBeTruthy()
    expect(within(article).getByText('text-embedding-3-small')).toBeTruthy()
    expect(within(article).getByText('$0.00000001')).toBeTruthy()
    expect(within(article).getByText('모델 호출 4건 · 모델명 미기록 1건 · Langfuse 비용 미기록 2건')).toBeTruthy()
    expect(within(article).getByText(/비용이 기록된 호출만 합산한 금액/)).toBeTruthy()
  })

  it('모델명과 비용이 전부 미기록인 호출을 미호출이나 0원으로 표시하지 않는다', async () => {
    const call_summary = { ...callSummary, models: [], call_count: 2, missing_model_count: 2, recorded_cost: null, missing_cost_count: 2 }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...page, results: [{ ...listRoot, call_summary }] })))
    mount()
    const article = await screen.findByRole('article')
    expect(within(article).getByText('모델명 기록 없음')).toBeTruthy()
    expect(within(article).getByText('비용 기록 없음')).toBeTruthy()
    expect(within(article).getByText('모델 호출 2건 · 모델명 미기록 2건 · Langfuse 비용 미기록 2건')).toBeTruthy()
    expect(within(article).queryByText('기록된 모델 호출 없음')).toBeNull()
    expect(within(article).queryByText('$0')).toBeNull()
  })

  it.each(['complete', 'partial'])('%s 집계의 호출 0건은 조회가 완전할 때만 기록된 호출 없음으로 안내한다', async (status) => {
    const call_summary = { models: [], call_count: 0, missing_model_count: 0, recorded_cost: null, missing_cost_count: 0, status }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...page, results: [{ ...listRoot, call_summary }] })))
    mount()
    const article = await screen.findByRole('article')
    expect(within(article).getByText(status === 'partial' ? '집계 미완료' : '기록된 모델 호출 없음')).toBeTruthy()
    expect(within(article).getByText('비용 기록 없음')).toBeTruthy()
    expect(within(article).queryByText('$0')).toBeNull()
    if (status === 'partial') {
      expect(within(article).getByText('현재 확인된 모델 호출 0건')).toBeTruthy()
      expect(within(article).getByText(/확인된 비용 기록이 없습니다/)).toBeTruthy()
      expect(within(article).queryByText('기록된 모델 호출 없음')).toBeNull()
    }
  })

  it.each(['complete', 'partial'])('%s 집계에서 실제 기록된 0원과 미기록을 구분한다', async (status) => {
    const call_summary = { ...callSummary, recorded_cost: 0, status }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...page, results: [{ ...listRoot, call_summary }] })))
    mount()
    const article = await screen.findByRole('article')
    expect(within(article).getByText('$0')).toBeTruthy()
    expect(within(article).queryByText('비용 기록 없음')).toBeNull()
    if (status === 'partial') expect(within(article).getByText(/표시된 비용은 현재 확인된 금액입니다/)).toBeTruthy()
    else expect(within(article).queryByText(/집계가 아직 완전하지 않습니다/)).toBeNull()
  })

  it.each([
    undefined,
    { ...callSummary, call_count: -1 },
    { ...callSummary, call_count: 1.5 },
    { ...callSummary, missing_model_count: 2 },
    { ...callSummary, missing_cost_count: 2 },
    { ...callSummary, recorded_cost: -1 },
    { ...callSummary, recorded_cost: null },
    { ...callSummary, missing_cost_count: 1 },
    { ...callSummary, models: [''] },
    { ...callSummary, models: ['gpt-6-luna', 'gpt-6-luna'], call_count: 2 },
    { ...callSummary, status: 'unknown' },
  ])('누락되거나 잘못된 호출 집계 계약 %#은 정상 비용처럼 표시하지 않는다', async (call_summary) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...page, results: [{ ...listRoot, call_summary }] })))
    mount()
    expect((await screen.findByRole('alert')).textContent).toContain('AI 실행 추적 응답을 확인할 수 없습니다.')
    expect(screen.queryByRole('article')).toBeNull()
  })

  it.each([
    ['GENERATION', null], ['GENERATION', 0], ['EMBEDDING', null], ['EMBEDDING', 0],
  ] as const)('%s 모델 호출은 펼쳐 표시하며 기록된 비용 %s와 토큰을 그대로 보여준다', async (type, totalCost) => {
    const name = type === 'EMBEDDING' ? 'evidence.embedding.request' : child.name
    const model = type === 'EMBEDDING' ? 'text-embedding-3-small' : child.model
    const observation = { ...child, type, name, model: totalCost === null ? '  ' : model, total_cost: totalCost, environment: 'development' }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...detail, observations: [detail.observations[0], observation] })))
    mount(`/ops/traces/${traceId}`)
    const stages = await screen.findByRole('region', { name: '실행 단계' })
    const modelStage = within(stages).getByText('모델 호출 단계').closest('details')!
    expect(modelStage.open).toBe(true)
    expect(modelStage.querySelector('summary')?.textContent).toContain(name)
    expect(within(modelStage).getByText('모델').nextElementSibling?.textContent).toBe(totalCost === null ? '기록 없음' : model)
    expect(within(modelStage).getByText('단계별 Langfuse 비용 (USD)').nextElementSibling?.textContent).toBe(totalCost === null ? '기록 없음' : '$0')
    expect(within(modelStage).queryByText('모델 호출 단계에서 확인')).toBeNull()
    expect(within(modelStage).getByText('개발 (development)')).toBeTruthy()
    expect(within(modelStage).getByText('토큰 사용량').nextElementSibling?.textContent).toBe(JSON.stringify(child.usage_details, null, 2))
  })

  it.each([null, '', '   ', 'staging'])('환경 값 %s는 누락 또는 원래 환경으로 표시한다', async (environment) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...page, results: [{ ...listRoot, environment }] })))
    mount()
    const article = await screen.findByRole('article')
    expect(within(article).getByText('환경').nextElementSibling?.textContent).toBe(environment === 'staging' ? 'staging' : '기록 없음')
  })

  it('의미 검색의 실제 단계 이름과 모델 호출의 양수 비용 정밀도를 유지한다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...detail, observations: [
      { ...detail.observations[0], name: 'search.semantic.request' },
      { ...child, total_cost: 0.0001952 },
    ] })))
    mount(`/ops/traces/${traceId}`)
    const stages = await screen.findByRole('region', { name: '실행 단계' })
    const searchStage = within(stages).getByText('공고 의미 검색 요청').closest('details')!
    expect(searchStage.querySelector('summary')?.textContent).toContain('search.semantic.request')
    const modelStage = within(stages).getByText('모델 호출 단계').closest('details')!
    expect(within(modelStage).getByText('모델').nextElementSibling?.textContent).toBe(child.model)
    expect(within(modelStage).getByText('단계별 Langfuse 비용 (USD)').nextElementSibling?.textContent).toBe('$0.0001952')
  })

  it.each(['/ops/traces', `/ops/traces/${traceId}`])('%s 조회 장애를 빈 결과로 숨기지 않고 재조회한다', async (url) => {
    const fetch = vi.fn().mockResolvedValueOnce(json({ detail: 'upstream failure' }, 503)).mockResolvedValue(json(url.endsWith(traceId) ? detail : page))
    vi.stubGlobal('fetch', fetch)
    mount(url)
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain('AI 실행 추적 서버에 연결할 수 없습니다.')
    expect(screen.queryByText('이 기간에 기록된 실행이 없습니다.')).toBeNull()
    fireEvent.click(within(alert).getByRole('button', { name: '다시 조회' }))
    await screen.findByRole('region', { name: url.endsWith(traceId) ? '실행 단계' : 'AI 실행 목록' })
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it.each([401, 403])('목록과 상세의 %s 응답은 기존 관리자 인증을 다시 확인한다', async (status) => {
    const expired = vi.fn()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({}, status)))
    const list = mount('/ops/traces', expired)
    await waitFor(() => expect(expired).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('region', { name: 'AI 실행 목록' })).toBeNull()
    list.unmount()
    mount(`/ops/traces/${traceId}`, expired)
    await waitFor(() => expect(expired).toHaveBeenCalledTimes(2))
    expect(screen.queryByRole('region', { name: '실행 단계' })).toBeNull()
  })

  it('다른 추적 ID의 상세 응답을 화면에 노출하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...detail, trace_id: 'another-trace' })))
    mount(`/ops/traces/${traceId}`)
    expect((await screen.findByRole('alert')).textContent).toContain('AI 실행 추적 응답을 확인할 수 없습니다.')
    expect(screen.queryByText(child.output)).toBeNull()
  })
})

it('같은 추적의 여러 실행에서 앱 비용을 한 번만 조회하고 상세와 같은 추정액을 표시한다', async () => {
  const totals = { calls: 2, inputTokens: 36438, outputTokens: 3300, estimatedUsd: '0.006203', unpricedCalls: 0, incompleteUsageCalls: 0 }
  const fetch = vi.fn().mockResolvedValueOnce(json({ ...page, results: [listRoot, { ...listRoot, id: 'other' }] }))
    .mockResolvedValueOnce(json(totals)).mockResolvedValueOnce(json(detail)).mockResolvedValueOnce(json(totals))
  vi.stubGlobal('fetch', fetch)
  mount()
  fireEvent.click((await screen.findAllByRole('button', { name: '앱 비용 조회' }))[0])
  expect(await screen.findAllByText('추정 비용 $0.006203')).toHaveLength(2)
  expect(fetch).toHaveBeenCalledTimes(2)
  fireEvent.click(screen.getAllByRole('link', { name: '호출 상세 보기 →' })[0])
  fireEvent.click(await screen.findByRole('button', { name: '앱 사용량 조회' }))
  expect(await screen.findByText('추정 비용 $0.006203')).toBeTruthy()
  expect(screen.queryByText(/비용 미확정|사용량 불완전|비용을 계산하지 못했습니다|캐시 쓰기 토큰 정보/)).toBeNull()
  expect(fetch.mock.calls[1][0]).toBe(`/api/v1/admin/ai-costs/traces/${traceId}`)
  expect(fetch.mock.calls[3][0]).toBe(fetch.mock.calls[1][0])
})

it('가격 미확정인 호출만 있으면 앱 비용을 0원으로 표시하지 않는다', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(json(page)).mockResolvedValueOnce(json({
    calls: 1, inputTokens: 10, outputTokens: 5, estimatedUsd: '0.000000', unpricedCalls: 1, incompleteUsageCalls: 0,
  })))
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '앱 비용 조회' }))
  expect(await screen.findByText('비용 미확정')).toBeTruthy()
  expect(screen.queryByText(/\$0\.000000/)).toBeNull()
})
