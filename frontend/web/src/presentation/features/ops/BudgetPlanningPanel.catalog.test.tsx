// @vitest-environment jsdom
import { cleanup, render, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { getEvaluationCatalog, type BudgetSummary } from '../../../data/ops/opsApi'
import { BudgetPlanningPanel } from './BudgetPlanningPanel'

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('예산 자료 선택은 관리 자료만 요청하고 일반 카탈로그 요청은 유지한다', async () => {
  const fetch = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ datasets: [] }), {
    status: 200, headers: { 'Content-Type': 'application/json' },
  }))
  vi.stubGlobal('fetch', fetch)
  const summary = {
    state: 'unconfigured', allocated: null, input_state: 'unconfigured',
    legacy_live_run_count: 0, limits_revision: 'revision',
  } as unknown as BudgetSummary
  render(<BudgetPlanningPanel summary={summary} revision="revision" onApply={vi.fn()} onContinueManually={vi.fn()} onResultChange={vi.fn()} onExpired={vi.fn()} />)
  await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/v1/ops/evaluation-catalog?managed_only=1', expect.anything()))
  await getEvaluationCatalog()
  expect(fetch).toHaveBeenCalledWith('/api/v1/ops/evaluation-catalog', expect.anything())
})
