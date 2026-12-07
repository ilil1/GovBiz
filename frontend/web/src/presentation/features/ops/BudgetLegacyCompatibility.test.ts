import { afterEach, describe, expect, it, vi } from 'vitest'
import { getBudgetReservations, getLiveReadiness, type BudgetSummary } from '../../../data/ops/opsApi'

const day: NonNullable<BudgetSummary['daily']> = {
  state: 'enforced', timezone: 'Asia/Seoul', period_start: '2026-10-04T00:00:00+09:00', period_end: '2026-10-05T00:00:00+09:00',
  limits: { calls: 12, input_tokens: 400000, output_tokens: 24000 },
  current_day: { calls: 6, input_tokens: 196608, output_tokens: 12000 },
  carried: { calls: 1, input_tokens: 32768, output_tokens: 2000 },
  allocated: { calls: 7, input_tokens: 229376, output_tokens: 14000 },
  remaining: { calls: 5, input_tokens: 170624, output_tokens: 10000 }, recent_changes: [],
}
const profile = 'a'.repeat(64)
const summary = {
  state: 'consistent', limits: { calls: 100, input_tokens: 1000000, output_tokens: 200000 },
  allocated: { calls: 7, input_tokens: 229376, output_tokens: 14000 },
  remaining: { calls: 93, input_tokens: 770624, output_tokens: 186000 }, breakdown: null,
  reservation_count: 1, legacy_live_run_count: 0, change_count: 0, recent_changes: [], daily: day,
}
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
afterEach(() => { vi.unstubAllGlobals() })

describe('이전 일별 평가 예산 응답 호환', () => {
  it('일별 응답을 기존 예산 조회에서 보존한다', async () => {
    const fetch = vi.fn(async () => json({ as_of: day.period_start, summary, count: 0, next: null, previous: null, results: [] }))
    vi.stubGlobal('fetch', fetch)
    expect((await getBudgetReservations(1)).summary.daily).toEqual(day)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it.each([
    { remaining: { ...day.remaining, calls: 6 } }, { carried: null }, { period_end: day.period_start },
    { state: 'disabled' }, { state: 'unknown' }, { state: 'enforced', limits: null },
    { state: 'enforced', remaining: null }, { state: 'exceeded', remaining: null },
  ])('모순된 이전 일별 장부가 있어도 전체 예산은 조회한다: %j', async (changes) => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ as_of: day.period_start, summary: { ...summary, daily: { ...day, ...changes } }, count: 0, next: null, previous: null, results: [] })))
    const result = await getBudgetReservations(1)
    expect(result.summary.daily).toBeUndefined()
    expect(result.summary.remaining).toEqual(summary.remaining)
  })

  it('누적 예산이 충분하면 이전 일별 잔여량과 무관하게 점검 결과를 받는다', async () => {
    const value = {
      as_of: day.period_start, dataset_id: 'fixed', execution_profile: profile, evaluation_scope: 'fixed-answer-context-only',
      model: 'test-model', state: 'checked', required: { calls: 6, input_tokens: 196608, output_tokens: 12000 },
      remaining: summary.remaining, blockers: [], warnings: [], daily: day,
    }
    vi.stubGlobal('fetch', vi.fn(async () => json(value)))
    expect((await getLiveReadiness('fixed', profile)).state).toBe('checked')
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...value, state: 'blocked', blockers: [{ code: 'DAILY_INSUFFICIENT_CALLS', message: '일별 호출 부족' }] })))
    expect((await getLiveReadiness('fixed', profile)).daily).toEqual(day)
  })
})
