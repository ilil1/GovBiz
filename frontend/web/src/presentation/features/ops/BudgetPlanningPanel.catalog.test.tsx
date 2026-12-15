// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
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

it('예산 계산의 새 평가 자료에서 이전 검색 평가를 제외한다', async () => {
  const fixed = { id: 'fixed', label: '답변 평가', case_ids: ['Q01'], evaluation_scope: 'fixed-answer-context-only', fixture: 'fixture.json',
    captures: [{ id: 'capture', label: '기록' }], baseline: null,
    live_config: {
      model: 'gpt-6-luna', fixture_sha256: 'a'.repeat(64), max_model_calls: 6, max_input_tokens: 32768, max_output_tokens: 2000,
      faithfulness_enabled: true, faithfulness_version: '4.3.7', answer_relevancy_enabled: true, answer_relevancy_version: '4.3.7',
    },
    execution_profiles: { replay: 'b'.repeat(64), live: 'c'.repeat(64) } }
  const rag = { ...fixed, id: 'rag', label: '이전 검색 평가', evaluation_scope: 'source-chunks-retrieval-answer' }
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ datasets: [fixed, rag] }), { status: 200, headers: { 'Content-Type': 'application/json' } })))
  const summary = { state: 'unconfigured', allocated: null, input_state: 'unconfigured', legacy_live_run_count: 0, limits_revision: 'revision' } as unknown as BudgetSummary
  render(<BudgetPlanningPanel summary={summary} revision="revision" onApply={vi.fn()} onContinueManually={vi.fn()} onResultChange={vi.fn()} onExpired={vi.fn()} />)
  const select = await screen.findByRole('combobox', { name: '평가 자료 선택' })
  expect(within(select).getByRole('option', { name: '답변 평가 · 질문 1개' })).toBeTruthy()
  expect(within(select).queryByRole('option', { name: /이전 검색 평가/ })).toBeNull()
})
