// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { EvaluationCatalog, EvaluationSchedule, ScheduleInput } from '../../../data/ops/opsApi'
import { EvaluationSchedulesPanel } from './EvaluationSchedulesPanel'

const owner = 'core:81'
const id = '10000000-0000-4000-8000-000000000001'
const at = '2026-10-03T00:00:00Z'
const config = { model: 'gpt-6-luna', fixture_sha256: 'a'.repeat(64), max_model_calls: 6, max_input_tokens: 32768, max_output_tokens: 2000, faithfulness_enabled: true as const, faithfulness_version: '4.3.7' as const, answer_relevancy_enabled: true as const, answer_relevancy_version: '4.3.7' as const }
const dataset = { id: 'fixed-context-e01-v1', label: '공통 E01', case_ids: ['E01'], evaluation_scope: 'fixed-answer-context-only', fixture: 'fixture.json',
  captures: [{ id: 'capture', label: '기록' }], baseline: { id: `run:${id}`, label: '검토 기준', version: 3 }, live_config: config, execution_profiles: { replay: 'b'.repeat(64), live: 'c'.repeat(64) } }
const capacity = { calls: 6, input_tokens: 196608, output_tokens: 12000 }
const remaining = { calls: 10, input_tokens: 327680, output_tokens: 20000 }
const readiness = { as_of: at, dataset_id: dataset.id, execution_profile: dataset.execution_profiles.live, evaluation_scope: dataset.evaluation_scope,
  model: config.model, state: 'checked', required: capacity, remaining, blockers: [], warnings: [],
  daily: { limits_revision: 'd'.repeat(64), state: 'enforced', timezone: 'Asia/Seoul', period_start: '2026-10-03T00:00:00+09:00', period_end: '2026-10-04T00:00:00+09:00',
    limits: remaining, allocated: { calls: 0, input_tokens: 0, output_tokens: 0 }, current_day: { calls: 0, input_tokens: 0, output_tokens: 0 }, carried: { calls: 0, input_tokens: 0, output_tokens: 0 }, remaining, recent_changes: [] } }
const result = (input: ScheduleInput): EvaluationSchedule => ({ id: input.request_id, dataset_id: input.dataset_id, requested_by: owner,
  request: { dataset_id: input.dataset_id, reference_capture_id: input.reference_capture_id, baseline_version: input.baseline_version,
    execution_profile: input.execution_profile, live_config: input.live_config, confirm_paid_run: true, execution_mode: 'live', candidate_capture_id: 'new-model-response' },
  max_usage: capacity, daily_at: input.daily_at, starts_on: input.starts_on, ends_on: input.ends_on, reason: input.reason,
  created_at: at, state: 'active', paused_at: null, paused_by: null, pause_reason: '', occurrences: [] })
const initial = { request_id: id, dataset_id: dataset.id, reference_capture_id: `run:${id}`, baseline_version: 3, execution_profile: dataset.execution_profiles.live,
  live_config: config, confirm_paid_run: true as const, daily_at: '09:00', starts_on: '2026-10-03', ends_on: '2026-10-05', reason: '3일 승인' }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const session = { user: { id: owner, username: '관리자' }, csrf_token: 'schedule-csrf', live_enabled: true, datasets: [dataset] }
const mount = (datasets: EvaluationCatalog['datasets'] = [dataset], openCreate = true) => {
  const onExpired = vi.fn()
  render(<MemoryRouter><EvaluationSchedulesPanel owner={owner} datasets={datasets} onExpired={onExpired} refreshKey={0} /></MemoryRouter>)
  if (openCreate) fireEvent.click(screen.getByRole('tab', { name: '새 정기 계획 만들기' }))
  return onExpired
}
const setup = ({ enabled = true, rows = [] as EvaluationSchedule[], readinessResult = readiness as unknown, write = async (input: ScheduleInput) => json(result(input)) } = {}) => {
  const fetch = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.endsWith('/session')) return json(session)
    if (url.includes('/live-readiness?')) return json(readinessResult)
    if (url.includes('/schedules?page=')) return json({ enabled, timezone: 'Asia/Seoul', page: 1, total: rows.length, results: rows })
    return write(JSON.parse(options!.body as string))
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const fill = async () => {
  await screen.findByLabelText('정기 계획 승인 사유')
  fireEvent.change(screen.getByLabelText('시작일'), { target: { value: '2026-10-03' } })
  fireEvent.change(screen.getByLabelText('종료일'), { target: { value: '2026-10-05' } })
  fireEvent.change(screen.getByLabelText('정기 계획 승인 사유'), { target: { value: '3일 승인' } })
  await waitFor(() => expect(screen.getByRole('checkbox')).toHaveProperty('disabled', false))
  fireEvent.click(screen.getByRole('checkbox'))
  await waitFor(() => expect((screen.getByRole('button', { name: '정기 계획 내용 확인' }) as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(screen.getByRole('button', { name: '정기 계획 내용 확인' }))
}
beforeEach(() => { vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(new Date(at)) })
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers() })

describe('일별 정기 평가 계획', () => {
  it('질문 관련성 설정이 없는 이전 서버에서는 새 계획을 승인하지 않는다', async () => {
    const oldConfig = { ...config, answer_relevancy_enabled: undefined, answer_relevancy_version: undefined, max_model_calls: 4 }
    const fetch = setup()
    mount([{ ...dataset, live_config: oldConfig }])
    expect(screen.getByText(/서버의 평가 설정이 오래되었습니다/)).toBeTruthy()
    expect(screen.getByLabelText('정기 평가 자료')).toHaveProperty('disabled', true)
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
    expect(fetch.mock.calls.some(([url]) => url.includes('/live-readiness'))).toBe(false)
  })
  it('정기 평가 계획 제목 옆 도움말에서 접수 조건을 확인하고 닫는다', () => {
    setup(); mount([dataset], false)
    const header = screen.getByRole('heading', { name: '정기 평가 계획' }).closest('header')!
    expect(within(header).getByRole('button', { name: '정기 계획 새로고침' })).toBeTruthy()
    const button = screen.getByRole('button', { name: '정기 평가 계획 도움말' })
    expect(button.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText(/승인한 조건으로 서울 시간 기준 하루 한 번/)).toBeNull()
    fireEvent.click(button)
    expect(button.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText(/조건이 맞지 않으면 접수가 차단됩니다/)).toBeTruthy()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(button.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(button)
  })
  it('등록된 계획을 기본 탭으로 표시하고 키보드로 작성 탭을 전환한다', async () => {
    setup(); mount([dataset], false)
    const list = screen.getByRole('tab', { name: '등록된 정기 계획' })
    const create = screen.getByRole('tab', { name: '새 정기 계획 만들기' })
    expect(list.getAttribute('aria-selected')).toBe('true')
    expect(create.getAttribute('tabindex')).toBe('-1')
    expect(screen.getByRole('tabpanel', { name: '등록된 정기 계획' })).toBeTruthy()
    expect(screen.queryByRole('tabpanel', { name: '새 정기 계획 만들기' })).toBeNull()
    await screen.findByText(/탭에서 계획을 등록할 수 있습니다/)
    fireEvent.keyDown(list, { key: 'ArrowRight' })
    expect(document.activeElement).toBe(create)
    expect(create.getAttribute('aria-selected')).toBe('true')
    expect(screen.getByRole('tabpanel', { name: '새 정기 계획 만들기' }).id).toBe('new-evaluation-schedule')
    fireEvent.keyDown(create, { key: 'Home' })
    expect(document.activeElement).toBe(list)
    expect(list.getAttribute('aria-selected')).toBe('true')
  })
  it('기존 새 계획 해시로 접근하면 작성 탭을 연다', () => {
    const frames: FrameRequestCallback[] = []
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => { frames.push(callback); return frames.length })
    setup()
    render(<MemoryRouter initialEntries={['/ops/schedules#new-evaluation-schedule']}><EvaluationSchedulesPanel owner={owner} datasets={[dataset]} onExpired={vi.fn()} refreshKey={0} /></MemoryRouter>)
    expect(screen.getByRole('tab', { name: '새 정기 계획 만들기' }).getAttribute('aria-selected')).toBe('true')
    const panel = screen.getByRole('tabpanel', { name: '새 정기 계획 만들기' })
    panel.scrollIntoView = vi.fn()
    act(() => frames.at(-1)?.(0))
    expect(panel.scrollIntoView).toHaveBeenCalledOnce()
  })
  it('화면을 연 뒤 기존 새 계획 해시로 이동해도 작성 탭을 연다', () => {
    setup(); mount([dataset], false)
    try {
      act(() => {
        window.history.replaceState(null, '', '#new-evaluation-schedule')
        window.dispatchEvent(new HashChangeEvent('hashchange'))
      })
      expect(screen.getByRole('tab', { name: '새 정기 계획 만들기' }).getAttribute('aria-selected')).toBe('true')
      expect(screen.getByRole('tabpanel', { name: '새 정기 계획 만들기' })).toBeTruthy()
    } finally {
      window.history.replaceState(null, '', window.location.pathname + window.location.search)
    }
  })
  it('탭을 이동해도 작성 중인 값과 최종 확인이 유지된다', async () => {
    setup(); mount(); await fill()
    fireEvent.click(screen.getByRole('tab', { name: '등록된 정기 계획' }))
    expect(screen.queryByRole('region', { name: '정기 계획 최종 확인' })).toBeNull()
    fireEvent.click(screen.getByRole('tab', { name: '새 정기 계획 만들기' }))
    expect(screen.getByLabelText('정기 계획 승인 사유')).toHaveProperty('value', '3일 승인')
    expect(screen.getByRole('region', { name: '정기 계획 최종 확인' })).toBeTruthy()
  })
  it('저장하면 등록된 계획 탭을 열고 새 목록을 불러온다', async () => {
    const rows: EvaluationSchedule[] = []
    setup({ rows, write: async (input) => { const row = result(input); rows.push(row); return json(row) } })
    mount(); await fill()
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    expect(await screen.findByText(/정기 계획을 저장했습니다/)).toBeTruthy()
    expect(screen.getByRole('tab', { name: '등록된 정기 계획' }).getAttribute('aria-selected')).toBe('true')
    expect(await screen.findByRole('heading', { name: '공통 E01' })).toBeTruthy()
  })
  it('승인 사유 없이 계획을 확인하고 저장할 수 있다', async () => {
    const fetch = setup(); mount()
    await screen.findByLabelText('정기 계획 승인 사유')
    expect(screen.getByLabelText('정기 계획 승인 사유')).not.toHaveProperty('required', true)
    await waitFor(() => expect(screen.getByRole('checkbox')).toHaveProperty('disabled', false))
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: '정기 계획 내용 확인' }))
    expect(within(screen.getByRole('region', { name: '정기 계획 최종 확인' })).getByText('미입력')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    await screen.findByText(/정기 계획을 저장했습니다/)
    const request = fetch.mock.calls.find(([url, options]) => url.includes('/schedules') && options?.method === 'POST')
    expect(JSON.parse(request![1]!.body as string).reason).toBe('')
  })
  it('평가 모델 변경 시 선택 모델의 실행 계획을 다시 확인하고 해당 조건으로 승인한다', async () => {
    const alternate = { ...config, model: 'gpt-5-nano' }
    const alternateProfile = 'e'.repeat(64)
    const withOptions = { ...dataset, live_options: [
      { live_config: config, execution_profile: dataset.execution_profiles.live },
      { live_config: alternate, execution_profile: alternateProfile },
    ] }
    let finishCheck!: (response: Response) => void
    const fetch = vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith('/session')) return json(session)
      if (url.includes('/live-readiness?')) {
        if (new URL(url, 'http://localhost').searchParams.get('model') === alternate.model) {
          return await new Promise<Response>((resolve) => { finishCheck = resolve })
        }
        return json(readiness)
      }
      if (url.includes('/schedules?page=')) return json({ enabled: true, timezone: 'Asia/Seoul', page: 1, total: 0, results: [] })
      return json(result(JSON.parse(options!.body as string)))
    })
    vi.stubGlobal('fetch', fetch)
    mount([withOptions])
    await waitFor(() => expect(screen.getByRole('checkbox')).toHaveProperty('disabled', false))
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.change(screen.getByRole('combobox', { name: '평가 모델' }), { target: { value: alternate.model } })
    expect(screen.getByRole('checkbox')).toHaveProperty('checked', false)
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
    await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.includes(`model=${alternate.model}`) && url.includes(`execution_profile=${alternateProfile}`))).toBe(true))
    await act(async () => finishCheck(json({ ...readiness, model: alternate.model, execution_profile: alternateProfile })))
    await waitFor(() => expect(screen.getByRole('checkbox')).toHaveProperty('disabled', false))
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: '정기 계획 내용 확인' }))
    expect(within(screen.getByRole('region', { name: '정기 계획 최종 확인' })).getByText(/gpt-5-nano/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    await screen.findByText(/정기 계획을 저장했습니다/)
    const request = fetch.mock.calls.find(([url, options]) => url.includes('/schedules') && options?.method === 'POST')
    expect(JSON.parse(request![1]!.body as string)).toMatchObject({ live_config: alternate, execution_profile: alternateProfile })
  })
  it('비활성 상태에도 설정 항목과 기존 계획·읽기 전용 점검을 표시하고 유료 승인은 막는다', async () => {
    const fetch = setup({ enabled: false, rows: [result(initial)] }); mount([dataset], false)
    expect(await screen.findByRole('heading', { name: '공통 E01' })).toBeTruthy()
    expect(within(screen.getByRole('region', { name: '등록된 정기 계획' })).getByText('승인된 계획')).toBeTruthy()
    fireEvent.click(screen.getByText('등록된 계획과 날짜별 접수 기록 읽는 법'))
    expect(screen.getByText(/차단된 날짜는 조건을 고쳐도 당일 자동 재접수하지 않습니다/)).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: '새 정기 계획 만들기' }))
    await screen.findByText(/정기 접수: 비활성화/)
    await screen.findByRole('table', { name: '회당 최대량과 전체 잔여 한도' })
    expect(screen.getByRole('combobox', { name: '정기 평가 자료' })).toBeTruthy()
    expect(screen.getByRole('combobox', { name: '평가 모델' })).toHaveProperty('value', 'gpt-6-luna')
    expect(screen.getByText('검토 기준 · 버전 3')).toBeTruthy()
    for (const [name, text] of [['시작일', '시작일과 종료일을 포함해 최대 31일'], ['종료일', '최대 31일']] as const) {
      const description = screen.getByLabelText(name).getAttribute('aria-describedby')!
      expect(document.getElementById(description)?.textContent).toContain(text)
    }
    expect(screen.getByRole('textbox', { name: '정기 계획 승인 사유', description: /무엇을 확인하려는지와 승인 범위/ })).toBeTruthy()
    fireEvent.click(screen.getByText('예산 표 읽는 법과 한도 설정 기준'))
    expect(screen.getByText(/평가 1번이 API 호출 1회를 뜻하지는 않습니다/)).toBeTruthy()
    expect(screen.getByLabelText('정기 계획 승인 사유').closest('fieldset')).toHaveProperty('disabled', false)
    fireEvent.change(screen.getByLabelText('정기 계획 승인 사유'), { target: { value: '나중에 승인할 설정' } })
    expect(screen.getByLabelText('정기 계획 승인 사유')).toHaveProperty('value', '나중에 승인할 설정')
    expect(screen.queryByRole('textbox', { name: '고정 모델' })).toBeNull()
    expect(screen.queryByRole('textbox', { name: '고정 비교 기준' })).toBeNull()
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
    expect(screen.getByRole('checkbox', { name: /선택한 평가 자료를 OpenAI에 전송/ })).toHaveProperty('checked', false)
    expect(screen.getByRole('button', { name: '정기 계획 내용 확인' })).toHaveProperty('disabled', true)
    expect(screen.getByRole('link', { name: '예산 관리에서 한도 확인' }).getAttribute('href')).toBe('/ops/budget')
    expect(screen.getByRole('link', { name: '평가 이력에서 비교 기준 확인' }).getAttribute('href')).toBe('/ops/evaluations')
    expect(fetch.mock.calls.some(([url]) => url.includes('/live-readiness?'))).toBe(true)
    expect(fetch.mock.calls.every(([, options]) => !options?.method)).toBe(true)
  })
  it('이전 검색 평가 자료는 새 정기 계획에서 선택할 수 없다', async () => {
    const rag = { ...dataset, id: 'fixed-rag-v1', label: '고정 원문 RAG', evaluation_scope: 'source-chunks-retrieval-answer' }
    setup({ readinessResult: { ...readiness, dataset_id: rag.id, evaluation_scope: rag.evaluation_scope } }); mount([rag])
    expect(await screen.findByText(/새 모델 평가 설정이 있는 자료가 없습니다/)).toBeTruthy()
    expect(screen.queryByRole('option', { name: '고정 원문 RAG' })).toBeNull()
  })
  it('고정 기준이 없으면 자료에 저장된 비교 답변을 확인하고 정기 계획에 저장한다', async () => {
    const missingBaseline = { ...dataset, baseline: null }
    const rows: EvaluationSchedule[] = []
    const fetch = setup({ rows, write: async (input) => { const row = result(input); rows.push(row); return json(row) } })
    mount([missingBaseline]); await fill()
    expect(screen.getByText('비교 기준: 평가 자료에 저장된 비교 답변 · 기록')).toBeTruthy()
    const confirmation = screen.getByRole('region', { name: '정기 계획 최종 확인' })
    expect(within(confirmation).getByText(/평가 자료에 저장된 비교 답변 · 기록/)).toBeTruthy()
    expect(within(confirmation).getByText(/고정 기준으로 승인된 답변은 아닙니다/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    expect(await screen.findByText(/정기 계획을 저장했습니다/)).toBeTruthy()
    const request = fetch.mock.calls.find(([url, options]) => url.includes('/schedules') && options?.method === 'POST')
    expect(JSON.parse(request![1]!.body as string)).toMatchObject({ reference_capture_id: 'capture', baseline_version: null })
    fireEvent.click(await screen.findByText('승인 조건과 사유'))
    expect(screen.getByText('비교 기준: 평가 자료에 저장된 비교 답변')).toBeTruthy()
    expect(screen.queryByRole('link', { name: /승인한 비교 기준 보기/ })).toBeNull()
  })
  it('사용할 비교 답변이 없으면 정기 계획 승인을 막는다', async () => {
    setup(); mount([{ ...dataset, baseline: null, captures: [] }])
    await screen.findByText('설정·예산 점검: 조회 완료')
    expect(screen.getByText('비교 기준: 사용할 비교 답변 없음')).toBeTruthy()
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
  })
  it('자료가 없어도 입력 항목을 보여주고 이후 들어온 자료를 자동 선택한다', async () => {
    const fetch = setup({ enabled: false })
    const view = render(<MemoryRouter><EvaluationSchedulesPanel owner={owner} datasets={[]} onExpired={vi.fn()} refreshKey={0} /></MemoryRouter>)
    fireEvent.click(screen.getByRole('tab', { name: '새 정기 계획 만들기' }))
    expect(screen.getByLabelText('정기 평가 자료')).toHaveProperty('disabled', true)
    expect(screen.getByLabelText('정기 계획 승인 사유')).toBeTruthy()
    expect(screen.getByText(/새 모델 평가 설정이 있는 자료가 없습니다/)).toBeTruthy()
    expect(fetch.mock.calls.some(([url]) => url.includes('/live-readiness?'))).toBe(false)
    view.rerender(<MemoryRouter><EvaluationSchedulesPanel owner={owner} datasets={[dataset]} onExpired={vi.fn()} refreshKey={0} /></MemoryRouter>)
    await screen.findByRole('table', { name: '회당 최대량과 전체 잔여 한도' })
    expect(screen.getByLabelText('정기 평가 자료')).toHaveProperty('value', dataset.id)
  })
  it('입력 한도가 없으면 정기 계획 승인을 차단한다', async () => {
    const value = { ...readiness, remaining: { ...remaining, input_tokens: null }, warnings: [{ code: 'INPUT_BUDGET_UNCONFIGURED', message: '누적 입력 토큰 한도가 설정되지 않았습니다.' }] }
    setup({ readinessResult: value }); mount()
    await screen.findByText('설정·예산 점검: 조회 완료')
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
    expect(screen.getByRole('button', { name: '정기 계획 내용 확인' })).toHaveProperty('disabled', true)
    expect(screen.getByText(/정기 계획에는 누적 입력 토큰 한도가 필수/)).toBeTruthy()
    expect(within(screen.getByRole('list', { name: '정기 계획 주의 사항' })).getByText('누적 입력 토큰 한도가 설정되지 않았습니다.')).toBeTruthy()
  })
  it.each(['missing', 'disabled', 'exhausted', 'invalid'] as const)('이전 하루 한도 상태 %s와 무관하게 전체 한도로 정기 계획을 승인한다', async (state) => {
    const daily = state === 'missing' ? undefined : state === 'invalid' ? { invalid: true } : state === 'disabled'
      ? { ...readiness.daily, state: 'disabled', remaining: null, allocated: null, current_day: null, carried: null }
      : { ...readiness.daily, state: 'exceeded', remaining: null }
    setup({ readinessResult: { ...readiness, daily } }); mount()
    await waitFor(() => expect(screen.getByRole('checkbox')).toHaveProperty('disabled', false))
    expect(screen.queryByText(/일별 예산/)).toBeNull()
  })
  it('호출별 예약 점검이 통과해도 전체 한도가 최대량 미만이면 정기 승인을 차단한다', async () => {
    const required = { calls: 2, input_tokens: 65536, output_tokens: 4000 }
    const small = { calls: 10, input_tokens: 32768, output_tokens: 2000 }
    const warnings = ['INPUT_TOKENS', 'OUTPUT_TOKENS'].map((item) => ({ code: `PARTIAL_${item}`, message: '실행 중 중단될 수 있습니다.' }))
    setup({ readinessResult: { ...readiness, incremental_tokens: true, required, warnings, remaining: small } }); mount()
    await screen.findByText('설정·예산 점검: 조회 완료')
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
    expect(screen.getByText(/정기 평가는 회당 최대량을 전부 예약하므로/)).toBeTruthy()
  })
  it('전체 부족량과 차단 사유를 분리하고 실제 0과 미설정을 구분한다', async () => {
    const left = { calls: 0, input_tokens: 0, output_tokens: 0 }
    setup({ enabled: false, readinessResult: { ...readiness, state: 'blocked', remaining: { ...left, input_tokens: null },
      daily: { ...readiness.daily, limits: left, remaining: left },
      blockers: [{ code: 'LIVE_DISABLED', message: '선택한 새 모델 평가가 비활성화되어 있습니다.' }],
      warnings: [{ code: 'INPUT_BUDGET_UNKNOWN', message: '미확인 과거 입력 사용량을 먼저 검토하세요.' }] } }); mount()
    const table = await screen.findByRole('table', { name: '회당 최대량과 전체 잔여 한도' })
    const inputRow = within(table).getByRole('row', { name: '입력 토큰 196,608 확인 불가·미설정' })
    expect(within(inputRow).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['196,608', '확인 불가·미설정'])
    expect(screen.getByText('전체 호출 부족량: 6 · 회당 최대량 기준')).toBeTruthy()
    expect(within(screen.getByRole('list', { name: '정기 계획 차단 사유' })).getByText(/새 모델 평가가 비활성화/)).toBeTruthy()
    expect(within(screen.getByRole('list', { name: '정기 계획 주의 사항' })).getByText(/미확인 과거 입력/)).toBeTruthy()
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
  })
  it('새로고침 중·실패 후에는 이전 점검으로 승인하지 않고 GET 재조회만 수행한다', async () => {
    let finish!: (value: Response) => void
    const read = vi.fn().mockResolvedValueOnce(json(readiness)).mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve }))
    const fetch = vi.fn(async (url: string) => url.includes('/live-readiness?') ? read() : json({ enabled: true, timezone: 'Asia/Seoul', page: 1, total: 0, results: [] }))
    vi.stubGlobal('fetch', fetch); mount()
    await waitFor(() => expect(screen.getByRole('checkbox')).toHaveProperty('disabled', false))
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: '정기 계획 새로고침' }))
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
    expect(screen.getByRole('checkbox')).toHaveProperty('checked', false)
    expect(screen.queryByRole('table', { name: '회당 최대량과 전체 잔여 한도' })).toBeNull()
    await act(async () => finish(json({ detail: '점검 서버 연결 실패' }, 503)))
    await screen.findByText('설정·예산 점검: 조회 실패')
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
    expect(screen.getByRole('button', { name: '정기 계획 내용 확인' })).toHaveProperty('disabled', true)
    expect(fetch.mock.calls.every(([url]) => url.includes('/live-readiness?') || url.includes('/schedules?page='))).toBe(true)
  })
  it.each(['dataset', 'profile'] as const)('%s 변경 뒤 늦게 도착한 이전 준비 상태를 폐기한다', async (changed) => {
    let finish!: (value: Response) => void
    let checks = 0
    const next = { ...dataset, id: changed === 'dataset' ? 'fixed-context-e02-v1' : dataset.id,
      execution_profiles: { ...dataset.execution_profiles, live: changed === 'profile' ? 'f'.repeat(64) : dataset.execution_profiles.live } }
    const fetch = vi.fn(async (url: string) => {
      if (!url.includes('/live-readiness?')) return json({ enabled: true, timezone: 'Asia/Seoul', page: 1, total: 0, results: [] })
      checks += 1
      if (checks === 1) return new Promise<Response>((resolve) => { finish = resolve })
      return json({ ...readiness, dataset_id: next.id, execution_profile: next.execution_profiles.live, state: 'blocked', blockers: [{ code: 'LIVE_DISABLED', message: '변경된 설정은 평가 비활성 상태입니다.' }] })
    })
    vi.stubGlobal('fetch', fetch)
    const view = render(<MemoryRouter><EvaluationSchedulesPanel owner={owner} datasets={[dataset]} onExpired={vi.fn()} refreshKey={0} /></MemoryRouter>)
    fireEvent.click(screen.getByRole('tab', { name: '새 정기 계획 만들기' }))
    await waitFor(() => expect(checks).toBe(1))
    view.rerender(<MemoryRouter><EvaluationSchedulesPanel owner={owner} datasets={[next]} onExpired={vi.fn()} refreshKey={0} /></MemoryRouter>)
    await screen.findByText('변경된 설정은 평가 비활성 상태입니다.')
    await act(async () => finish(json(readiness)))
    expect(screen.getByText('변경된 설정은 평가 비활성 상태입니다.')).toBeTruthy()
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
    expect(screen.getByLabelText('정기 평가 자료')).toHaveProperty('value', next.id)
  })
  it('정기 접수 상태 조회가 실패하면 예산 점검이 통과해도 승인하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url.includes('/live-readiness?') ? json(readiness) : json({ detail: '조회 실패' }, 503)))
    mount()
    await screen.findByText(/정기 접수 상태 조회 실패:/)
    fireEvent.click(screen.getByRole('tab', { name: '등록된 정기 계획' }))
    expect(within(screen.getByRole('region', { name: '등록된 정기 계획' })).getByRole('alert').textContent).toContain('정기 계획 새로고침')
    fireEvent.click(screen.getByRole('tab', { name: '새 정기 계획 만들기' }))
    await screen.findByText('설정·예산 점검: 조회 완료')
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
  })
  it.each([['2026-10-02', '2026-10-03'], ['2026-11-03', '2026-11-03'], ['2026-10-03', '2026-11-03']])('잘못된 승인 기간 %s ~ %s는 확인을 막는다', async (start, end) => {
    setup(); mount()
    await waitFor(() => expect(screen.getByRole('checkbox')).toHaveProperty('disabled', false))
    fireEvent.change(screen.getByLabelText('시작일'), { target: { value: start } })
    fireEvent.change(screen.getByLabelText('종료일'), { target: { value: end } })
    fireEvent.change(screen.getByLabelText('정기 계획 승인 사유'), { target: { value: '일정 준비' } })
    fireEvent.click(screen.getByRole('checkbox'))
    expect(screen.getByRole('button', { name: '정기 계획 내용 확인' })).toHaveProperty('disabled', true)
    expect(screen.getByText(/오늘부터 30일 안에 시작하는 1~31일 기간/)).toBeTruthy()
  })
  it('기간 전체 상한을 확인한 뒤 관리자·CSRF·고정 기준으로만 저장한다', async () => {
    const fetch = setup(); mount(); await fill()
    expect(screen.getByText(/3일 전체 최대 18회/)).toBeTruthy()
    const confirmation = screen.getByRole('region', { name: '정기 계획 최종 확인' })
    expect(document.activeElement).toBe(confirmation)
    expect(within(confirmation).getByText('공통 E01')).toBeTruthy()
    expect(within(confirmation).getByText(/gpt-6-luna.*기준 버전 3/)).toBeTruthy()
    expect(within(confirmation).getByText(/2026-10-03 ~ 2026-10-05/)).toBeTruthy()
    expect(within(confirmation).getByText(/회당 최대 6회 \/ 입력 196,608 \/ 출력 12,000 토큰/)).toBeTruthy()
    expect(fetch.mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    await screen.findByText(/정기 계획을 저장했습니다/)
    const writes = fetch.mock.calls.filter(([, options]) => options?.method === 'POST')
    expect(writes).toHaveLength(1)
    expect(writes[0][1]).toMatchObject({ headers: { 'X-CSRFToken': 'schedule-csrf' }, credentials: 'same-origin' })
    expect(JSON.parse(writes[0][1]!.body as string)).toMatchObject({ ...initial, request_id: expect.any(String) })
  })
  it('Prefect 등록을 확인하지 못하면 Ops 저장 사실을 알리고 같은 계획으로 재시도한다', async () => {
    const writes: ScheduleInput[] = []
    const detail = '변경 내용은 Ops에 저장됐지만 Prefect 일정 반영을 확인하지 못했습니다.'
    setup({ write: async (input) => {
      writes.push(input)
      return writes.length === 1 ? json({ code: 'PREFECT_SCHEDULE_UNCONFIRMED', detail }, 503) : json(result(input))
    } })
    mount(); await fill()
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    expect((await screen.findByRole('alert')).textContent).toContain(detail)
    expect(screen.queryByText(/정기 계획을 저장했습니다/)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    await screen.findByText(/정기 계획을 저장했습니다/)
    expect(writes).toHaveLength(2)
    expect(writes[1]).toEqual(writes[0])
  })
  it('응답 유실 후 같은 UUID와 조건으로 재시도하고 폼 변경을 막는다', async () => {
    const writes: ScheduleInput[] = []
    setup({ write: async (input) => { writes.push(input); if (writes.length === 1) throw new TypeError('network'); return json(result(input)) } })
    mount(); await fill()
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    await screen.findByRole('alert')
    expect(screen.queryByRole('button', { name: '정기 계획 수정' })).toBeNull()
    expect(screen.getByLabelText('정기 계획 승인 사유').closest('fieldset')!.disabled).toBe(true)
    fireEvent.click(screen.getByRole('tab', { name: '등록된 정기 계획' }))
    fireEvent.click(screen.getByRole('tab', { name: '새 정기 계획 만들기' }))
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    await screen.findByText(/정기 계획을 저장했습니다/)
    expect(writes).toHaveLength(2); expect(writes[0]).toEqual(writes[1])
  })
  it('처음 전송하기 전 준비 조건이 바뀌면 최종 저장을 차단한다', async () => {
    const value = { ...readiness, blockers: [] as { code: string; message: string }[] }
    const fetch = setup({ readinessResult: value }); mount(); await fill()
    value.state = 'blocked'; value.blockers = [{ code: 'LIVE_DISABLED', message: '새 모델 평가 비활성화' }]
    fireEvent.click(screen.getByRole('button', { name: '정기 계획 새로고침' }))
    await screen.findByText('새 모델 평가 비활성화')
    expect(screen.getByRole('button', { name: '확인한 정기 계획 저장' })).toHaveProperty('disabled', true)
    expect(fetch.mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(0)
  })
  it('이미 전송한 승인 응답이 유실되면 이후 비활성화되어도 같은 UUID로 저장 여부를 재확인한다', async () => {
    const writes: ScheduleInput[] = []
    let enabled = true
    const fetch = vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith('/session')) return json(session)
      if (url.includes('/live-readiness?')) return json(readiness)
      if (url.includes('/schedules?page=')) return json({ enabled, timezone: 'Asia/Seoul', page: 1, total: 0, results: [] })
      const input = JSON.parse(options!.body as string) as ScheduleInput
      writes.push(input)
      if (writes.length === 1) { enabled = false; throw new TypeError('network') }
      return json(result(input))
    })
    vi.stubGlobal('fetch', fetch); mount(); await fill()
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    await screen.findByRole('alert')
    fireEvent.click(screen.getByRole('button', { name: '정기 계획 새로고침' }))
    await screen.findByText(/정기 접수: 비활성화/)
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
    expect(screen.getByRole('button', { name: '확인한 정기 계획 저장' })).toHaveProperty('disabled', false)
    expect(screen.queryByRole('button', { name: '정기 계획 수정' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '확인한 정기 계획 저장' }))
    await screen.findByText(/정기 계획을 저장했습니다/)
    expect(writes).toHaveLength(2); expect(writes[0]).toEqual(writes[1])
  })
  it('활성 계획의 중지는 명시적 확인과 사유로 저장한다', async () => {
    const row = result(initial)
    const fetch = setup({ rows: [row], write: async (input) => json({ ...row, state: 'paused', paused_at: at, paused_by: owner, pause_reason: input.reason }) })
    mount([dataset], false)
    fireEvent.click(await screen.findByText('계획 중지'))
    fireEvent.change(await screen.findByLabelText('공통 E01 계획 중지 사유'), { target: { value: '모델 변경으로 중지' } })
    fireEvent.click(screen.getByRole('button', { name: '계획 중지 내용 확인' }))
    expect(fetch.mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: '중지 사유 수정' }))
    expect(screen.getByLabelText('공통 E01 계획 중지 사유')).toHaveProperty('disabled', false)
    fireEvent.click(screen.getByRole('button', { name: '계획 중지 내용 확인' }))
    fireEvent.click(screen.getByRole('button', { name: '확인한 계획 중지' }))
    await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.endsWith(`/${id}/pause`))).toBe(true))
  })
  it('선택 목록에 없는 기존 계획도 서버의 자료 이름으로 표시하고 중지한다', async () => {
    const row = { ...result(initial), dataset_label: '이전 기본 제공 자료' }
    const fetch = setup({ rows: [row], write: async (input) => json({ ...row, state: 'paused', paused_at: at, paused_by: owner, pause_reason: input.reason }) })
    mount([], false)
    expect(await screen.findByRole('heading', { name: '이전 기본 제공 자료' })).toBeTruthy()
    fireEvent.click(screen.getByText('계획 중지'))
    fireEvent.change(screen.getByLabelText('이전 기본 제공 자료 계획 중지 사유'), { target: { value: '자료 전환' } })
    fireEvent.click(screen.getByRole('button', { name: '계획 중지 내용 확인' }))
    fireEvent.click(screen.getByRole('button', { name: '확인한 계획 중지' }))
    await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.endsWith(`/${id}/pause`))).toBe(true))
  })
  it('구버전 서버가 자료 이름을 제공하지 않고 선택 목록도 없으면 자료 ID를 표시한다', async () => {
    setup({ rows: [result(initial)] }); mount([], false)
    expect(await screen.findByRole('heading', { name: dataset.id })).toBeTruthy()
  })
  it('최종 전송 전에 수정하면 유료 실행 동의를 다시 받는다', async () => {
    const fetch = setup(); mount(); await fill()
    fireEvent.click(screen.getByRole('button', { name: '정기 계획 수정' }))
    expect(screen.queryByRole('region', { name: '정기 계획 최종 확인' })).toBeNull()
    expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(false)
    expect(fetch.mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(0)
  })
  it('계획 중지 후 대기 기록은 중지 사유를 표시하고 접수된 실행 링크는 유지한다', async () => {
    const row = result(initial)
    row.occurrences = [{ id, scheduled_on: '2026-10-03', status: 'PENDING', reason_code: '', run_id: null, run_status: null },
      { id: '20000000-0000-4000-8000-000000000002', scheduled_on: '2026-10-04', status: 'SUBMITTED', reason_code: '', run_id: id, run_status: 'QUEUED' }]
    const rows = [row]
    setup({ rows, write: async (input) => {
      rows[0] = { ...row, state: 'paused', paused_at: at, paused_by: owner, pause_reason: input.reason,
        occurrences: [{ ...row.occurrences[0], status: 'BLOCKED', reason_code: 'SCHEDULE_CLOSED' }, row.occurrences[1]] }
      return json(rows[0])
    } })
    mount([dataset], false)
    await within(await screen.findByRole('list', { name: '날짜별 접수 기록' })).findByText(/접수 확인 중/)
    fireEvent.click(screen.getByText('계획 중지'))
    fireEvent.change(screen.getByLabelText('공통 E01 계획 중지 사유'), { target: { value: '배포 전 중지' } })
    fireEvent.click(screen.getByRole('button', { name: '계획 중지 내용 확인' }))
    fireEvent.click(screen.getByRole('button', { name: '확인한 계획 중지' }))
    await screen.findByText(/접수 차단: 계획이 중지되었거나 승인 기간이 끝났습니다/)
    expect(within(screen.getByRole('list', { name: '날짜별 접수 기록' })).queryByText(/접수 확인 중/)).toBeNull()
    expect(screen.getByRole('link', { name: '실행 보기 · QUEUED' }).getAttribute('href')).toBe(`/ops/evaluations/${id}`)
  })
  it('중지 응답이 유실되면 같은 요청으로 재확인하고 확인 영역을 유지한다', async () => {
    const row = result(initial)
    let attempts = 0
    const fetch = setup({ rows: [row], write: async (input) => {
      attempts += 1
      if (attempts === 1) throw new Error('연결이 끊겼습니다')
      return json({ ...row, state: 'paused', paused_at: at, paused_by: owner, pause_reason: input.reason })
    } })
    mount([dataset], false)
    fireEvent.click(await screen.findByText('계획 중지'))
    fireEvent.change(screen.getByLabelText('공통 E01 계획 중지 사유'), { target: { value: '점검' } })
    fireEvent.click(screen.getByRole('button', { name: '계획 중지 내용 확인' }))
    fireEvent.click(screen.getByRole('button', { name: '확인한 계획 중지' }))
    const retry = await screen.findByRole('button', { name: '같은 요청으로 계획 중지 확인' })
    fireEvent.click(screen.getByRole('tab', { name: '새 정기 계획 만들기' }))
    fireEvent.click(screen.getByRole('tab', { name: '등록된 정기 계획' }))
    fireEvent.click(screen.getByText('계획 중지'))
    expect(retry.closest('details')).toHaveProperty('open', true)
    expect(screen.queryByRole('button', { name: '중지 사유 수정' })).toBeNull()
    fireEvent.click(retry)
    await waitFor(() => expect(fetch.mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(2))
    const requests = fetch.mock.calls.filter(([, options]) => options?.method === 'POST').map(([, options]) => JSON.parse(options!.body as string))
    expect(requests[1]).toEqual(requests[0])
  })
  it('날짜별로 실제 운영 버전과 서비스 기본값 및 조회 실패를 구분한다', async () => {
    const row = result(initial)
    row.occurrences = [
      { id, scheduled_on: '2026-10-03', status: 'SUBMITTED', reason_code: '', run_id: id, run_status: 'COMPLETED', production_prompt_version: 7 },
      { id: '20000000-0000-4000-8000-000000000002', scheduled_on: '2026-10-04', status: 'SUBMITTED', reason_code: '', run_id: id, run_status: 'RUNNING', production_prompt_version: null },
      { id: '20000000-0000-4000-8000-000000000003', scheduled_on: '2026-10-05', status: 'BLOCKED', reason_code: 'PRODUCTION_PROMPT_UNAVAILABLE', run_id: null, run_status: null, production_prompt_version: null },
    ]
    setup({ rows: [row] }); mount([dataset], false)
    expect(await screen.findByText('운영 프롬프트 v7')).toBeTruthy()
    expect(screen.getAllByText('서비스 기본 프롬프트')).toHaveLength(1)
    expect(screen.getByText(/운영 프롬프트를 확인할 수 없어/)).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: '새 정기 계획 만들기' }))
    expect(screen.getByText(/변경하거나 복원한 버전은 다음 회차부터/)).toBeTruthy()
  })
  it('차단 사유와 접수된 실행 링크를 함께 보여준다', async () => {
    const row = result(initial)
    row.occurrences = [{ id, scheduled_on: '2026-10-03', status: 'BLOCKED', reason_code: 'PREVIOUS_RUN_UNFINISHED', run_id: null, run_status: null },
      { id: '20000000-0000-4000-8000-000000000002', scheduled_on: '2026-10-04', status: 'SUBMITTED', reason_code: '', run_id: id, run_status: 'COMPLETED' }]
    setup({ rows: [row] }); mount([dataset], false)
    await screen.findByText(/이 자료의 이전 실행이 아직 끝나지 않았습니다/)
    expect(screen.getByRole('link', { name: '실행 보기 · COMPLETED' }).getAttribute('href')).toBe(`/ops/evaluations/${id}`)
  })
  it('세션 만료는 기존 로그인 경로로 처리한다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({}, 401)))
    const expired = mount()
    await waitFor(() => expect(expired).toHaveBeenCalled())
    expect(screen.getByRole('checkbox')).toHaveProperty('disabled', true)
  })
})
