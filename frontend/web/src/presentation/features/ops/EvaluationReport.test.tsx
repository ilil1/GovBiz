// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router'
import { getEvaluation, getEvaluationReview, OpsApiError } from '../../../data/ops/opsApi'
import type { EvaluationRun, EvaluationReview } from '../../../data/ops/opsApi'
import { EvaluationReport } from './EvaluationReport'

vi.mock('../../../data/ops/opsApi', async (original) => ({
  ...await original<typeof import('../../../data/ops/opsApi')>(),
  getEvaluation: vi.fn(), getEvaluationReview: vi.fn(),
}))
const id = '10000000-0000-4000-8000-000000000001'
const path = `/ops/evaluations/${id}/report`
const reportUrl = `/api/v1/ops/evaluations/${id}/report`
// 화면에 필요한 실행 필드만 준비한다. 실제 응답 스키마·인증·경로는 App.ops.test.tsx에서 검증한다.
const run = (comparison: EvaluationRun['comparison'] = fixed) => ({
  id, dataset_label: '고정 근거 자료', candidate_label: '저장된 후보', reference_label: '합성 비교 자료',
  comparison, status: 'COMPLETED', status_label: '완료', finished_at: '2026-10-06T01:00:00Z', report_url: reportUrl,
} as EvaluationRun)
const question = '어떤 기업이 지원할 수 있나요?'
const review = { material: { data_type: 'synthetic', cases: [{ case_id: 'H01', question, document_title: '공고 A', expected_status: 'ANSWERED', answer: '저장된 후보 답변', reference_answer: null }] } } as unknown as EvaluationReview
const execution = { run_id: 'capture', model: 'older-recorded-model', prompt_sha256: '', runner_sha256: '', capture_sha256: '', started_at: '2026-10-01T00:00:00Z', source_case_ids: ['H01'] }
const fixed: NonNullable<EvaluationRun['comparison']> = {
  schema_version: 2, scope: 'fixed-answer-context-only', retrieval_evaluated: false, comparison: 'self-replay', case_ids: ['H01'],
  candidate_execution: execution, reference_execution: execution,
  metrics: [
    { key: 'statusAccuracy', candidate: 1, reference: 1, delta: 0 },
    { key: 'meanLatencyMs', candidate: 1234.5, reference: 1234.5, delta: 0 },
    { key: 'meanInputTokens', candidate: 50, reference: 50, delta: 0 },
    { key: 'failureRate', candidate: 0, reference: 0, delta: 0 },
    { key: 'missingRate', candidate: 0, reference: 0, delta: 0 },
    { key: 'semanticFaithfulness', candidate: null, reference: null, delta: null },
  ],
  cases: [{ case_id: 'H01', candidate: { outcome: 'success', status_match: 1, citation_recall: null }, reference: { outcome: 'success', status_match: 1, citation_recall: null } }],
}
function mount(onExpired = vi.fn()) {
  return render(<MemoryRouter initialEntries={[path]}><Routes><Route path="/ops/evaluations/:runId/report" element={<EvaluationReport onExpired={onExpired} />} /></Routes></MemoryRouter>)
}
beforeEach(() => {
  vi.mocked(getEvaluation).mockResolvedValue(run())
  vi.mocked(getEvaluationReview).mockResolvedValue(review)
})
afterEach(() => { cleanup(); vi.resetAllMocks() })

describe('평가 보고서 해설', () => {
  it('지표 도움말을 전환하고 Escape로 닫으면 해당 버튼에 포커스를 돌린다', async () => {
    mount()
    const card = await screen.findByRole('article', { name: '답변 상태 일치율' })
    const button = within(card).getByRole('button', { name: '답변 상태 일치율 도움말' })
    const description = '답변 제공·근거 부족 판단이 참조 조건과 일치한 비율입니다.'
    expect(screen.queryByText(description)).toBeNull()
    expect(button.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(button)
    const text = await screen.findByText(description)
    expect(button.getAttribute('aria-expanded')).toBe('true')
    expect(button.getAttribute('aria-controls')).toBe(text.parentElement?.id)
    expect(button.getAttribute('aria-describedby')).toBe(text.parentElement?.id)
    const latencyButton = screen.getByRole('button', { name: '평균 응답 시간 도움말' })
    fireEvent.pointerDown(latencyButton)
    fireEvent.click(latencyButton)
    expect(screen.queryByText(description)).toBeNull()
    expect(await screen.findByText('저장된 응답 지연 시간의 평균입니다. 단위는 밀리초(ms)입니다.')).toBeTruthy()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByText('저장된 응답 지연 시간의 평균입니다. 단위는 밀리초(ms)입니다.')).toBeNull()
    expect(latencyButton.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(latencyButton)
  })

  it('평가 지표를 보여주고 원본 차트 섹션은 표시하지 않는다', async () => {
    mount()
    await screen.findByText(question)
    expect(screen.getByRole('region', { name: '지표 해설' })).toBeTruthy()
    expect(screen.queryByRole('region', { name: 'Evidently 원본 차트' })).toBeNull()
    expect(screen.queryByRole('link', { name: /원본 차트/ })).toBeNull()
  })

  it('질문 관련성 점수와 미측정 비교 대상을 구분하고 도움말을 보여준다', async () => {
    const measured = { ...fixed, metrics: [...fixed.metrics, { key: 'semanticAnswerRelevancy' as const, candidate: 0.75, reference: null, delta: null }],
      cases: fixed.cases.map((item) => ({ ...item, candidate: { ...item.candidate, semantic_answer_relevancy: 0.75, semantic_answer_relevancy_reasons: ['질문과 관련 없는 설명이 포함됐습니다.'] } })) }
    vi.mocked(getEvaluation).mockResolvedValue(run(measured))
    mount()
    const card = within(await screen.findByRole('article', { name: '질문 관련성' }))
    expect(card.getByText('75%')).toBeTruthy()
    expect(card.getByText('미측정')).toBeTruthy()
    fireEvent.click(card.getByRole('button', { name: '질문 관련성 도움말' }))
    expect(screen.getByText(/필요한 내용을 빠짐없이 답했거나 사실에 맞는다는 보장은 없습니다/)).toBeTruthy()
    fireEvent.click(screen.getByText(question))
    expect(screen.getByText('질문과 관련 없는 설명이 포함됐습니다.')).toBeTruthy()
  })

  it('근거 충실도가 측정된 경우에만 AI 판정임을 안내하고 미측정 비교 대상을 구분한다', async () => {
    const measured = { ...fixed, metrics: fixed.metrics.map((metric) => metric.key === 'semanticFaithfulness'
      ? { ...metric, candidate: 0.75, reference: null, delta: null } : metric),
    cases: fixed.cases.map((item) => ({ ...item, candidate: { ...item.candidate, semantic_faithfulness: 0.75, semantic_faithfulness_reasons: ['기간에 대한 근거가 확인되지 않았습니다.'] } })) }
    vi.mocked(getEvaluation).mockResolvedValue(run(measured))
    mount()
    const card = within(await screen.findByRole('article', { name: '답변의 근거 충실도' }))
    expect(card.getByText('75%')).toBeTruthy()
    expect(card.getByText('미측정')).toBeTruthy()
    fireEvent.click(card.getByRole('button', { name: '답변의 근거 충실도 도움말' }))
    expect(screen.getByText(/AI 평가자가 제공된 공고 내용과 답변/)).toBeTruthy()
    expect(screen.getByText(/사람이 답변과 근거를 검토해야 합니다/)).toBeTruthy()
    fireEvent.click(screen.getByText(question))
    expect(screen.getByText('기간에 대한 근거가 확인되지 않았습니다.')).toBeTruthy()
  })

  it('충실도 측정 조건이 다른 두 결과를 직접 비교하지 않도록 안내한다', async () => {
    const measured = { ...fixed, metrics: fixed.metrics.map((metric) => metric.key === 'semanticFaithfulness'
      ? { ...metric, candidate: 0.75, reference: 0.5, delta: null } : metric) }
    vi.mocked(getEvaluation).mockResolvedValue(run(measured))
    mount()
    const card = within(await screen.findByRole('article', { name: '답변의 근거 충실도' }))
    expect(card.getByText('75%')).toBeTruthy()
    expect(card.getByText('50%')).toBeTruthy()
    expect(card.getByText(/측정 사례 또는 AI 판정 설정이 달라/)).toBeTruthy()
  })

  it('고정 근거의 실패·누락은 점수 0으로 간주하지 않는다', async () => {
    const cases = fixed.schema_version === 2 ? fixed.cases : []
    const legacy = { ...fixed, case_ids: ['H01', 'H02'], cases: [cases[0], {
      case_id: 'H02', candidate: { outcome: 'error' as const, status_match: null, citation_recall: null },
      reference: { outcome: 'success' as const, status_match: 1, citation_recall: 1 },
    }] } as NonNullable<EvaluationRun['comparison']>
    vi.mocked(getEvaluation).mockResolvedValue(run(legacy))
    vi.mocked(getEvaluationReview).mockResolvedValue({ material: null, material_error: '자료 없음' } as EvaluationReview)
    mount()
    const status = within(await screen.findByRole('article', { name: '답변 상태 일치율 사례별 변화' }))
    expect(status.getByText('동일 1건')).toBeTruthy()
    expect(status.getByText('비교 불가 1건')).toBeTruthy()
    expect(status.getByText('악화 0건')).toBeTruthy()
    expect(screen.queryByRole('article', { name: '근거 검색 재현율 사례별 변화' })).toBeNull()
    fireEvent.click(status.getByRole('link', { name: 'H02' }))
    const detail = within(document.getElementById('evaluation-case-1') as HTMLElement)
    expect(detail.getByText(/후보 실행: 실행 오류 · 상태 일치 미측정/)).toBeTruthy()
    expect(detail.getByText(/비교 대상 실행: 응답 기록 있음 · 상태 일치 100%/)).toBeTruthy()
  })

  it('고정 답변 평가는 검색 평가와 구분하고 응답 시간·토큰을 퍼센트로 표시하지 않는다', async () => {
    vi.mocked(getEvaluation).mockResolvedValue(run(fixed))
    vi.mocked(getEvaluationReview).mockResolvedValue({ material: { data_type: 'synthetic', cases: [{ case_id: 'H01', question: '고정 질문', document_title: '가상 공고', expected_status: 'INSUFFICIENT_EVIDENCE', answer: '근거가 부족합니다.', reference_answer: '근거가 부족합니다.' }] } } as EvaluationReview)
    mount()
    await screen.findByText('고정 질문')
    expect(screen.getByText(/검색·임베딩 성능은 이 보고서에 포함되지 않습니다/)).toBeTruthy()
    expect(screen.getByText(/동일한 저장 기록끼리의 재현 확인/)).toBeTruthy()
    expect(within(screen.getByRole('article', { name: '평균 응답 시간' })).getAllByText('1,234.5 ms')).toHaveLength(2)
    expect(within(screen.getByRole('article', { name: '평균 입력 토큰' })).getAllByText('50 토큰')).toHaveLength(2)
    const summary = screen.getByRole('region', { name: '지표 해설' })
    expect(within(summary).queryByRole('article', { name: '실행 실패율' })).toBeNull()
    expect(within(summary).queryByRole('article', { name: '응답 누락률' })).toBeNull()
    expect(within(summary).queryByRole('article', { name: '답변의 근거 충실도' })).toBeNull()
  })

  it('자료 조회 실패를 지표와 구분하고 다시 조회할 수 있다', async () => {
    vi.mocked(getEvaluationReview).mockRejectedValueOnce(new OpsApiError('저장 자료 무결성 확인 실패', 503))
    mount()
    expect((await screen.findByRole('alert')).textContent).toContain('질문·답변 조회 실패')
    expect(screen.getByRole('article', { name: '답변 상태 일치율' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '보고서 새로고침' }))
    expect(await screen.findByText(question)).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('미완료 실행과 비교 기록 없는 과거 실행을 안내한다', async () => {
    vi.mocked(getEvaluation).mockResolvedValueOnce({ ...run(), status: 'FAILED', status_label: '실패' }).mockResolvedValueOnce(run(null))
    mount()
    await screen.findByText('아직 완료된 평가 보고서가 없습니다.')
    expect(screen.queryByRole('region', { name: '지표 해설' })).toBeNull()
    expect(screen.queryByRole('region', { name: 'Evidently 원본 차트' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '보고서 새로고침' }))
    await screen.findByText(/비교 기록이 없습니다/)
    expect(screen.getByText(/평가 상세에서 결과를 확인해 주세요/)).toBeTruthy()
    expect(screen.queryByRole('link', { name: /원본 차트/ })).toBeNull()
  })

  it.each([401, 403])('자료 조회의 인증 오류 %s는 기존 인증 흐름으로 돌린다', async (status) => {
    vi.mocked(getEvaluationReview).mockRejectedValue(new OpsApiError('인증 실패', status))
    const expired = vi.fn(); mount(expired)
    await waitFor(() => expect(expired).toHaveBeenCalledOnce())
    expect(screen.queryByText(question)).toBeNull()
  })

  it('조회 오류를 표시하고 페이지 이탈 후 지연 응답을 무시한다', async () => {
    vi.mocked(getEvaluation).mockRejectedValueOnce(new OpsApiError('실행 조회 실패', 503))
    let resolve!: (value: EvaluationRun) => void
    vi.mocked(getEvaluation).mockImplementationOnce(() => new Promise((done) => { resolve = done }))
    const view = mount()
    expect((await screen.findByRole('alert')).textContent).toContain('실행 조회 실패')
    fireEvent.click(screen.getByRole('button', { name: '보고서 새로고침' }))
    const signal = vi.mocked(getEvaluation).mock.calls[1][1]
    view.unmount()
    expect(signal?.aborted).toBe(true)
    await act(async () => resolve(run()))
  })
})
