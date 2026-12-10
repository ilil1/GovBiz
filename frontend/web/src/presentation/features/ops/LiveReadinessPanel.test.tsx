// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router'
import { getLiveReadiness, getPromptProfile } from '../../../data/ops/opsApi'
import { LiveReadinessPanel } from './LiveReadinessPanel'

const profile = 'a'.repeat(64)
const checked = {
  as_of: '2026-10-03T01:00:00Z', dataset_id: 'fixed', execution_profile: profile,
  evaluation_scope: 'fixed-answer-context-only', model: 'test-model', state: 'checked', incremental_tokens: true,
  required: { calls: 6, input_tokens: 196608, output_tokens: 12000 },
  remaining: { calls: 12, input_tokens: 400000, output_tokens: 24000 }, blockers: [], warnings: [],
}
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
const mount = (onExpired = vi.fn()) => render(<LiveReadinessPanel datasetId="fixed" executionProfile={profile} onExpired={onExpired} />, { wrapper: MemoryRouter })
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('실행 설정·예산 점검', () => {
  it('근거 충실도 평가에 입력 한도가 필요하면 예산 설정을 안내한다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...checked, state: 'blocked',
      blockers: [{ code: 'INPUT_BUDGET_REQUIRED', message: '입력 한도 필요' }] })))
    mount(); fireEvent.click(screen.getByRole('button', { name: '실행 설정·예산 점검' }))
    expect(await screen.findByText(/근거 충실도 평가를 사용하려면/)).toBeTruthy()
    expect(screen.getByRole('link', { name: '예산 관리로 이동' }).getAttribute('href')).toBe('/ops/budget')
  })

  it('근거 충실도 평가 선택을 예산 점검 요청에 포함한다', async () => {
    const fetch = vi.fn(async (_path: string) => json(checked))
    vi.stubGlobal('fetch', fetch)
    render(<LiveReadinessPanel datasetId="fixed" executionProfile={profile} model="test-model" faithfulnessEnabled onExpired={vi.fn()} />, { wrapper: MemoryRouter })
    fireEvent.click(screen.getByRole('button', { name: '실행 설정·예산 점검' }))
    await screen.findByText('점검 완료')
    const url = new URL(fetch.mock.calls[0][0] as string, 'http://localhost')
    expect(url.searchParams.get('faithfulness_enabled')).toBe('true')
    expect(url.searchParams.get('execution_profile')).toBe(profile)
  })

  it('근거 충실도 선택과 평가 버전이 일치하는 프롬프트 실행 조건만 수락한다', async () => {
    const config = { model: 'test-model', fixture_sha256: 'c'.repeat(64), max_model_calls: 6, max_output_tokens: 100,
      faithfulness_enabled: true, faithfulness_version: '4.3.7', answer_relevancy_enabled: true, answer_relevancy_version: '4.3.7', prompt: { id: 'prompt-1', name: '지침', text: '질문에 답변하세요.', sha256: 'd'.repeat(64) } }
    const fetch = vi.fn(async (_path: string) => json({ live_config: config, execution_profile: profile }))
    vi.stubGlobal('fetch', fetch)
    const result = await getPromptProfile('fixed', 'test-model', 'prompt-1', undefined, true)
    expect(result.live_config.faithfulness_version).toBe('4.3.7')
    expect(new URL(fetch.mock.calls[0][0] as string, 'http://localhost').searchParams.get('faithfulness_enabled')).toBe('true')
    await expect(getPromptProfile('fixed', 'test-model', 'prompt-1')).rejects.toThrow()
  })
  it('명시적인 GET 점검만 수행하며 폼 접수나 예산 예약을 하지 않는다', async () => {
    const fetch = vi.fn(async () => json(checked)), submit = vi.fn((event) => event.preventDefault())
    vi.stubGlobal('fetch', fetch)
    render(<form onSubmit={submit}><LiveReadinessPanel datasetId="fixed" executionProfile={profile} onExpired={vi.fn()} /></form>, { wrapper: MemoryRouter })
    expect(fetch).not.toHaveBeenCalled()
    expect(screen.queryByText('점검 완료')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '실행 설정·예산 점검' }))
    const badge = await screen.findByText('점검 완료')
    expect(badge.getAttribute('role')).toBe('status')
    expect(badge.parentElement?.contains(screen.getByRole('heading', { name: '실행 전 설정·예산 확인' }))).toBe(true)
    expect(screen.queryByText('현재 점검에서 차단된 항목은 없어요.')).toBeNull()
    expect(submit).not.toHaveBeenCalled()
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(fetch).toHaveBeenCalledWith(`/api/v1/ops/evaluations/live-readiness?dataset_id=fixed&execution_profile=${profile}`, expect.objectContaining({ cache: 'no-store', credentials: 'same-origin' }))
    fireEvent.click(screen.getByText('점검 상세 보기'))
    const row = screen.getByRole('row', { name: '입력 토큰 196,608 400,000' })
    expect(within(row).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['196,608', '400,000'])
    expect(screen.queryByText(/실제 사용량이나 청구 금액이 아닌 계획상 최대 가능량입니다/)).toBeNull()
  })

  it('미설정·미확인 사용량을 0으로 표시하지 않고 차단과 주의 사항을 구분한다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...checked, state: 'blocked', remaining: null,
      blockers: [{ code: 'BUDGET_UNCONFIGURED', message: '누적 예산 한도를 설정하세요.' }],
      warnings: [{ code: 'INPUT_BUDGET_UNKNOWN', message: '미확인 과거 입력 사용량을 먼저 검토하세요.' }],
    })))
    mount(); fireEvent.click(screen.getByRole('button'))
    await screen.findByText('전체 사용 한도를 먼저 설정해 주세요.')
    fireEvent.click(screen.getByText('점검 상세 보기'))
    expect(screen.getAllByText('확인 불가·미설정')).toHaveLength(3)
    expect(screen.getByText('이전 평가의 사용량을 먼저 확인해 주세요.')).toBeTruthy()
    expect(screen.getByRole('link', { name: '예산 관리로 이동' }).getAttribute('href')).toBe('/ops/budget')
    expect(screen.queryByText('점검 완료')).toBeNull()
  })

  it('선택 모델을 점검 요청에 담고 다른 모델의 결과는 거절한다', async () => {
    const fetch = vi.fn(async () => json(checked))
    vi.stubGlobal('fetch', fetch)
    render(<LiveReadinessPanel datasetId="fixed" executionProfile={profile} model="other-model" onExpired={vi.fn()} />, { wrapper: MemoryRouter })
    fireEvent.click(screen.getByRole('button'))
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', '운영 서버 응답을 확인할 수 없습니다.')
    expect(fetch).toHaveBeenCalledWith(`/api/v1/ops/evaluations/live-readiness?dataset_id=fixed&execution_profile=${profile}&model=other-model`, expect.anything())
    expect(screen.queryByRole('table')).toBeNull()
  })

  it('모델을 바꾼 뒤 늦게 도착한 이전 모델의 예산 점검은 사용하지 않는다', async () => {
    let resolve!: (value: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    vi.stubGlobal('fetch', vi.fn().mockReturnValueOnce(pending).mockResolvedValueOnce(json({ ...checked, model: 'second-model' })))
    const view = render(<LiveReadinessPanel key="first-model" datasetId="fixed" executionProfile={profile} model="test-model" onExpired={vi.fn()} />, { wrapper: MemoryRouter })
    fireEvent.click(screen.getByRole('button'))
    view.rerender(<LiveReadinessPanel key="second-model" datasetId="fixed" executionProfile={profile} model="second-model" onExpired={vi.fn()} />)
    fireEvent.click(screen.getByRole('button'))
    await screen.findByText(/second-model/)
    await act(async () => { resolve(json(checked)); await pending })
    expect(screen.queryByText(/test-model/)).toBeNull()
    expect(screen.getByText(/second-model/)).toBeTruthy()
  })

  it('재점검 중 이전 성공을 지우고 오류를 표시한다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(json(checked)).mockResolvedValueOnce(json({ detail: '실행 설정이 변경됐습니다.' }, 409)))
    mount(); fireEvent.click(screen.getByRole('button'))
    await screen.findByRole('status')
    fireEvent.click(screen.getByText('점검 상세 보기'))
    await screen.findByRole('table')
    fireEvent.click(screen.getByRole('button'))
    expect(screen.queryByRole('table')).toBeNull()
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', '평가 조건이나 검토 기록이 변경되었습니다. 새로고침 후 확인하세요.')
  })

  it('새 자료 선택 뒤 도착한 이전 점검은 화면에 반영하지 않는다', async () => {
    let resolve!: (value: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    vi.stubGlobal('fetch', vi.fn().mockReturnValueOnce(pending).mockResolvedValueOnce(json({ ...checked, dataset_id: 'second', model: 'second-model' })))
    const view = render(<LiveReadinessPanel key="first" datasetId="fixed" executionProfile={profile} onExpired={vi.fn()} />, { wrapper: MemoryRouter })
    fireEvent.click(screen.getByRole('button'))
    view.rerender(<LiveReadinessPanel key="second" datasetId="second" executionProfile={profile} onExpired={vi.fn()} />)
    expect(screen.queryByRole('table')).toBeNull()
    fireEvent.click(screen.getByRole('button'))
    await screen.findByText(/second-model/)
    await act(async () => { resolve(json(checked)); await pending })
    expect(screen.queryByText(/test-model/)).toBeNull()
    expect(screen.getByText(/second-model/)).toBeTruthy()
  })

  it.each([401, 403])('관리자 인증 오류 %i는 세션을 다시 확인한다', async (status) => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ detail: '관리자 로그인 필요' }, status)))
    const expired = vi.fn(); mount(expired); fireEvent.click(screen.getByRole('button'))
    await waitFor(() => expect(expired).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('table')).toBeNull()
  })

  it.each([
    { dataset_id: 'another' }, { execution_profile: 'b'.repeat(64) }, { state: 'blocked' },
    { blockers: [{ code: 'BAD', message: '차단' }] }, { remaining: null },
    { remaining: { ...checked.remaining, calls: 5 } },
    { remaining: { ...checked.remaining, input_tokens: null } },
    { required: { ...checked.required, calls: 0 } }, { as_of: 'not-a-date' },
    { evaluation_scope: 'source-chunks-retrieval-answer', remaining: { ...checked.remaining, input_tokens: null }, warnings: [{ code: 'INPUT', message: '미설정' }] },
  ])('선택 불일치나 근거 없는 정상 판정을 거절한다: %j', async (changes) => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...checked, ...changes })))
    await expect(getLiveReadiness('fixed', profile)).rejects.toThrow()
  })

  it('고정 근거의 입력 한도 미설정은 경고와 함께 허용한다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...checked, remaining: { ...checked.remaining, input_tokens: null }, warnings: [{ code: 'INPUT_BUDGET_UNCONFIGURED', message: '입력 한도 미설정' }] })))
    mount(); fireEvent.click(screen.getByRole('button'))
    expect(await screen.findByText('AI에 보내는 내용의 전체 한도가 설정되지 않았어요.')).toBeTruthy()
    fireEvent.click(screen.getByText('점검 상세 보기'))
    expect(screen.getByRole('status').textContent).toContain('점검 완료')
    expect(screen.getByText('확인 불가·미설정')).toBeTruthy()
    expect(screen.getByRole('link', { name: '예산 관리로 이동' })).toBeTruthy()
  })

  it('전체 최대치보다 작은 토큰 한도는 경고하고 중간 중단 가능성을 보여준다', async () => {
    const warnings = [
      { code: 'PARTIAL_INPUT_TOKENS', message: '입력 한도가 최대 가능량보다 작아 실행 중 중단될 수 있습니다.' },
      { code: 'PARTIAL_OUTPUT_TOKENS', message: '출력 한도가 최대 가능량보다 작아 실행 중 중단될 수 있습니다.' },
    ]
    const remaining = { calls: 12, input_tokens: 32768, output_tokens: 2000 }
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...checked, remaining, warnings })))
    mount(); fireEvent.click(screen.getByRole('button'))
    expect(await screen.findByText(warnings[0].message)).toBeTruthy()
    expect(screen.getByText(warnings[1].message)).toBeTruthy()
    expect(screen.getByRole('status').textContent).toBe('점검 완료')
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...checked, remaining, warnings: [] })))
    await expect(getLiveReadiness('fixed', profile)).rejects.toThrow()
  })

  it('이전 서버나 비활성 설정의 준비 상태는 전체 최대 예약량을 기준으로 검증한다', async () => {
    const remaining = { calls: 12, input_tokens: 32768, output_tokens: 2000 }
    for (const incremental of [undefined, false]) {
      vi.stubGlobal('fetch', vi.fn(async () => json({ ...checked, incremental_tokens: incremental, remaining,
        warnings: [{ code: 'PARTIAL_INPUT_TOKENS', message: '부족' }, { code: 'PARTIAL_OUTPUT_TOKENS', message: '부족' }] })))
      await expect(getLiveReadiness('fixed', profile)).rejects.toThrow()
    }
  })

  it('세션과 점검의 토큰 확보 방식이 다르면 제출을 위해 사용할 수 없다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...checked, incremental_tokens: false })))
    const mismatch = vi.fn()
    render(<LiveReadinessPanel datasetId="fixed" executionProfile={profile} onExpired={vi.fn()} expectedIncremental onPolicyMismatch={mismatch} />, { wrapper: MemoryRouter })
    fireEvent.click(screen.getByRole('button'))
    expect((await screen.findByRole('alert')).textContent).toContain('토큰 확보 방식이 변경되었습니다')
    expect(mismatch).toHaveBeenCalledOnce()
    expect(screen.queryByRole('table')).toBeNull()
  })

  it('전체와 하루 한도의 부족 항목을 필요한 양과 남은 양으로 구분한다', async () => {
    const daily = {
      state: 'enforced', timezone: 'Asia/Seoul', period_start: '2026-10-04T00:00:00+09:00', period_end: '2026-10-05T00:00:00+09:00',
      limits: { calls: 12, input_tokens: 400000, output_tokens: 24000 },
      current_day: { calls: 6, input_tokens: 196608, output_tokens: 12000 },
      carried: { calls: 1, input_tokens: 32768, output_tokens: 2000 },
      allocated: { calls: 7, input_tokens: 229376, output_tokens: 14000 },
      remaining: { calls: 5, input_tokens: 170624, output_tokens: 10000 }, recent_changes: [],
    }
    const blockers = ['CALLS', 'INPUT_TOKENS', 'OUTPUT_TOKENS'].flatMap((item) => [
      { code: `INSUFFICIENT_${item}`, message: '전체 한도 부족' },
      { code: `DAILY_INSUFFICIENT_${item}`, message: '하루 한도 부족' },
    ])
    const fetch = vi.fn(async (_url: string, _options?: RequestInit) => json({ ...checked, state: 'blocked', remaining: { calls: 1, input_tokens: 1000, output_tokens: 100 }, daily, blockers }))
    vi.stubGlobal('fetch', fetch)
    mount(); fireEvent.click(screen.getByRole('button'))
    expect(await screen.findByText('사용 한도를 확인해 주세요')).toBeTruthy()
    const overall = within(screen.getByText('전체 한도에서 부족한 항목').parentElement!)
    expect(overall.getByText('계획 최대 6회')).toBeTruthy()
    expect(overall.getByText('남음 1회')).toBeTruthy()
    expect(overall.getByText('계획 최대 196,608토큰')).toBeTruthy()
    expect(overall.getByText('남음 1,000토큰')).toBeTruthy()
    expect(overall.getByText('계획 최대 12,000토큰')).toBeTruthy()
    expect(overall.getByText('남음 100토큰')).toBeTruthy()
    const today = within(screen.getByText('하루 한도에서 부족한 항목').parentElement!)
    expect(today.getByText('남음 5회')).toBeTruthy()
    expect(today.getByText('남음 170,624토큰')).toBeTruthy()
    expect(today.getByText('남음 10,000토큰')).toBeTruthy()
    expect(screen.getByRole('link', { name: '예산 관리로 이동' }).getAttribute('href')).toBe('/ops/budget')
    expect(screen.getByText('점검 상세 보기').closest('details')).toHaveProperty('open', false)
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(fetch.mock.calls[0][1]?.method ?? 'GET').toBe('GET')
  })

  it('모델 비활성화만 있으면 예산 설정으로 해결할 수 있다고 안내하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...checked, state: 'blocked', blockers: [{ code: 'LIVE_DISABLED', message: '모델 평가 비활성화' }] })))
    mount(); fireEvent.click(screen.getByRole('button'))
    await screen.findByText('모델 평가 비활성화')
    expect(screen.queryByRole('link', { name: '예산 관리로 이동' })).toBeNull()
  })
})
