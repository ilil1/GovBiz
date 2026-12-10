// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { setBudgetLimits, type BudgetLimitsInput, type BudgetSummary } from '../../../data/ops/opsApi'
import { BudgetLimitsForm } from './BudgetLimitsForm'

const at = '2026-10-03T01:00:00Z'
const owner = 'core:81'
const summary: BudgetSummary = {
  state: 'unconfigured', limits_revision: 'a'.repeat(64), limits: null, allocated: null,
  remaining: null, breakdown: null, reservation_count: 0, legacy_live_run_count: 2,
  change_count: 0, recent_changes: [],
}
const session = { user: { id: owner, username: '관리자' }, csrf_token: 'csrf-test', live_enabled: false, datasets: [] }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const success = (data: BudgetLimitsInput) => ({ change: {
  request_id: data.request_id, actor: owner, source: 'CORE_ADMIN', reason: data.reason,
  previous_limits: null, limits: { calls: data.calls, output_tokens: data.output_tokens, input_tokens: data.input_tokens }, created_at: at,
} })
const mount = (onSaved = vi.fn(), onExpired = vi.fn(), data = summary) => {
  render(<BudgetLimitsForm summary={data} owner={owner} onSaved={onSaved} onExpired={onExpired} />)
  return { onSaved, onExpired }
}
const fill = () => {
  fireEvent.click(screen.getByRole('button', { name: /전체 한도 (설정|변경)하기/ }))
  fireEvent.click(screen.getByRole('button', { name: '필요량 확인 없이 직접 입력' }))
  expect(screen.getByText(/필요한 양은 이전 단계에서 확인/)).toBeTruthy()
  fireEvent.change(screen.getByLabelText('AI 요청 허용 횟수'), { target: { value: '7' } })
  fireEvent.change(screen.getByLabelText('AI 답변 허용량 (출력 토큰)'), { target: { value: '776' } })
  fireEvent.change(screen.getByLabelText('한도 변경 사유'), { target: { value: ' 검토한 과거 사용량 한도 ' } })
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

const profile = 'b'.repeat(64)
const config = { model: 'test-model', fixture_sha256: 'c'.repeat(64), max_model_calls: 6, max_output_tokens: 25, faithfulness_enabled: true as const, faithfulness_version: '4.3.7' as const, answer_relevancy_enabled: true as const, answer_relevancy_version: '4.3.7' as const }
const catalog = { datasets: [{
  id: 'fixed', label: '공고 답변 평가', case_ids: ['Q01'], fixture: 'fixture',
  evaluation_scope: 'fixed-answer-context-only', captures: [{ id: 'capture', label: '기준' }],
  baseline: null, live_config: config, live_options: [{ live_config: config, execution_profile: profile }],
  execution_profiles: { replay: 'a'.repeat(64), live: profile },
}] }
const required = { calls: 6, input_tokens: 100, output_tokens: 50 }
const readiness = { as_of: at, dataset_id: 'fixed', execution_profile: profile,
  evaluation_scope: 'fixed-answer-context-only', model: 'test-model', state: 'blocked', incremental_tokens: true,
  required, remaining: null, blockers: [{ code: 'BUDGET_UNCONFIGURED', message: '누적 한도를 설정하세요.' }], warnings: [],
}
const setupPlanning = (budget: BudgetSummary = summary) => {
  const fetch = vi.fn(async (url: string, _options?: RequestInit) => {
    if (url.includes('/evaluation-catalog')) return json(catalog)
    if (url.includes('/evaluations/live-readiness?')) return json(readiness)
    if (url.endsWith('/budget')) return json({ ...budget, as_of: at })
    return json({ detail: '예상하지 못한 요청' }, 500)
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const inspectNeeds = async () => {
  fireEvent.click(screen.getByRole('button', { name: /전체 한도 (설정|변경)하기/ }))
  expect(screen.getByText('1. 어떤 평가를 할지 고르세요')).toBeTruthy()
  expect(screen.queryByRole('button', { name: '필요한 양 계산하기' })).toBeNull()
  const dataset = await screen.findByRole('combobox', { name: '평가 자료 선택' })
  fireEvent.change(dataset, { target: { value: 'fixed' } })
  fireEvent.change(screen.getByRole('combobox', { name: '평가 모델 선택' }), { target: { value: 'test-model' } })
  fireEvent.click(screen.getByRole('button', { name: '필요량 확인' }))
  await screen.findByText('이번 평가의 최대 가능량')
  expect(screen.queryByRole('heading', { name: '2. 얼마나 사용할지 정하기' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '최대 가능량으로 입력하고 계속' }))
}

const expectChange = (name: string, before: string, remaining: string, after: string, afterRemaining: string, message: string) => {
  const section = within(screen.getByRole('region', { name: `${name} 한도 변화` }))
  for (const [label, expected] of [
    ['현재 전체 한도', before], ['현재 남은 한도', remaining],
    ['저장 시 전체 한도', after], ['저장 시 남은 한도', afterRemaining],
  ]) expect(section.getByText(label).nextElementSibling?.textContent).toBe(expected)
  expect(section.getByText(message)).toBeTruthy()
  return section
}

describe('관리자 누적 한도 변경', () => {
  it('질문 관련성 설정이 없는 이전 서버의 예산을 승인하지 않는다', async () => {
    const legacy = { ...config, answer_relevancy_enabled: undefined, answer_relevancy_version: undefined, max_model_calls: 4 }
    const legacyDataset = { ...catalog.datasets[0], live_config: legacy, live_options: [{ live_config: legacy, execution_profile: profile }] }
    const fetch = vi.fn(async (url: string) => url.includes('/evaluation-catalog') ? json({ datasets: [legacyDataset] }) : json({ ...summary, as_of: at }))
    vi.stubGlobal('fetch', fetch)
    mount()
    fireEvent.click(screen.getByRole('button', { name: /전체 한도 (설정|변경)하기/ }))
    expect((await screen.findByRole('alert')).textContent).toContain('서버의 평가 설정이 오래되었습니다')
    expect(screen.queryByRole('button', { name: '필요량 확인' })).toBeNull()
    expect(fetch.mock.calls.some(([url]) => url.includes('/live-readiness'))).toBe(false)
  })
  it('두 AI 판정을 포함한 최대 필요량을 실행 횟수만큼 입력하되 저장하지 않는다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 100, input_tokens: 9000, output_tokens: 3000 },
      allocated: { calls: 0, input_tokens: 0, output_tokens: 0 },
      remaining: { calls: 100, input_tokens: 9000, output_tokens: 3000 } }
    const liveConfig = { ...config, max_model_calls: 6, max_input_tokens: 32768, max_output_tokens: 2000,
      faithfulness_enabled: true, faithfulness_version: '4.3.7', answer_relevancy_enabled: true, answer_relevancy_version: '4.3.7' }
    const dataset = { ...catalog.datasets[0], live_config: liveConfig,
      live_options: [{ live_config: liveConfig, execution_profile: profile }] }
    const fetch = vi.fn(async (url: string, _options?: RequestInit) => {
      if (url.includes('/evaluation-catalog')) return json({ datasets: [dataset] })
      if (url.includes('/evaluations/live-readiness?')) return json({ ...readiness,
        required: { calls: 6, input_tokens: 196608, output_tokens: 12000 } })
      return json({ ...data, as_of: at })
    })
    vi.stubGlobal('fetch', fetch)
    const onSaved = vi.fn()
    mount(onSaved, vi.fn(), data)
    fireEvent.click(screen.getByRole('button', { name: '전체 한도 변경하기' }))
    fireEvent.change(await screen.findByRole('combobox', { name: '평가 자료 선택' }), { target: { value: 'fixed' } })
    fireEvent.change(screen.getByLabelText('평가할 횟수'), { target: { value: '2' } })
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인' }))
    expect(await screen.findByText(/질문마다 답변 생성 1회, 근거 충실도 판정 최대 3회와 질문 관련성 판정 최대 2회/)).toBeTruthy()
    expect(screen.getByText('12회')).toBeTruthy()
    expect(screen.getByText('393,216토큰')).toBeTruthy()
    expect(screen.getByText('24,000토큰')).toBeTruthy()
    expect(fetch.mock.calls.some(([url]) => url.includes('faithfulness_enabled=true'))).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: '최대 가능량으로 입력하고 계속' }))
    expect(screen.getByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '12')
    expect(screen.getByLabelText('AI에 보내는 내용 확보량 (입력 토큰)')).toHaveProperty('value', '393216')
    expect(screen.getByLabelText('AI 답변 확보량 (출력 토큰)')).toHaveProperty('value', '24000')
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
    expect(onSaved).not.toHaveBeenCalled()
  })
  it('호출별 예약이 비활성인 이전 서버에서는 기존 최대 예약량 자동 입력을 유지한다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 100, input_tokens: 9000, output_tokens: 3000 },
      allocated: { calls: 0, input_tokens: 0, output_tokens: 0 },
      remaining: { calls: 100, input_tokens: 9000, output_tokens: 3000 } }
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url.includes('/evaluation-catalog') ? json(catalog)
      : url.includes('/evaluations/live-readiness?') ? json({ ...readiness, incremental_tokens: false }) : json({ ...data, as_of: at })))
    mount(vi.fn(), vi.fn(), data)
    fireEvent.click(screen.getByRole('button', { name: '전체 한도 변경하기' }))
    fireEvent.change(await screen.findByRole('combobox', { name: '평가 자료 선택' }), { target: { value: 'fixed' } })
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인' }))
    expect(await screen.findByLabelText('AI 답변 확보량 (출력 토큰)')).toHaveProperty('value', '50')
    expect(screen.getByLabelText('AI에 보내는 내용 확보량 (입력 토큰)')).toHaveProperty('value', '100')
  })
  it('최대 가능량을 확인해도 토큰 한도를 자동으로 채우지 않는다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 100, input_tokens: 9000, output_tokens: 3000 },
      allocated: { calls: 0, input_tokens: 0, output_tokens: 0 },
      remaining: { calls: 100, input_tokens: 9000, output_tokens: 3000 } }
    setupPlanning(data); mount(vi.fn(), vi.fn(), data)
    fireEvent.click(screen.getByRole('button', { name: '전체 한도 변경하기' }))
    fireEvent.change(await screen.findByRole('combobox', { name: '평가 자료 선택' }), { target: { value: 'fixed' } })
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인' }))
    expect(await screen.findByText('이번 평가의 최대 가능량')).toBeTruthy()
    expect(screen.queryByRole('heading', { name: '2. 얼마나 사용할지 정하기' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '한도 직접 입력' }))
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('value', '9000')
    expect(screen.getByLabelText('AI 답변 허용량 (출력 토큰)')).toHaveProperty('value', '3000')
  })
  it('처음 설정과 기존 설정 변경을 구분해 안내한다', () => {
    const view = render(<BudgetLimitsForm summary={summary} owner={owner} onSaved={vi.fn()} onExpired={vi.fn()} />)
    expect(screen.getByRole('button', { name: '전체 한도 설정하기' })).toBeTruthy()
    view.rerender(<BudgetLimitsForm summary={{ ...summary, state: 'consistent', limits: { calls: 10, input_tokens: null, output_tokens: 100 } }} owner={owner} onSaved={vi.fn()} onExpired={vi.fn()} />)
    expect(screen.getByRole('button', { name: '전체 한도 변경하기' })).toBeTruthy()
  })
  it('최대 가능량 적용을 선택하면 입력 단계로 이동하고 이전 단계로 돌아가도 입력을 보존한다', async () => {
    setupPlanning()
    mount(vi.fn(), vi.fn(), { ...summary, input_state: 'legacy_unknown' })
    await inspectNeeds()
    expect(document.activeElement).toBe(screen.getByRole('heading', { name: '2. 얼마나 사용할지 정하기' }))
    expect(screen.getByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '6')
    expect(screen.getByLabelText('AI 답변 확보량 (출력 토큰)')).toHaveProperty('value', '50')
    expectChange('AI 요청', '미설정', '미설정', '6회', '6회', '저장 시 전체 한도를 새로 설정합니다.')
    expectChange('AI 답변', '미설정', '미설정', '50토큰', '50토큰', '저장 시 전체 한도를 새로 설정합니다.')
    expect(screen.queryByRole('region', { name: 'AI에 보내는 내용 한도 변화' })).toBeNull()
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('value', '')
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('disabled', true)
    expect(screen.getByText(/입력 사용량은 확인할 수 없어 전체 한도를 자동 계산하지 않았습니다/)).toBeTruthy()
    fireEvent.change(screen.getByLabelText('AI 요청 확보 횟수'), { target: { value: '9' } })
    fireEvent.click(screen.getByRole('button', { name: '이전: 필요한 양 확인' }))
    expect(screen.getByRole('combobox', { name: '평가 자료 선택' })).toHaveProperty('value', 'fixed')
    expect(screen.getByText('이번 평가의 최대 가능량')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '최대 가능량으로 입력하고 계속' }))
    expect(screen.getByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '9')
    expect(screen.queryByRole('button', { name: '확인한 한도 저장' })).toBeNull()
  })

  it('이번 평가의 확보량만 입력하고 검토 후 누적 전체 한도를 저장한다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 19, input_tokens: 123447, output_tokens: 7128 },
      allocated: { calls: 18, input_tokens: 28305, output_tokens: 1273 },
      remaining: { calls: 1, input_tokens: 95142, output_tokens: 5855 },
    }
    const fetch = vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith('/evaluation-catalog?managed_only=1')) return json(catalog)
      if (url.includes('/evaluations/live-readiness?')) return json({ ...readiness, required: { calls: 3, input_tokens: 98304, output_tokens: 6000 } })
      if (url.endsWith('/budget')) return json({ ...data, as_of: at })
      if (url.endsWith('/session')) return json(session)
      return json(success(JSON.parse(options!.body as string)))
    })
    vi.stubGlobal('fetch', fetch)
    const { onSaved } = mount(vi.fn(), vi.fn(), data)
    await inspectNeeds()
    expect(screen.getByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '3')
    expect(screen.getByLabelText('AI에 보내는 내용 확보량 (입력 토큰)')).toHaveProperty('value', '98304')
    expect(screen.getByLabelText('AI 답변 확보량 (출력 토큰)')).toHaveProperty('value', '6000')
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(await screen.findByText('호출: 19회 → 21회')).toBeTruthy()
    expect(screen.getByText('입력: 123,447토큰 → 126,609토큰')).toBeTruthy()
    expect(screen.getByText('출력: 7,128토큰 → 7,273토큰')).toBeTruthy()
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: '확인한 한도 저장' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
    const [, options] = fetch.mock.calls.find(([url]) => url.endsWith('/budget/limits'))!
    expect(JSON.parse(options!.body as string)).toMatchObject({ calls: 21, input_tokens: 126609, output_tokens: 7273, expected_revision: data.limits_revision })
  })

  it('기존 한도가 충분하면 변경 없이 저장하지 않는다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 100, input_tokens: 1000, output_tokens: 200 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 80, input_tokens: 800, output_tokens: 100 },
    }
    const fetch = vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith('/evaluation-catalog?managed_only=1')) return json(catalog)
      if (url.includes('/evaluations/live-readiness?')) return json(readiness)
      if (url.endsWith('/budget')) return json({ ...data, as_of: at })
      if (url.endsWith('/session')) return json(session)
      return json(success(JSON.parse(options!.body as string)))
    })
    vi.stubGlobal('fetch', fetch)
    const { onSaved } = mount(vi.fn(), vi.fn(), data)
    await inspectNeeds()
    expect(screen.getByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '6')
    expect(screen.getByLabelText('AI에 보내는 내용 확보량 (입력 토큰)')).toHaveProperty('value', '100')
    expect(screen.getByLabelText('AI 답변 확보량 (출력 토큰)')).toHaveProperty('value', '50')
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect((await screen.findByRole('alert')).textContent).toContain('변경된 한도가 없습니다')
    expect(screen.queryByRole('button', { name: '확인한 한도 저장' })).toBeNull()
    expect(onSaved).not.toHaveBeenCalled()
    expect(fetch.mock.calls.some(([url]) => url.endsWith('/budget/limits'))).toBe(false)
  })

  it('직접 입력한 값이 기존 한도와 같으면 저장을 막고 변경하면 확인할 수 있다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced',
      limits: { calls: 100, input_tokens: 1000, output_tokens: 200 } }
    const fetch = setupPlanning(data)
    const { onSaved } = mount(vi.fn(), vi.fn(), data)
    fireEvent.click(screen.getByRole('button', { name: '전체 한도 변경하기' }))
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인 없이 직접 입력' }))
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(screen.getByRole('alert').textContent).toContain('변경된 한도가 없습니다')
    expect(screen.queryByRole('button', { name: '확인한 한도 저장' })).toBeNull()
    expect(onSaved).not.toHaveBeenCalled()
    expect(fetch.mock.calls.some(([url]) => url.endsWith('/budget/limits'))).toBe(false)
    fireEvent.change(screen.getByLabelText('AI 요청 허용 횟수'), { target: { value: '101' } })
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(await screen.findByRole('button', { name: '확인한 한도 저장' })).toBeTruthy()
  })

  it.each(['검토 전', '저장 전'])('필요량 확인 후 %s에 다른 평가가 사용하면 오래된 총한도 저장을 막는다', async (when) => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 21, input_tokens: 1000, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: 800, output_tokens: 20 },
    }
    let checks = 0
    const fetch = vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith('/evaluation-catalog?managed_only=1')) return json(catalog)
      if (url.includes('/evaluations/live-readiness?')) return json(readiness)
      if (url.endsWith('/budget')) {
        checks += 1
        const changed = when === '검토 전' || checks > 1
        return json({ ...data, allocated: changed ? { calls: 21, input_tokens: 201, output_tokens: 101 } : data.allocated, as_of: at })
      }
      if (url.endsWith('/session')) return json(session)
      return json(success(JSON.parse(options!.body as string)))
    })
    vi.stubGlobal('fetch', fetch)
    const { onSaved } = mount(vi.fn(), vi.fn(), data)
    await inspectNeeds()
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    if (when === '저장 전') {
      fireEvent.click(await screen.findByRole('button', { name: '확인한 한도 저장' }))
    }
    expect((await screen.findByRole('alert')).textContent).toContain('예산 사용량이나 한도가 바뀌었습니다')
    expect(onSaved).not.toHaveBeenCalled()
    expect(fetch.mock.calls.some(([url, options]) => url.endsWith('/budget/limits') && options?.method === 'POST')).toBe(false)
  })

  it('확보량에 기존 사용량을 더해 안전한 정수 범위를 벗어나면 저장하지 않는다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 21, input_tokens: 1000, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: 800, output_tokens: 20 },
    }
    const fetch = setupPlanning(data)
    mount(vi.fn(), vi.fn(), data)
    await inspectNeeds()
    fireEvent.change(screen.getByLabelText('AI 요청 확보 횟수'), { target: { value: String(Number.MAX_SAFE_INTEGER) } })
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect((await screen.findByRole('alert')).textContent).toContain('안전한 숫자 범위')
    expect(screen.queryByRole('button', { name: '확인한 한도 저장' })).toBeNull()
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
  })

  it('자동 계산 후 저장 응답 유실은 확인된 동일 요청으로 재시도한다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 21, input_tokens: 1000, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: 800, output_tokens: 20 },
    }
    const writes: BudgetLimitsInput[] = []
    const fetch = vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith('/evaluation-catalog?managed_only=1')) return json(catalog)
      if (url.includes('/evaluations/live-readiness?')) return json(readiness)
      if (url.endsWith('/budget')) return json({ ...data, as_of: at })
      if (url.endsWith('/session')) return json(session)
      const body = JSON.parse(options!.body as string) as BudgetLimitsInput
      writes.push(body)
      if (writes.length === 1) throw new TypeError('응답 유실')
      return json(success(body))
    })
    vi.stubGlobal('fetch', fetch)
    const { onSaved } = mount(vi.fn(), vi.fn(), data)
    await inspectNeeds()
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    fireEvent.click(await screen.findByRole('button', { name: '확인한 한도 저장' }))
    await screen.findByRole('alert')
    expect(onSaved).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '확인한 한도 저장' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
    expect(writes).toHaveLength(2)
    expect(writes[1]).toEqual(writes[0])
    expect(writes[0]).toMatchObject({ calls: 26, input_tokens: 1000, output_tokens: 150 })
    expect(fetch.mock.calls.filter(([url]) => url.endsWith('/budget'))).toHaveLength(2)
  })

  it('입력 사용량 미확인 시 입력 한도는 null로 보존하고 호출·답변만 합산한다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'legacy_unknown',
      limits: { calls: 21, input_tokens: null, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: null, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: null, output_tokens: 20 },
    }
    const fetch = vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith('/evaluation-catalog?managed_only=1')) return json(catalog)
      if (url.includes('/evaluations/live-readiness?')) return json(readiness)
      if (url.endsWith('/budget')) return json({ ...data, as_of: at })
      if (url.endsWith('/session')) return json(session)
      return json(success(JSON.parse(options!.body as string)))
    })
    vi.stubGlobal('fetch', fetch)
    const { onSaved } = mount(vi.fn(), vi.fn(), data)
    await inspectNeeds()
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('disabled', true)
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(await screen.findByText('입력: 미설정 → 미설정')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '확인한 한도 저장' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
    const [, options] = fetch.mock.calls.find(([url]) => url.endsWith('/budget/limits'))!
    expect(JSON.parse(options!.body as string)).toMatchObject({ calls: 26, input_tokens: null, output_tokens: 150 })
  })

  it('계산을 지우면 선택과 제안을 없애고 실제 저장된 한도는 유지한다', async () => {
    const fetch = setupPlanning()
    const { onSaved } = mount(vi.fn(), vi.fn(), { ...summary, state: 'consistent', input_state: 'enforced',
      limits: { calls: 21, input_tokens: 1000, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: 800, output_tokens: 20 }, legacy_live_run_count: 0,
    })
    await inspectNeeds()
    expect(screen.getByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '6')
    fireEvent.click(screen.getByRole('button', { name: '계산 지우기' }))
    const dataset = await screen.findByRole('combobox', { name: '평가 자료 선택' })
    expect(dataset).toHaveProperty('value', '')
    expect(screen.queryByText('이번 평가의 최대 가능량')).toBeNull()
    expect(screen.queryByText(/선택한 평가 최대/)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인 없이 직접 입력' }))
    expect(screen.getByLabelText('AI 요청 허용 횟수')).toHaveProperty('value', '21')
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('value', '1000')
    expect(screen.getByLabelText('AI 답변 허용량 (출력 토큰)')).toHaveProperty('value', '120')
    expect(onSaved).not.toHaveBeenCalled()
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
  })

  it('기존 사용량과 새 평가 최대량으로 계산한 전체 한도를 항목별로 설명하고 지운다', async () => {
    const fetch = vi.fn(async (url: string, _options?: RequestInit) => url.includes('/evaluation-catalog') ? json(catalog)
      : json({ ...readiness, required: { calls: 3, input_tokens: 98304, output_tokens: 6000 } }))
    vi.stubGlobal('fetch', fetch)
    mount(vi.fn(), vi.fn(), { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 19, input_tokens: 123447, output_tokens: 7128 },
      allocated: { calls: 18, input_tokens: 28305, output_tokens: 1273 },
      remaining: { calls: 1, input_tokens: 95142, output_tokens: 5855 },
      breakdown: { settled_calls: 12, legacy_calls: 6, confirmed_input_tokens: 17757, legacy_input_tokens: 10548,
        confirmed_output_tokens: 761, legacy_output_tokens: 512, unknown_calls: 0, unknown_input_tokens: 0, unknown_output_tokens: 0,
        unapproved_calls: 0, unapproved_input_tokens: 0, unapproved_output_tokens: 0, pending_release_input_tokens: 0,
        pending_release_output_tokens: 0, unbounded_input_calls: 0, unbounded_input_reservations: 0,
        allocated_calls: 18, allocated_input_tokens: 28305, allocated_output_tokens: 1273 },
    })
    await inspectNeeds()
    const calls = expectChange('AI 요청', '19회', '1회', '21회', '3회', '저장 시 전체 한도 2회 증가')
    const output = expectChange('AI 답변', '7,128토큰', '5,855토큰', '7,273토큰', '6,000토큰', '저장 시 전체 한도 145토큰 증가')
    const input = expectChange('AI에 보내는 내용', '123,447토큰', '95,142토큰', '126,609토큰', '98,304토큰', '저장 시 전체 한도 3,162토큰 증가')
    for (const section of [calls, output, input]) fireEvent.click(section.getByText('현재 사용량 상세'))
    expect(calls.getByText(/확인된 사용 18회 · 미확인 0회 · 예약·반환 대기 0회/)).toBeTruthy()
    expect(output.getByText(/확인된 사용 1,273토큰 · 미확인 0토큰 · 예약·반환 대기 0토큰/)).toBeTruthy()
    expect(input.getByText(/확인된 사용 28,305토큰 · 미확인 0토큰 · 예약·반환 대기 0토큰/)).toBeTruthy()
    fireEvent.change(screen.getByLabelText('AI 요청 확보 횟수'), { target: { value: '5' } })
    expectChange('AI 요청', '19회', '1회', '23회', '5회', '저장 시 전체 한도 4회 증가')
    fireEvent.change(screen.getByLabelText('AI 요청 확보 횟수'), { target: { value: '3' } })
    expect(screen.getByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '3')
    expect(screen.getByLabelText('AI 답변 확보량 (출력 토큰)')).toHaveProperty('value', '6000')
    expect(screen.getByLabelText('AI에 보내는 내용 확보량 (입력 토큰)')).toHaveProperty('value', '98304')
    fireEvent.click(screen.getByRole('button', { name: '계산 지우기' }))
    expect(screen.queryByRole('region', { name: 'AI 요청 한도 변화' })).toBeNull()
    expect((await screen.findByRole('combobox', { name: '평가 자료 선택' }))).toHaveProperty('value', '')
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인 없이 직접 입력' }))
    expect(screen.getByLabelText('AI 요청 허용 횟수')).toHaveProperty('value', '19')
    expect(screen.getByLabelText('AI 답변 허용량 (출력 토큰)')).toHaveProperty('value', '7128')
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('value', '123447')
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
  })


  it('미확인 호출과 열린 예약 및 반환 대기를 확정 사용량과 구분한다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 50, input_tokens: 2000, output_tokens: 2000 },
      allocated: { calls: 21, input_tokens: 445, output_tokens: 580 },
      remaining: { calls: 29, input_tokens: 1555, output_tokens: 1420 },
      breakdown: { settled_calls: 10, legacy_calls: 6, confirmed_input_tokens: 120, legacy_input_tokens: 20,
        confirmed_output_tokens: 50, legacy_output_tokens: 20, unknown_calls: 2, unknown_input_tokens: 100, unknown_output_tokens: 200,
        unapproved_calls: 3, unapproved_input_tokens: 200, unapproved_output_tokens: 300, pending_release_input_tokens: 5,
        pending_release_output_tokens: 10, unbounded_input_calls: 0, unbounded_input_reservations: 0,
        allocated_calls: 21, allocated_input_tokens: 445, allocated_output_tokens: 580 },
    }
    const fetch = setupPlanning(data)
    mount(vi.fn(), vi.fn(), data)
    await inspectNeeds()
    const calls = expectChange('AI 요청', '50회', '29회', '50회', '29회', '저장 시 전체 한도 유지')
    const input = expectChange('AI에 보내는 내용', '2,000토큰', '1,555토큰', '2,000토큰', '1,555토큰', '저장 시 전체 한도 유지')
    const output = expectChange('AI 답변', '2,000토큰', '1,420토큰', '2,000토큰', '1,420토큰', '저장 시 전체 한도 유지')
    for (const section of [calls, input, output]) fireEvent.click(section.getByText('현재 사용량 상세'))
    expect(calls.getByText(/확인된 사용 16회 · 미확인 2회 · 예약·반환 대기 3회/)).toBeTruthy()
    expect(input.getByText(/확인된 사용 140토큰 · 미확인 100토큰 · 예약·반환 대기 205토큰/)).toBeTruthy()
    expect(output.getByText(/확인된 사용 70토큰 · 미확인 200토큰 · 예약·반환 대기 310토큰/)).toBeTruthy()
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
  })

  it('분리 내역이 없거나 합계와 일치하지 않으면 예약을 0으로 추정하지 않는다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 50, input_tokens: 2000, output_tokens: 2000 },
      allocated: { calls: 21, input_tokens: 445, output_tokens: 580 },
      remaining: { calls: 29, input_tokens: 1555, output_tokens: 1420 },
      breakdown: { settled_calls: 10, confirmed_input_tokens: 140, confirmed_output_tokens: 70,
        unknown_calls: 2, unknown_input_tokens: 100, unknown_output_tokens: 200,
        unapproved_calls: 3, unapproved_input_tokens: 200, unapproved_output_tokens: 300,
        pending_release_input_tokens: 5, pending_release_output_tokens: 10, unbounded_input_calls: 1, unbounded_input_reservations: 0,
        allocated_calls: 21, allocated_input_tokens: 445, allocated_output_tokens: 580 },
    }
    setupPlanning(data)
    mount(vi.fn(), vi.fn(), data)
    await inspectNeeds()
    expect(screen.getByText(/사용·예약 합계 21회 · 상세 내역 확인 불가/)).toBeTruthy()
    expect(screen.getByText(/사용·예약 합계 445토큰 · 상세 내역 확인 불가/)).toBeTruthy()
    expect(screen.queryByText(/예약·반환 대기 0회/)).toBeNull()
    expect(screen.queryByText(/예약·반환 대기 0토큰/)).toBeNull()
  })

  it('기존 한도가 필요한 총량보다 크면 합계와 실제 제안값을 구분한다', async () => {
    setupPlanning()
    mount(vi.fn(), vi.fn(), { ...summary, state: 'consistent', input_state: 'enforced', legacy_live_run_count: 0,
      limits: { calls: 100, input_tokens: 1000, output_tokens: 200 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 80, input_tokens: 800, output_tokens: 100 },
    })
    await inspectNeeds()
    expectChange('AI 요청', '100회', '80회', '100회', '80회', '저장 시 전체 한도 유지')
    expectChange('AI에 보내는 내용', '1,000토큰', '800토큰', '1,000토큰', '800토큰', '저장 시 전체 한도 유지')
    expectChange('AI 답변', '200토큰', '100토큰', '200토큰', '100토큰', '저장 시 전체 한도 유지')
  })

  it('입력 사용량을 알 수 없으면 0으로 간주한 계산식을 표시하지 않는다', async () => {
    setupPlanning()
    mount(vi.fn(), vi.fn(), { ...summary, state: 'consistent', input_state: 'legacy_unknown',
      limits: { calls: 21, input_tokens: null, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: null, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: null, output_tokens: 20 },
    })
    await inspectNeeds()
    expect(screen.getByText(/이번 평가 입력 최대 가능량 100토큰 · 한도를 직접 입력해 주세요/)).toBeTruthy()
    expect(screen.queryByText(/반영된 사용·예약 0토큰 \+ 이번 평가 최대 100토큰/)).toBeNull()
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('value', '')
  })

  it('평가 횟수를 선택하면 최대 필요량을 배수로 입력하고 저장하지 않는다', async () => {
    const fetch = setupPlanning()
    mount(vi.fn(), vi.fn(), { ...summary, input_state: 'legacy_unknown' })
    fireEvent.click(screen.getByRole('button', { name: '전체 한도 설정하기' }))
    fireEvent.change(await screen.findByRole('combobox', { name: '평가 자료 선택' }), { target: { value: 'fixed' } })
    fireEvent.change(screen.getByLabelText('평가할 횟수'), { target: { value: '3' } })
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인' }))
    fireEvent.click(await screen.findByRole('button', { name: '최대 가능량으로 입력하고 계속' }))
    expect(await screen.findByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '18')
    expect(screen.getByLabelText('AI 답변 확보량 (출력 토큰)')).toHaveProperty('value', '150')
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('value', '')
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
  })

  it.each(['0', '-1', '1.5', '1001'])('잘못된 평가 횟수 %s는 확인할 수 없다', async (value) => {
    const fetch = setupPlanning()
    mount()
    fireEvent.click(screen.getByRole('button', { name: '전체 한도 설정하기' }))
    fireEvent.change(await screen.findByRole('combobox', { name: '평가 자료 선택' }), { target: { value: 'fixed' } })
    fireEvent.change(screen.getByLabelText('평가할 횟수'), { target: { value } })
    expect(screen.getByRole('button', { name: '필요량 확인' })).toHaveProperty('disabled', true)
    expect(screen.getByRole('alert').textContent).toContain('1~1,000')
    expect(fetch.mock.calls).toHaveLength(1)
  })

  it('필요량 조회 중 평가 횟수를 바꾸면 오래된 결과를 적용하지 않는다', async () => {
    let resolve!: (response: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    const fetch = vi.fn(async (url: string) => url.includes('/evaluation-catalog') ? json(catalog) : pending)
    vi.stubGlobal('fetch', fetch)
    mount(vi.fn(), vi.fn(), { ...summary, input_state: 'legacy_unknown' })
    fireEvent.click(screen.getByRole('button', { name: '전체 한도 설정하기' }))
    fireEvent.change(await screen.findByRole('combobox', { name: '평가 자료 선택' }), { target: { value: 'fixed' } })
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인' }))
    fireEvent.change(screen.getByLabelText('평가할 횟수'), { target: { value: '2' } })
    await act(async () => { resolve(json(readiness)); await pending })
    expect(screen.queryByRole('heading', { name: '2. 얼마나 사용할지 정하기' })).toBeNull()
    expect(screen.queryByText('이번 평가의 최대 가능량')).toBeNull()
    expect(fetch.mock.calls).toHaveLength(2)
  })

  it('사유를 입력하지 않아도 검토 후 자동 생성 사유를 명시해 저장한다', async () => {
    const fetch = vi.fn(async (url: string, options?: RequestInit) => json(url.endsWith('/evaluation-catalog?managed_only=1') ? catalog : url.endsWith('/session') ? session : success(JSON.parse(options!.body as string))))
    vi.stubGlobal('fetch', fetch)
    const { onSaved } = mount()
    fireEvent.click(screen.getByRole('button', { name: '전체 한도 설정하기' }))
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인 없이 직접 입력' }))
    fireEvent.change(screen.getByLabelText('AI 요청 허용 횟수'), { target: { value: '7' } })
    fireEvent.change(screen.getByLabelText('AI 답변 허용량 (출력 토큰)'), { target: { value: '776' } })
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(screen.getByText('변경 이유: 별도 입력 없음')).toBeTruthy()
    expect(screen.getByText(/저장해도 평가가 실행되지는 않으며/)).toBeTruthy()
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: '확인한 한도 저장' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
    const [, options] = fetch.mock.calls.find(([url]) => url.endsWith('/budget/limits'))!
    expect(JSON.parse(options!.body as string).reason).toBe('자동 생성: AI 평가 사용량 한도 설정')
  })

  it('평가 자료가 없으면 등록 화면으로 이동할 수 있고 설정을 저장하지 않는다', async () => {
    const fetch = vi.fn(async () => json({ datasets: [] }))
    vi.stubGlobal('fetch', fetch)
    mount()
    fireEvent.click(screen.getByRole('button', { name: /전체 한도 (설정|변경)하기/ }))
    expect((await screen.findByRole('link', { name: '평가 자료 등록하러 가기' })).getAttribute('href')).toBe('/ops/datasets')
    expect(fetch.mock.calls).toHaveLength(1)
  })

  it('과거 입력 사용량을 모르면 기록을 확인하도록 안내하고 입력을 막는다', () => {
    setupPlanning()
    mount(vi.fn(), vi.fn(), { ...summary, input_state: 'legacy_unknown' })
    fireEvent.click(screen.getByRole('button', { name: /전체 한도 (설정|변경)하기/ }))
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인 없이 직접 입력' }))
    expect(screen.getByRole('link', { name: '이전 평가 기록 확인하기' }).getAttribute('href')).toBe('#budget-unaccounted')
    expect(screen.getByText(/이전 평가의 사용량을 확인하기 전에는 입력 한도를 설정할 수 없습니다/)).toBeTruthy()
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('value', '')
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('disabled', true)
    fireEvent.click(screen.getByLabelText('입력 한도 도움말'))
    expect(screen.getByText(/비워 둔 채 저장할 수 있지만, 새 평가를 실행하려면 입력 한도를 설정해야 합니다/)).toBeTruthy()
    expect(screen.getByText(/설정 후에는 해제할 수 없으며, 0을 입력하면 사용할 수 없습니다/)).toBeTruthy()
  })

  it('확인할 기록이 없으면 이동할 수 없는 링크 대신 관리자 확인을 안내한다', () => {
    setupPlanning()
    mount(vi.fn(), vi.fn(), { ...summary, input_state: 'legacy_unknown', legacy_live_run_count: 0 })
    fireEvent.click(screen.getByRole('button', { name: /전체 한도 (설정|변경)하기/ }))
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인 없이 직접 입력' }))
    expect(screen.queryByRole('link', { name: '이전 평가 기록 확인하기' })).toBeNull()
    expect(screen.getByText(/관리자에게 사용 기록 확인을 요청해 주세요/)).toBeTruthy()
  })

  it('첫 설정은 1회 제안값과 과거 사용량 미포함을 알리고 입력 한도는 비운다', async () => {
    const fetch = setupPlanning()
    mount(vi.fn(), vi.fn(), { ...summary, input_state: 'legacy_unknown' })
    await inspectNeeds()
    expect(screen.getByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '6')
    expect(screen.getByLabelText('AI 답변 확보량 (출력 토큰)')).toHaveProperty('value', '50')
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('value', '')
    expect(screen.getByText(/입력 사용량은 확인할 수 없어 전체 한도를 자동 계산하지 않았습니다/)).toBeTruthy()
    expect(fetch.mock.calls).toHaveLength(2)
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
    expect(screen.queryByRole('button', { name: '확인한 한도 저장' })).toBeNull()
  })

  it('필요량을 확인해도 자동 저장하지 않고 사용자가 적용할 때 기존 한도를 낮추지 않는다', async () => {
    const fetch = setupPlanning()
    mount(vi.fn(), vi.fn(), { ...summary, state: 'consistent', input_state: 'enforced',
      limits: { calls: 21, input_tokens: 1000, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: 800, output_tokens: 20 }, legacy_live_run_count: 0,
    })
    await inspectNeeds()
    expect(screen.getByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '6')
    expect(screen.getByLabelText('AI에 보내는 내용 확보량 (입력 토큰)')).toHaveProperty('value', '100')
    expect(screen.getByLabelText('AI 답변 확보량 (출력 토큰)')).toHaveProperty('value', '50')
    fireEvent.change(screen.getByLabelText('AI에 보내는 내용 확보량 (입력 토큰)'), { target: { value: '1400' } })
    fireEvent.click(screen.getByRole('button', { name: '이전: 필요한 양 확인' }))
    fireEvent.click(screen.getByRole('button', { name: '최대 가능량으로 입력하고 계속' }))
    expect(screen.getByLabelText('AI에 보내는 내용 확보량 (입력 토큰)')).toHaveProperty('value', '1400')
    expect(fetch.mock.calls).toHaveLength(2)
    expect(screen.queryByRole('button', { name: '확인한 한도 저장' })).toBeNull()
  })

  it('변경 확인 후 입력 수정으로 돌아가도 자료와 무료 점검 결과가 유지된다', async () => {
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced',
      limits: { calls: 21, input_tokens: 1000, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: 800, output_tokens: 20 }, legacy_live_run_count: 0,
    }
    const fetch = setupPlanning(data)
    const { onSaved } = mount(vi.fn(), vi.fn(), data)
    await inspectNeeds()
    fireEvent.change(screen.getByLabelText('한도 변경 사유'), { target: { value: '평가 준비' } })
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(await screen.findByRole('button', { name: '확인한 한도 저장' })).toBeTruthy()
    expect(onSaved).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '입력 수정' }))
    fireEvent.click(screen.getByRole('button', { name: '이전: 필요한 양 확인' }))
    expect(screen.getByRole('combobox', { name: '평가 자료 선택' })).toHaveProperty('value', 'fixed')
    expect(screen.getByRole('combobox', { name: '평가 모델 선택' })).toHaveProperty('value', 'test-model')
    expect(screen.getByText('이번 평가의 최대 가능량')).toBeTruthy()
    expect(fetch.mock.calls).toHaveLength(3)
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
  })

  it('0으로 입력한 한도는 미설정과 구분하여 저장 전에 확인한다', () => {
    const fetch = setupPlanning()
    const { onSaved } = mount()
    fill()
    fireEvent.change(screen.getByLabelText('AI 요청 허용 횟수'), { target: { value: '0' } })
    fireEvent.change(screen.getByLabelText('AI 답변 허용량 (출력 토큰)'), { target: { value: '0' } })
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(screen.getByText('호출: 미설정 → 0회')).toBeTruthy()
    expect(screen.getByText('출력: 미설정 → 0토큰')).toBeTruthy()
    expect(screen.getByText('입력: 미설정 → 미설정')).toBeTruthy()
    expect(onSaved).not.toHaveBeenCalled()
    expect(fetch.mock.calls.every(([url, options]) => url.endsWith('/evaluation-catalog?managed_only=1') && (!options?.method || options.method === 'GET'))).toBe(true)
  })

  it('과거 입력 사용량을 모르면 호출·출력만 계산하고 입력은 비운다', async () => {
    const fetch = setupPlanning()
    mount(vi.fn(), vi.fn(), { ...summary, state: 'consistent', input_state: 'legacy_unknown',
      limits: { calls: 21, input_tokens: null, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: null, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: null, output_tokens: 20 },
    })
    await inspectNeeds()
    expect(screen.getByLabelText('AI 요청 확보 횟수')).toHaveProperty('value', '6')
    expect(screen.getByLabelText('AI 답변 확보량 (출력 토큰)')).toHaveProperty('value', '50')
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('value', '')
    expect(screen.getByLabelText('AI에 보내는 내용 허용량 (입력 토큰)')).toHaveProperty('disabled', true)
    expect(fetch.mock.calls).toHaveLength(2)
  })

  it('필요량 응답을 기다리는 동안 한도가 바뀌면 자동 입력하지 않는다', async () => {
    let resolve!: (response: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    const fetch = vi.fn(async (url: string) => url.includes('/evaluation-catalog') ? json(catalog) : pending)
    vi.stubGlobal('fetch', fetch)
    const onSaved = vi.fn(), onExpired = vi.fn()
    const data: BudgetSummary = { ...summary, state: 'consistent', input_state: 'enforced',
      limits: { calls: 21, input_tokens: 1000, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: 800, output_tokens: 20 }, legacy_live_run_count: 0,
    }
    const view = render(<BudgetLimitsForm summary={data} owner={owner} onSaved={onSaved} onExpired={onExpired} />)
    fireEvent.click(screen.getByRole('button', { name: '전체 한도 변경하기' }))
    fireEvent.change(await screen.findByRole('combobox', { name: '평가 자료 선택' }), { target: { value: 'fixed' } })
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인' }))
    view.rerender(<BudgetLimitsForm summary={{ ...data, limits_revision: 'd'.repeat(64) }} owner={owner} onSaved={onSaved} onExpired={onExpired} />)
    await act(async () => { resolve(json(readiness)); await pending })
    expect(screen.queryByRole('button', { name: '최대 가능량으로 입력하고 계속' })).toBeNull()
    expect(screen.getByRole('alert').textContent).toContain('한도 설정이 변경되었습니다')
    expect(screen.queryByRole('heading', { name: '2. 얼마나 사용할지 정하기' })).toBeNull()
    expect(onSaved).not.toHaveBeenCalled()
    expect(fetch.mock.calls).toHaveLength(2)
  })

  it('필요량 확인 중 자료를 바꾸면 이전 응답을 입력에 사용하지 않는다', async () => {
    let resolve!: (response: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    const fetch = vi.fn(async (url: string) => url.includes('/evaluation-catalog') ? json(catalog) : pending)
    vi.stubGlobal('fetch', fetch)
    mount(vi.fn(), vi.fn(), { ...summary, state: 'consistent', input_state: 'enforced',
      limits: { calls: 21, input_tokens: 1000, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: 800, output_tokens: 20 }, legacy_live_run_count: 0,
    })
    fireEvent.click(screen.getByRole('button', { name: /전체 한도 (설정|변경)하기/ }))
    const select = await screen.findByRole('combobox', { name: '평가 자료 선택' })
    fireEvent.change(select, { target: { value: 'fixed' } })
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인' }))
    fireEvent.change(select, { target: { value: '' } })
    await act(async () => { resolve(json(readiness)); await pending })
    expect(screen.queryByRole('button', { name: '최대 가능량으로 입력하고 계속' })).toBeNull()
    expect(screen.getByLabelText('AI 요청 허용 횟수')).toHaveProperty('value', '21')
    expect(fetch.mock.calls).toHaveLength(2)
  })

  it.each([
    ['AI 요청 확보 횟수', '-1'], ['AI에 보내는 내용 확보량 (입력 토큰)', '1.5'], ['AI 답변 확보량 (출력 토큰)', '9007199254740992'],
  ])('%s에 잘못 입력한 값 %s가 있으면 어떤 항목도 자동 변경하지 않는다', async (label, invalid) => {
    const fetch = setupPlanning()
    mount(vi.fn(), vi.fn(), { ...summary, state: 'consistent', input_state: 'enforced',
      limits: { calls: 21, input_tokens: 1000, output_tokens: 120 },
      allocated: { calls: 20, input_tokens: 200, output_tokens: 100 },
      remaining: { calls: 1, input_tokens: 800, output_tokens: 20 }, legacy_live_run_count: 0,
    })
    await inspectNeeds()
    fireEvent.change(screen.getByLabelText(label), { target: { value: invalid } })
    const labels = ['AI 요청 확보 횟수', 'AI에 보내는 내용 확보량 (입력 토큰)', 'AI 답변 확보량 (출력 토큰)']
    const before = labels.map((name) => (screen.getByLabelText(name) as HTMLInputElement).value)
    fireEvent.click(screen.getByRole('button', { name: '이전: 필요한 양 확인' }))
    fireEvent.click(screen.getByRole('button', { name: '최대 가능량으로 입력하고 계속' }))
    expect(labels.map((name) => (screen.getByLabelText(name) as HTMLInputElement).value)).toEqual(before)
    expect(screen.getByRole('alert').textContent).toContain('0 이상의 안전한 정수')
    expect(fetch.mock.calls).toHaveLength(2)
  })

  it('설명은 각 입력에 연결하고 설정 화면을 열거나 값을 입력해도 한도를 저장하지 않는다', () => {
    const fetch = vi.fn(async (_url: string, _options?: RequestInit) => json(catalog)); vi.stubGlobal('fetch', fetch)
    const { onSaved } = mount()
    fireEvent.click(screen.getByRole('button', { name: /전체 한도 (설정|변경)하기/ }))
    fireEvent.click(screen.getByRole('button', { name: '필요량 확인 없이 직접 입력' }))
    expect(screen.getByText(/현재 20회 할당 \+ 추가 6회 예약 = 호출 한도 26회/)).toBeTruthy()
    expect(screen.getByRole('textbox', { name: 'AI 요청 허용 횟수', description: /API 호출의 총횟수/ })).toHaveProperty('value', '')
    expect(screen.getByRole('textbox', { name: 'AI 답변 허용량 (출력 토큰)', description: /호출 전에 남은 한도를 확인/ })).toHaveProperty('value', '')
    expect(screen.getByRole('textbox', { name: 'AI에 보내는 내용 허용량 (입력 토큰)', description: /새 평가를 실행하려면 설정해야 합니다.*설정 후에는 해제할 수 없습니다.*숫자 0/ })).toHaveProperty('value', '')
    expect(screen.getByText('변경 이유 직접 적기 (선택)')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('AI 요청 허용 횟수'), { target: { value: '26' } })
    fireEvent.click(screen.getByRole('button', { name: '닫기' }))
    expect(fetch.mock.calls.every(([url, options]) => url.endsWith('/evaluation-catalog?managed_only=1') && (!options?.method || options.method === 'GET'))).toBe(true)
    expect(onSaved).not.toHaveBeenCalled()
  })

  it('한도를 검토한 뒤 다시 수정해도 입력값을 유지하고 저장 전까지 요청하지 않는다', () => {
    const fetch = vi.fn(async (_url: string, _options?: RequestInit) => json(catalog)); vi.stubGlobal('fetch', fetch)
    const { onSaved } = mount()
    fill()
    expect(screen.queryByRole('button', { name: /전체 한도 (설정|변경)하기/ })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(screen.getByText('호출: 미설정 → 7회')).toBeTruthy()
    expect(screen.getByText('변경 이유: 검토한 과거 사용량 한도')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '입력 수정' }))
    expect(screen.getByLabelText('AI 요청 허용 횟수')).toHaveProperty('value', '7')
    expect(screen.getByLabelText('AI 답변 허용량 (출력 토큰)')).toHaveProperty('value', '776')
    expect(screen.getByLabelText('한도 변경 사유')).toHaveProperty('value', ' 검토한 과거 사용량 한도 ')
    expect(fetch.mock.calls.every(([url, options]) => url.endsWith('/evaluation-catalog?managed_only=1') && (!options?.method || options.method === 'GET'))).toBe(true)
    expect(onSaved).not.toHaveBeenCalled()
  })

  it('기본 문구와 같은 이유를 직접 적은 경우 확인 화면에 입력한 이유를 보여준다', () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(catalog)))
    mount()
    fill()
    fireEvent.change(screen.getByLabelText('한도 변경 사유'), { target: { value: '자동 생성: AI 평가 사용량 한도 설정' } })
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(screen.getByText('변경 이유: 자동 생성: AI 평가 사용량 한도 설정')).toBeTruthy()
  })

  it('변경 내용을 확인한 후에만 세션·CSRF와 한도 버전을 보내고 입력 미설정은 null로 보낸다', async () => {
    const fetch = vi.fn(async (url: string, options?: RequestInit) => json(url.endsWith('/evaluation-catalog?managed_only=1') ? catalog : url.endsWith('/session') ? session : success(JSON.parse(options!.body as string))))
    vi.stubGlobal('fetch', fetch)
    const { onSaved } = mount()
    fill()
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(fetch.mock.calls.every(([url, options]) => url.endsWith('/evaluation-catalog?managed_only=1') && (!options?.method || options.method === 'GET'))).toBe(true)
    expect(screen.getByText('호출: 미설정 → 7회')).toBeTruthy()
    expect(screen.getByText('입력: 미설정 → 미설정')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '확인한 한도 저장' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
    const [url, options] = fetch.mock.calls.find(([value]) => value.endsWith('/budget/limits'))!
    expect(url).toBe('/api/v1/ops/budget/limits')
    expect(options).toMatchObject({ method: 'POST', headers: { 'X-CSRFToken': 'csrf-test' } })
    expect(JSON.parse(options!.body as string)).toMatchObject({ calls: 7, output_tokens: 776, input_tokens: null, expected_revision: summary.limits_revision, reason: '검토한 과거 사용량 한도' })
  })

  it('응답 유실 후 재시도는 같은 요청 ID와 조회 버전을 유지한다', async () => {
    const writes: BudgetLimitsInput[] = []
    vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith('/evaluation-catalog?managed_only=1')) return json(catalog)
      if (url.endsWith('/session')) return json(session)
      const data = JSON.parse(options!.body as string) as BudgetLimitsInput
      writes.push(data)
      if (writes.length === 1) throw new TypeError('응답 유실')
      return json(success(data))
    }))
    const { onSaved } = mount()
    fill(); fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    fireEvent.click(screen.getByRole('button', { name: '확인한 한도 저장' }))
    await screen.findByRole('alert')
    expect(onSaved).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: '입력 수정' })).toHaveProperty('disabled', true)
    fireEvent.click(screen.getByRole('button', { name: '확인한 한도 저장' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
    expect(writes).toHaveLength(2)
    expect(writes[1]).toEqual(writes[0])
  })

  it('다른 관리자가 먼저 수정한 한도는 자동으로 덮어쓰지 않고 재검토를 안내한다', async () => {
    const fetch = vi.fn(async (url: string) => url.endsWith('/evaluation-catalog?managed_only=1') ? json(catalog) : url.endsWith('/session') ? json(session) : json({ code: 'BUDGET_CHANGE_CONFLICT', detail: '최신 한도를 조회하고 다시 검토하세요.' }, 409))
    vi.stubGlobal('fetch', fetch)
    const { onSaved } = mount()
    fill(); fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    fireEvent.click(screen.getByRole('button', { name: '확인한 한도 저장' }))
    expect((await screen.findByRole('alert')).textContent).toContain('최신 한도를 조회하고 다시 검토하세요.')
    expect(onSaved).not.toHaveBeenCalled()
    expect(fetch).toHaveBeenCalledTimes(3)
  })

  it.each([null, { id: 'core:82', username: '다른 관리자' }])('검토 도중 세션 소유자가 변경되면 저장하지 않는다: %j', async (user) => {
    const fetch = vi.fn(async (url: string) => url.endsWith('/evaluation-catalog?managed_only=1') ? json(catalog) : json({ ...session, user }))
    vi.stubGlobal('fetch', fetch)
    const { onSaved, onExpired } = mount()
    fill(); fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    fireEvent.click(screen.getByRole('button', { name: '확인한 한도 저장' }))
    await waitFor(() => expect(onExpired).toHaveBeenCalledTimes(1))
    expect(onSaved).not.toHaveBeenCalled()
    expect(fetch.mock.calls.map(([url]) => url)).toEqual(['/api/v1/ops/evaluation-catalog?managed_only=1', '/api/v1/ops/session'])
  })

  it.each(['-1', '1.2', '9007199254740992'])('잘못된 정수 한도 %s는 저장 확인으로 진행하지 않는다', (calls) => {
    mount(); fill()
    fireEvent.change(screen.getByLabelText('AI 요청 허용 횟수'), { target: { value: calls } })
    fireEvent.click(screen.getByRole('button', { name: '입력 내용 확인' }))
    expect(screen.getByRole('alert')).toBeTruthy()
    expect(screen.queryByRole('button', { name: '확인한 한도 저장' })).toBeNull()
  })

  it('한도 버전이 없는 구형 서버와 불일치 장부에서는 수정할 수 없다', () => {
    const { unmount } = render(<BudgetLimitsForm summary={{ ...summary, limits_revision: undefined }} owner={owner} onSaved={vi.fn()} onExpired={vi.fn()} />)
    expect(screen.queryByRole('button')).toBeNull()
    unmount(); mount(vi.fn(), vi.fn(), { ...summary, state: 'inconsistent' })
    expect((screen.getByRole('button', { name: /전체 한도 (설정|변경)하기/ }) as HTMLButtonElement).disabled).toBe(true)
  })

  it.each([{ source: 'CLI' }, { actor: 'core:82' }, { request_id: '20000000-0000-4000-8000-000000000002' }, { limits: { calls: 999, output_tokens: 776, input_tokens: null } }])('다른 요청이나 인증되지 않은 이력을 저장 성공으로 표시하지 않는다: %j', async (changes) => {
    const data: BudgetLimitsInput = { request_id: '10000000-0000-4000-8000-000000000001', expected_revision: summary.limits_revision!, calls: 7, output_tokens: 776, input_tokens: null, reason: '검토' }
    vi.stubGlobal('fetch', vi.fn(async (url: string) => json(url.endsWith('/session') ? session : { change: { ...success(data).change, ...changes } })))
    await expect(setBudgetLimits(data, owner)).rejects.toThrow()
  })
})
