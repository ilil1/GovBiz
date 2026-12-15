// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'
import * as api from '../../../data/ops/opsApi'
import { ProductionPromptPanel } from './ProductionPromptPanel'

const runId = '07957816-0fb0-4235-9c3a-2f44458dc7b2'
const candidate = { runId, reviewId: 8, name: '지원 대상 보완', version: 17, text: '근거를 확인하세요.', sha256: 'c'.repeat(64) }
function saved(version: number, hash = 'a'): api.ProductionPrompt {
  return { environment: 'development', release: {
    name: version ? '공고 답변' : '서비스 기본 프롬프트', version, text: '지시문', sha256: hash.repeat(64),
    evaluation_version: version ? 5 : null, previous_version: version ? version - 1 : null,
    restored_version: null, actor: 'operator', run_id: version ? runId : null, review_id: version ? 9 : null,
    created_at: '2026-12-15T12:00:00Z', reason: '회귀 확인',
  } }
}
function panel(enableCandidate = false) {
  render(<MemoryRouter><ProductionPromptPanel owner="manager" onExpired={vi.fn()} candidate={enableCandidate ? candidate : undefined} /></MemoryRouter>)
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('운영 API는 세션을 재확인하고 본문 대신 승인 ID와 해시를 전송한다', async () => {
  const response = (data: unknown) => new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } })
  const fetch = vi.fn()
    .mockResolvedValueOnce(response(saved(2)))
    .mockResolvedValueOnce(response({ user: { id: 'manager', username: 'admin' }, csrf_token: 'form-token', live_enabled: true }))
    .mockResolvedValueOnce(response(saved(3, 'c')))
  vi.stubGlobal('fetch', fetch)
  expect(await api.getProductionPrompt(2)).toEqual(saved(2))
  expect(fetch.mock.calls[0][0]).toBe('/api/v1/ops/prompts/production?version=2')
  const change = { environment: 'development', expected_version: 2, run_id: runId, review_id: 8,
    target_sha256: candidate.sha256, reason: '인용 지시 확인' }
  expect(await api.changeProductionPrompt(change, 'manager')).toEqual(saved(3, 'c'))
  expect(fetch.mock.calls[1][0]).toBe('/api/v1/ops/session')
  expect(fetch.mock.calls[2][0]).toBe('/api/v1/ops/prompts/production')
  expect(fetch.mock.calls[2][1]).toMatchObject({ method: 'POST', headers: { 'X-CSRFToken': 'form-token' } })
  expect(JSON.parse(fetch.mock.calls[2][1].body)).toEqual(change)
})

it('추적만 사용하는 환경에서는 변경 버튼을 표시하지 않는다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockRejectedValue(new api.OpsApiError('비활성화', 409, 'PROMPT_RELEASES_DISABLED'))
  panel()
  await screen.findByText(/운영 프롬프트 관리가 꺼져 있습니다/)
  expect(screen.queryByRole('button')).toBeNull()
})

it.each([
  ['환경 설정', new api.OpsApiError('비활성화', 409, 'PROMPT_RELEASES_DISABLED'), /운영 프롬프트 관리가 꺼져 있습니다/],
  ['조회 실패', new api.OpsApiError('운영 버전 조회 실패', 503), /운영 버전 조회 실패/],
] as const)('평가 상세의 운영 적용 버튼은 %s 사유와 함께 비활성화한다', async (_name, error, message) => {
  vi.spyOn(api, 'getProductionPrompt').mockRejectedValue(error)
  panel(true)
  await screen.findByText(message)
  expect(screen.getByRole('button', { name: '운영 적용 검토' })).toHaveProperty('disabled', true)
  expect(screen.queryByLabelText('변경 사유')).toBeNull()
})

it('승인한 버전과 운영 환경을 확인하고 사유와 함께 확정해야 변경한다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValue(saved(0))
  const change = vi.spyOn(api, 'changeProductionPrompt').mockResolvedValue(saved(1, 'c'))
  panel(true)
  expect(screen.getByRole('button', { name: '운영 적용 검토' })).toHaveProperty('disabled', true)
  await screen.findByText('승인된 프롬프트 · 지원 대상 보완 · 평가 v17')
  fireEvent.click(screen.getByRole('button', { name: '운영 적용 검토' }))
  expect(screen.getByText('운영 적용 확정')).toHaveProperty('disabled', true)
  expect(change).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('변경 사유'), { target: { value: '  검토 완료  ' } })
  fireEvent.click(screen.getByText('운영 적용 확정'))
  await screen.findByText('현재 운영 버전과 본문이 같습니다.')
  expect(screen.getByRole('button', { name: '운영 적용 검토' })).toHaveProperty('disabled', true)
  expect(screen.queryByLabelText('변경 사유')).toBeNull()
  expect(change).toHaveBeenCalledWith({ expected_version: 0, environment: 'development', run_id: runId,
    review_id: 8, target_sha256: candidate.sha256, reason: '검토 완료' }, 'manager')
})

it('이전 운영 버전으로 복원하고 새 운영 번호를 표시한다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(saved(2)).mockResolvedValueOnce(saved(1, 'b'))
  const change = vi.spyOn(api, 'changeProductionPrompt').mockResolvedValue(saved(3, 'b'))
  panel()
  fireEvent.click(await screen.findByText('이전 버전 보기'))
  fireEvent.click(await screen.findByText('운영 v1 복원'))
  fireEvent.change(screen.getByLabelText('변경 사유'), { target: { value: '인용 누락' } })
  fireEvent.click(screen.getByText('복원 확정'))
  await screen.findByText('공고 답변 · 운영 v3')
  expect(change).toHaveBeenCalledWith({ expected_version: 2, environment: 'development', restore_version: 1,
    target_sha256: 'b'.repeat(64), reason: '인용 누락' }, 'manager')
})

it('기본값 복원 중 다른 관리자가 먼저 바꾸면 재조회 전까지 재전송하지 않는다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(saved(1)).mockResolvedValueOnce(saved(0, 'd')).mockResolvedValueOnce(saved(2))
  const change = vi.spyOn(api, 'changeProductionPrompt').mockRejectedValue(new api.OpsApiError('변경 충돌', 409))
  panel()
  fireEvent.click(await screen.findByText('서비스 기본값으로 복원'))
  fireEvent.change(await screen.findByLabelText('변경 사유'), { target: { value: '기본값 복원' } })
  fireEvent.click(screen.getByText('복원 확정'))
  await screen.findByText('변경 충돌')
  expect(screen.getByText('복원 확정')).toHaveProperty('disabled', true)
  expect(change).toHaveBeenCalledWith(expect.objectContaining({ restore_version: 0 }), 'manager')
  fireEvent.click(screen.getByText('현재 버전 조회'))
  await waitFor(() => expect(screen.queryByText('복원 확정')).toBeNull())
  await screen.findByText('공고 답변 · 운영 v2')
})
