import { afterEach, describe, expect, it, vi } from 'vitest'
import { getBudgetReservations, getLiveReadiness } from '../../../data/ops/opsApi'

const at = '2026-10-04T00:00:00+09:00'
const obsolete = { state: 'enforced', remaining: { calls: 0 }, recent_changes: [{ reason: '이전 정책' }] }
const profile = 'a'.repeat(64)
const summary = {
  state: 'consistent', limits: { calls: 100, input_tokens: 1000000, output_tokens: 200000 },
  allocated: { calls: 7, input_tokens: 229376, output_tokens: 14000 },
  remaining: { calls: 93, input_tokens: 770624, output_tokens: 186000 }, breakdown: null,
  reservation_count: 1, legacy_live_run_count: 0, change_count: 0, recent_changes: [],
}
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
afterEach(() => { vi.unstubAllGlobals() })

describe('평가 예산 응답', () => {
  it('구버전 서버에서 보낸 하루 한도와 이력은 누적 예산에 포함하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({
      as_of: at, summary: { ...summary, daily: obsolete }, count: 0, next: null, previous: null, results: [],
    })))
    const result = await getBudgetReservations(1)
    expect(result.summary).not.toHaveProperty('daily')
    expect(result.summary.remaining).toEqual(summary.remaining)
  })

  it('실행 전 점검은 누적 한도만 사용하고 과거 정책을 노출하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({
      as_of: at, dataset_id: 'fixed', execution_profile: profile, evaluation_scope: 'fixed-answer-context-only',
      model: 'test-model', state: 'checked', required: { calls: 6, input_tokens: 196608, output_tokens: 12000 },
      remaining: summary.remaining, blockers: [], warnings: [], daily: obsolete,
    })))
    const result = await getLiveReadiness('fixed', profile)
    expect(result.state).toBe('checked')
    expect(result).not.toHaveProperty('daily')
  })
})
