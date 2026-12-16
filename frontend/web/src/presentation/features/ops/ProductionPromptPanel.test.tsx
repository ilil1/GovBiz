// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'
import * as api from '../../../data/ops/opsApi'
import { ProductionPromptPanel } from './ProductionPromptPanel'
import { PromptManagementPage } from './PromptManagementPage'

const runId = '07957816-0fb0-4235-9c3a-2f44458dc7b2'
const candidate = { id: '550a79ed-573b-4a83-bb30-159e5d8ba0f8', runId, reviewId: 8, name: '지원 대상 보완', version: 17, text: '근거를 확인하세요.', sha256: 'c'.repeat(64) }
const servingIds = [null, 'cc39e748-f9d1-5a04-81ed-ecc527267ced', '46a2ca2d-dd2c-5145-891a-08f37a63368d',
  'bc1f419c-194c-5b8e-bfe4-2fec4cdb5ccb', 'e7c25d1c-f27c-5a16-95cf-a007ee9f5435']
function saved(version: number, hash = 'a'): api.ProductionPrompt {
  return { environment: 'development', release: {
    prompt_id: servingIds[version], previous_prompt_id: servingIds[version - 1] ?? null,
    source_prompt_id: version ? '71ec16fb-83a0-443a-8ccf-d5cf7a0f56c1' : null, restored_prompt_id: null,
    name: version ? '공고 답변' : '서비스 기본 프롬프트', version, text: '지시문', sha256: hash.repeat(64),
    evaluation_version: version ? 5 : null, previous_version: version ? version - 1 : null,
    restored_version: null, actor: 'operator', run_id: version ? runId : null, review_id: version ? 9 : null,
    created_at: '2026-12-15T12:00:00Z', reason: '회귀 확인',
  } }
}
function applied(version: number): api.ProductionPrompt {
  const data = saved(version, 'c')
  return { ...data, release: { ...data.release, name: candidate.name, text: candidate.text,
    run_id: candidate.runId, review_id: candidate.reviewId, evaluation_version: candidate.version, source_prompt_id: candidate.id } }
}
function panel(enableCandidate = false) {
  render(<MemoryRouter><ProductionPromptPanel owner="manager" onExpired={vi.fn()} candidate={enableCandidate ? candidate : undefined} /></MemoryRouter>)
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

const original: api.EvaluationPrompt = { ...candidate, source: 'langfuse', created_at: '2026-12-14T00:00:00Z' }
const newer: api.EvaluationPrompt = {
  ...original, id: '2ba1b186-1cd6-429f-acc8-eb8218a25e56', version: 18, sha256: 'e'.repeat(64),
  text: '근거와 인용을 확인하세요.', created_at: '2026-12-15T02:00:00Z',
}
function management(prompts: api.EvaluationPrompt[]) {
  vi.spyOn(api, 'getEvaluationPrompts').mockResolvedValue({ prompts })
  render(<MemoryRouter><PromptManagementPage owner="manager" onExpired={vi.fn()} /></MemoryRouter>)
}

function direct(version: number, name: string, text: string): api.ProductionPrompt {
  const data = saved(version, 'd')
  return { ...data, release: { ...data.release, source: 'direct', name, text,
    source_prompt_id: null, evaluation_version: null, run_id: null, review_id: null } }
}

it('운영 요약에서 적용 원본과 이력을 먼저 보여주고 본문과 ID는 선택한 항목만 펼친다', async () => {
  const read = vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(applied(2)).mockResolvedValueOnce(saved(1))
  panel()
  const area = within(await screen.findByRole('article', { name: '현재 운영 프롬프트' }))
  expect(area.getByRole('heading', { name: candidate.name })).toBeTruthy()
  expect(area.getByText('운영 v2 사용 중')).toBeTruthy()
  expect(area.getByText(/평가 v17에서 승인한/)).toBeTruthy()
  expect(area.getByText(candidate.id).closest('[hidden]')).toBeTruthy()
  fireEvent.click(area.getByRole('button', { name: '본문 보기', expanded: false }))
  expect(area.getByText(candidate.text).closest('[hidden]')).toBeNull()
  fireEvent.click(area.getByRole('button', { name: '버전 정보' }))
  expect(area.getByText(candidate.text).closest('[hidden]')).toBeTruthy()
  expect(area.getByText(candidate.id).closest('[hidden]')).toBeNull()
  expect(area.getByText('저장 위치').nextElementSibling?.textContent).toBe('Langfuse')
  expect(area.getByText('프롬프트 ID').nextElementSibling?.textContent).toBe(servingIds[2])
  expect(area.getByRole('heading', { name: '운영 적용 정보' })).toBeTruthy()
  expect(area.getByText('적용 환경').nextElementSibling?.textContent).toBe('개발 환경 (development)')
  expect(area.getByText('원본 평가 v17 ID').nextElementSibling?.textContent).toBe(candidate.id)
  expect(area.getByText('이전 운영 v1 ID').nextElementSibling?.textContent).toBe(servingIds[1])
  expect(area.queryByText(/본문 해시|SHA-256/)).toBeNull()
  expect(area.queryByText(candidate.sha256, { exact: false })).toBeNull()
  expect(read.mock.calls.map(([version]) => version)).toEqual([undefined, 1])
})

it('운영본 비교는 직전 버전을 자동 조회하고 이력과 공유하며 복원 취소 시 포커스를 돌려준다', async () => {
  const latest = applied(4)
  latest.release.previous_version = 0
  const read = vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(applied(3))
    .mockResolvedValueOnce(applied(2)).mockResolvedValueOnce(saved(1)).mockResolvedValueOnce(latest)
  const change = vi.spyOn(api, 'changeProductionPrompt')
  panel()
  const list = within(await screen.findByRole('list', { name: '운영 프롬프트 버전 목록' }))
  const restore = await list.findByRole('button', { name: '운영 v1 복원' })
  expect(list.getAllByRole('listitem').map((row) => row.querySelector('span')?.textContent))
    .toEqual(['운영 v3 사용 중', '운영 v2', '운영 v1'])
  fireEvent.click(screen.getByRole('button', { name: '운영 버전 비교' }))
  expect(await screen.findByRole('combobox', { name: '기준 버전' })).toHaveProperty('value', 'production-3')
  expect(screen.getByRole('combobox', { name: '비교할 버전' })).toHaveProperty('value', 'production-2')
  expect(screen.getByText('현재와 본문 동일')).toBeTruthy()
  expect(screen.queryByRole('button', { name: '운영 v2 복원' })).toBeNull()
  expect(read).toHaveBeenCalledTimes(3)
  fireEvent.click(restore)
  expect(screen.getByRole('heading', { name: '복원할 프롬프트 확인' })).toBe(document.activeElement)
  expect(screen.getByText('현재 사용 중').nextElementSibling?.textContent).toContain('운영 v3')
  expect(screen.getByText('복원할 본문').nextElementSibling?.textContent).toContain('운영 v1')
  fireEvent.click(screen.getByRole('button', { name: '취소' }))
  expect(document.activeElement).toBe(restore)
  fireEvent.click(screen.getByRole('button', { name: '운영 목록 새로고침' }))
  await screen.findByText('운영 v4 사용 중')
  expect(screen.queryByText('운영 v1 복원')).toBeNull()
  expect(change).not.toHaveBeenCalled()
})

it('실제 이전 버전만 5개씩 조회하고 과거 이력 오류는 현재 버전과 분리해 재시도한다', async () => {
  const latest = applied(8)
  latest.release.previous_version = 6
  const read = vi.spyOn(api, 'getProductionPrompt').mockImplementation(async (version) => version ? saved(version) : latest)
    .mockResolvedValueOnce(latest).mockRejectedValueOnce(new api.OpsApiError('조회 실패', 503))
  panel()
  await screen.findByText('이전 운영 버전을 불러오지 못했습니다.')
  expect(screen.getByRole('button', { name: '현재 버전 수정' })).toHaveProperty('disabled', false)
  fireEvent.click(screen.getByRole('button', { name: '이전 버전 다시 불러오기' }))
  const more = await screen.findByRole('button', { name: '이전 버전 더 보기' })
  expect(read.mock.calls.map(([version]) => version)).toEqual([undefined, 6, 6, 5, 4, 3, 2])
  expect(screen.queryByRole('article', { name: '운영 v1' })).toBeNull()
  fireEvent.click(more)
  const first = within(await screen.findByRole('article', { name: '운영 v1' }))
  fireEvent.click(first.getByRole('button', { name: '버전 정보' }))
  expect(first.getByText('저장 위치').nextElementSibling?.textContent).toBe('Langfuse')
  expect(first.getByText('프롬프트 ID').nextElementSibling?.textContent).toBe(servingIds[1])
  expect(first.getByRole('link', { name: '운영 v1 승인 평가 보기' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: '이전 버전 더 보기' })).toBeNull()
  expect(screen.queryByRole('alert')).toBeNull()
})

it.each(['현재 버전 수정', '새 운영 버전 등록'])('%s은 평가 없이 변경 본문과 사유를 확인한 뒤 새 운영 버전으로만 저장한다', async (action) => {
  const next = direct(3, '근거 안내', '공고를 확인하세요.')
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(applied(2)).mockResolvedValueOnce(saved(1))
  const change = vi.spyOn(api, 'changeProductionPrompt').mockResolvedValueOnce(next)
  const register = vi.spyOn(api, 'createEvaluationPrompt')
  management([original])
  fireEvent.click(await screen.findByRole('button', { name: action }))
  const title = screen.getByRole('textbox', { name: '버전 이름' })
  const body = screen.getByRole('textbox', { name: '프롬프트 본문' })
  expect(title).toHaveProperty('value', action === '현재 버전 수정' ? candidate.name : '')
  expect(body).toHaveProperty('value', action === '현재 버전 수정' ? candidate.text : '')
  const review = screen.getByRole('button', { name: '변경 내용 확인' })
  expect(review).toHaveProperty('disabled', true)
  fireEvent.change(title, { target: { value: '  근거 안내  ' } })
  fireEvent.change(body, { target: { value: next.release.text } })
  fireEvent.click(review)
  expect(document.querySelector('pre del')?.textContent).toBe('근거를')
  expect(document.querySelector('pre ins')?.textContent).toBe('공고를')
  fireEvent.change(screen.getByLabelText('변경 사유'), { target: { value: '  ' } })
  expect(screen.getByRole('button', { name: '운영 적용 확정' })).toHaveProperty('disabled', true)
  fireEvent.click(screen.getByRole('button', { name: '다시 수정' }))
  expect(screen.getByLabelText('프롬프트 본문')).toHaveProperty('value', next.release.text)
  fireEvent.click(screen.getByRole('button', { name: '변경 내용 확인' }))
  fireEvent.change(screen.getByLabelText('변경 사유'), { target: { value: '  공고 원문 강조  ' } })
  expect(change).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '운영 적용 확정' }))
  await screen.findByText('운영 v3 사용 중')
  expect(screen.getByText(/운영에서 직접 적용/)).toBeTruthy()
  expect(screen.queryByRole('link', { name: /승인한 평가 보기/ })).toBeNull()
  expect(screen.queryByText('현재 운영 원본')).toBeNull()
  expect(change).toHaveBeenCalledExactlyOnceWith({ expected_version: 2, environment: 'development',
    direct_prompt: { name: '근거 안내', text: next.release.text }, reason: '공고 원문 강조' }, 'manager')
  expect(register).not.toHaveBeenCalled()
  await screen.findByRole('button', { name: '운영 v2 복원' })
  expect(screen.getByRole('button', { name: '서비스 기본값으로 복원' })).toBeTruthy()
})

it('직접 적용이 충돌하면 중복 요청을 막고 재조회 후 입력한 초안을 유지해 다시 검토한다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(saved(1)).mockResolvedValueOnce(applied(2)).mockResolvedValueOnce(saved(1))
  const change = vi.spyOn(api, 'changeProductionPrompt').mockRejectedValueOnce(new api.OpsApiError('변경 충돌', 409))
  panel()
  fireEvent.click(await screen.findByRole('button', { name: '현재 버전 수정' }))
  fireEvent.change(screen.getByLabelText('프롬프트 본문'), { target: { value: '작성한 내용' } })
  fireEvent.click(screen.getByRole('button', { name: '변경 내용 확인' }))
  fireEvent.change(screen.getByLabelText('변경 사유'), { target: { value: '근거 보완' } })
  fireEvent.click(screen.getByRole('button', { name: '운영 적용 확정' }))
  await screen.findByText('변경 충돌')
  expect(screen.getByRole('button', { name: '운영 적용 확정' })).toHaveProperty('disabled', true)
  fireEvent.click(screen.getByRole('button', { name: '운영 버전 다시 조회' }))
  await screen.findByText('운영 v2 사용 중')
  expect(screen.getByLabelText('프롬프트 본문')).toHaveProperty('value', '작성한 내용')
  expect(screen.queryByRole('button', { name: '운영 적용 확정' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '취소' }))
  expect(change).toHaveBeenCalledTimes(1)
})

it('프롬프트 관리에서 운영 원본과 승인 이력을 연결하고 현재·이전 운영본과 평가본의 변경 부분을 비교한다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(applied(2)).mockResolvedValueOnce(saved(1))
  const change = vi.spyOn(api, 'changeProductionPrompt')
  management([newer, original])
  const source = await screen.findByText('현재 운영 원본')
  expect(source.closest('li')?.textContent).toContain('평가 v17')
  expect(screen.getByRole('link', { name: '현재 운영 버전을 승인한 평가 보기' }).getAttribute('href')).toBe(`/ops/evaluations/${runId}`)
  expect(screen.queryByRole('button', { name: '운영 적용 검토' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '버전 비교' }))
  const area = screen.getByRole('region', { name: '프롬프트 본문 비교' })
  const left = within(area).getByRole('combobox', { name: '기준 버전' })
  const right = within(area).getByRole('combobox', { name: '비교할 버전' })
  expect(left).toHaveProperty('value', 'production-2')
  expect(right).toHaveProperty('value', newer.id)
  expect(within(area).queryByText('삭제')).toBeNull()
  expect(within(area).queryByText('추가')).toBeNull()
  expect(Array.from(area.querySelectorAll('pre'), (pre) => pre.textContent)).toEqual([original.text, newer.text])
  const highlights = Array.from(area.querySelectorAll('pre del, pre ins'))
  expect(highlights.map((part) => part.textContent)).toEqual(['근거를', '근거와 인용을'])
  expect(highlights[0].classList.contains('bg-red-100')).toBe(true)
  expect(highlights[1].classList.contains('bg-green-100')).toBe(true)
  expect(highlights.every((part) => part.classList.contains('no-underline'))).toBe(true)
  fireEvent.change(right, { target: { value: original.id } })
  expect(within(area).getByText('본문 동일')).toBeTruthy()
  expect(area.querySelector('del,ins')).toBeNull()
  await screen.findByRole('button', { name: '운영 v1 복원' })
  fireEvent.change(left, { target: { value: 'production-1' } })
  expect(area.querySelector('pre del')?.textContent).toBe('지시문')
  expect(area.querySelector('pre ins')?.textContent).toBe(original.text)
  fireEvent.change(right, { target: { value: 'production-1' } })
  expect(left).toHaveProperty('value', original.id)
  expect(right).toHaveProperty('value', 'production-1')
  expect(change).not.toHaveBeenCalled()
})

it('평가용 목록도 본문과 버전 정보를 번갈아 펼치고 현재 운영 원본과 다른 버전을 구분한다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(applied(2)).mockResolvedValueOnce(saved(1))
  const read = vi.spyOn(api, 'getDefaultEvaluationPrompt')
  management([newer, original])
  const library = within(await screen.findByRole('list', { name: '평가 프롬프트 버전 목록' }))
  const source = within(await library.findByRole('article', { name: `평가 v17 · ${original.name}` }))
  expect(source.getByText('현재 운영 원본')).toBeTruthy()
  expect(library.getAllByText('현재 운영 원본')).toHaveLength(1)
  fireEvent.click(source.getByRole('button', { name: '본문 보기', expanded: false }))
  expect(source.getByText(original.text).closest('[hidden]')).toBeNull()
  expect(source.getByText(original.id).closest('[hidden]')).toBeTruthy()
  fireEvent.click(source.getByRole('button', { name: '버전 정보' }))
  expect(source.getByText(original.text).closest('[hidden]')).toBeTruthy()
  expect(source.getByText(original.id).closest('[hidden]')).toBeNull()
  expect(source.getByText('저장 위치').nextElementSibling?.textContent).toBe('Langfuse')
  expect(source.getByText('프롬프트 ID').nextElementSibling?.textContent).toBe(original.id)
  expect(source.queryByText('운영 적용 정보')).toBeNull()
  expect(source.queryByText(/본문 해시|SHA-256/)).toBeNull()
  expect(source.queryByText(original.sha256, { exact: false })).toBeNull()
  expect(read).not.toHaveBeenCalled()
})

it('운영·평가용 내장 버전은 같은 순서로 저장 위치와 ID 유무를 표시한다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValue(saved(0))
  const read = vi.spyOn(api, 'getDefaultEvaluationPrompt')
  management([])
  for (const name of ['현재 운영 프롬프트', '내장 · 기본 프롬프트']) {
    const row = await screen.findByRole('article', { name })
    fireEvent.click(within(row).getByRole('button', { name: '버전 정보' }))
    const info = within(row).getByText('저장 위치').closest('dl')!
    expect(info.closest('[hidden]')).toBeNull()
    expect(Array.from(info.querySelectorAll('dt, dd'), (node) => node.textContent))
      .toEqual(['저장 위치', '서비스 내장', '프롬프트 ID', '없음'])
  }
  expect(read).not.toHaveBeenCalled()
})

it('ID와 버전이 같아도 본문 해시가 다르면 현재 운영 원본으로 표시하지 않는다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(applied(2)).mockResolvedValueOnce(saved(1))
  management([{ ...original, text: newer.text, sha256: newer.sha256 }])
  await screen.findByText('운영 v2 사용 중')
  const source = await screen.findByRole('article', { name: `평가 v17 · ${original.name}` })
  expect(source.textContent).not.toContain('현재 운영 원본')
  expect(source.textContent).not.toContain(newer.sha256)
})

it('기본 본문을 미리 펼치지 않아도 한 번만 조회해서 새 평가용 초안으로 복사한다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValue(saved(1))
  const read = vi.spyOn(api, 'getDefaultEvaluationPrompt').mockResolvedValue({ text: '내장 본문', sha256: 'd'.repeat(64) })
  const change = vi.spyOn(api, 'changeProductionPrompt')
  const create = vi.spyOn(api, 'createEvaluationPrompt')
  management([])
  const row = within(await screen.findByRole('article', { name: '내장 · 기본 프롬프트' }))
  expect(read).not.toHaveBeenCalled()
  fireEvent.click(row.getByRole('button', { name: '복사해 작성' }))
  expect(await screen.findByLabelText('프롬프트 본문')).toHaveProperty('value', '내장 본문')
  expect(read).toHaveBeenCalledTimes(1)
  expect(change).not.toHaveBeenCalled()
  expect(create).not.toHaveBeenCalled()
})

it('등록 버전이 하나여도 기본 프롬프트와 비교하며 조회 실패 시 재시도해 바뀐 부분만 표시한다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockRejectedValue(new api.OpsApiError('비활성화', 409, 'PROMPT_RELEASES_DISABLED'))
  const read = vi.spyOn(api, 'getDefaultEvaluationPrompt')
    .mockRejectedValueOnce(new api.OpsApiError('조회 실패', 503))
    .mockResolvedValueOnce({ text: '공고를 확인하세요.', sha256: 'd'.repeat(64) })
  management([original])
  await screen.findByText('평가 v17')
  expect(read).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '버전 비교' }))
  const area = screen.getByRole('region', { name: '프롬프트 본문 비교' })
  const retry = await within(area).findByRole('button', { name: '기본 프롬프트 다시 불러오기' })
  expect(area.querySelector('del, ins')).toBeNull()
  expect(within(area).queryByText('본문 동일')).toBeNull()
  fireEvent.click(retry)
  await within(area).findByText('공고를')
  expect(area.querySelector('pre del')?.textContent).toBe('근거를')
  expect(area.querySelector('pre ins')?.textContent).toBe('공고를')
  expect(read).toHaveBeenCalledTimes(2)
})

it('운영 변경 기능이 꺼져 있어도 평가용 프롬프트와 기존 DB 버전을 비교하고 복사할 수 있다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockRejectedValue(new api.OpsApiError('비활성화', 409, 'PROMPT_RELEASES_DISABLED'))
  const same = '공고를 확인합니다.\n'.repeat(600)
  const legacy: api.EvaluationPrompt = { ...original, source: 'legacy', version: undefined, text: same + '기존 지침' }
  management([{ ...newer, text: same + '수정 지침' }, legacy])
  await screen.findByText(/운영 프롬프트 관리가 꺼져 있습니다/)
  const item = (await screen.findByText('기존 DB 버전')).closest('li')!
  fireEvent.click(within(item).getByRole('button', { name: '버전 정보' }))
  expect(within(item).getByText('저장 위치').nextElementSibling?.textContent).toBe('기존 DB')
  expect(within(item).getByText('프롬프트 ID').nextElementSibling?.textContent).toBe(legacy.id)
  fireEvent.click(screen.getByRole('button', { name: '버전 비교' }))
  const area = screen.getByRole('region', { name: '프롬프트 본문 비교' })
  expect(area.querySelector('pre ins')?.textContent).toBe('기존 지침')
  expect(area.querySelector('pre del')?.textContent).toBe('수정 지침')
  fireEvent.click(within(item).getByText('본문 보기'))
  fireEvent.click(within(item).getByRole('button', { name: '복사해 작성' }))
  expect(screen.queryByRole('region', { name: '프롬프트 본문 비교' })).toBeNull()
  expect(screen.getByRole('textbox', { name: '프롬프트 본문' })).toHaveProperty('value', legacy.text)
  expect(screen.queryByRole('button', { name: /복원/ })).toBeNull()
})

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

it('운영 버전은 자동으로 불러오고 조회에 실패한 경우에만 재조회 버튼을 표시한다', async () => {
  const read = vi.spyOn(api, 'getProductionPrompt')
    .mockRejectedValueOnce(new api.OpsApiError('운영 버전 조회 실패', 503))
    .mockResolvedValueOnce(applied(2))
  const change = vi.spyOn(api, 'changeProductionPrompt')
  panel(true)
  expect(screen.queryByRole('button', { name: /운영 버전.*조회/ })).toBeNull()
  fireEvent.click(await screen.findByRole('button', { name: '운영 버전 다시 조회' }))
  await screen.findByText('운영 적용 완료')
  expect(screen.queryByRole('alert')).toBeNull()
  expect(screen.queryByRole('button', { name: /운영 버전.*조회/ })).toBeNull()
  expect(read).toHaveBeenCalledTimes(2)
  expect(change).not.toHaveBeenCalled()
})

it('현재 승인으로 적용한 프롬프트는 버전별 역할과 적용 기록을 먼저 보여주고 본문만 접는다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValue(applied(2))
  const change = vi.spyOn(api, 'changeProductionPrompt')
  panel(true)
  const badge = await screen.findByText('운영 적용 완료')
  expect(screen.getByRole('heading', { name: '공고 답변 운영 프롬프트' }).nextElementSibling).toBe(badge)
  expect(screen.queryByRole('button', { name: /운영 버전.*조회/ })).toBeNull()
  expect(screen.queryByText(candidate.name)).toBeNull()
  expect(screen.queryByText('적용 환경')).toBeNull()
  expect(screen.queryByText(/development/)).toBeNull()
  const evaluated = screen.getByText('평가 당시 답변 생성에 사용한 프롬프트 버전').nextElementSibling!
  const serving = screen.getByText('현재 공고 답변에 사용하는 버전').nextElementSibling!
  expect(evaluated.textContent).toContain('평가 v17')
  expect(evaluated.querySelector('code')?.textContent).toBe(candidate.id)
  expect(serving.textContent).toContain('운영 v2')
  expect(serving.querySelector('code')?.textContent).toBe(servingIds[2])
  expect(serving.nextElementSibling?.querySelector('code')?.textContent).toBe(candidate.id)
  expect(screen.getByText('원본 일치')).toBeTruthy()
  expect(screen.getByText('적용 일시').nextElementSibling?.querySelector('time')?.dateTime).toBe('2026-12-15T12:00:00Z')
  const previous = screen.getByText('이전 버전').nextElementSibling!
  expect(previous.textContent).toContain('운영 v1')
  expect(previous.querySelector('code')?.textContent).toBe(servingIds[1])
  expect(screen.getByText('적용자').nextElementSibling?.textContent).toBe('operator')
  expect(screen.getByText('변경 사유').nextElementSibling?.textContent).toBe('회귀 확인')
  expect(screen.queryByRole('link')).toBeNull()
  const review = screen.getByRole('button', { name: '운영 적용 검토', description: /평가 v17의 본문을 운영 v2에서 그대로 사용 중.*다시 적용할 필요가 없습니다.*번호와 ID를 따로 부여합니다/ })
  expect(review).toHaveProperty('disabled', true)
  const details = screen.getByRole('button', { name: '프롬프트 본문 펼치기', expanded: false })
  expect(screen.getByText(candidate.text).closest('[hidden]')).toBeTruthy()
  expect(screen.getByText('회귀 확인').closest('[hidden]')).toBeNull()
  fireEvent.click(details)
  expect(screen.getByRole('button', { name: '프롬프트 본문 접기', expanded: true })).toBe(details)
  expect(screen.getAllByText(candidate.text)).toHaveLength(1)
  expect(screen.getByText(candidate.text).closest('[hidden]')).toBeNull()
  expect(change).not.toHaveBeenCalled()
})

it('제목 옆에 프롬프트 차이를 표시하고 변경 사유 옆에서 운영 버전을 승인한 평가 상세로 연결한다', async () => {
  const data = saved(2)
  data.release.run_id = '631020a0-ec2f-47fa-b30f-953b6abc8773'
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValue(data)
  panel(true)
  const badge = await screen.findByText('프롬프트 서로 다름')
  expect(screen.getByRole('heading', { name: '공고 답변 운영 프롬프트' }).nextElementSibling).toBe(badge)
  expect(screen.queryByText(candidate.name)).toBeNull()
  expect(screen.queryByText(data.release.name)).toBeNull()
  expect(screen.getByText('평가 v17').parentElement?.querySelector('code')?.textContent).toBe(candidate.id)
  expect(screen.getByText('운영 v2').parentElement?.querySelector('code')?.textContent).toBe(data.release.prompt_id)
  const link = screen.getByRole('link', { name: '현재 운영 버전을 승인한 평가 보기' })
  expect(link.textContent).toContain('→')
  expect(link.getAttribute('href')).toBe(`/ops/evaluations/${data.release.run_id}`)
  expect(link.previousElementSibling?.textContent).toBe(data.release.reason)
  expect(link.closest('dd')).toBe(screen.getByText('변경 사유').nextElementSibling)
})

it.each([
  ['production', '운영 환경 (production)'],
  ['staging', '검증 환경 (staging)'],
  ['client-demo', 'client-demo'],
])('평가 상세에서 적용 환경(%s)은 운영 적용 검토를 열었을 때만 안내한다', async (environment, displayName) => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValue({ ...saved(2), environment })
  panel(true)
  await screen.findByText('프롬프트 서로 다름')
  expect(screen.queryByText('적용 환경')).toBeNull()
  expect(screen.queryByText(displayName, { exact: false })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '운영 적용 검토' }))
  expect(screen.getByText(/확정하면 .*에서 다음 공고 답변부터/).textContent).toContain(displayName)
  fireEvent.click(screen.getByRole('button', { name: '취소' }))
  expect(screen.queryByText(displayName, { exact: false })).toBeNull()
})

it.each([
  { run_id: 'e107f6d0-3aa9-43f7-87bd-6321f3cc5605' },
  { review_id: 99 },
  { evaluation_version: 18 },
  { source_prompt_id: '713580a6-c1b0-480d-b386-ab96bdf6c6e8' },
  { source_prompt_id: null },
])('본문만 같고 승인 출처가 다르면 적용 완료로 표시하지 않는다 (%o)', async (source) => {
  const data = applied(2)
  data.release = { ...data.release, ...source }
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValue(data)
  panel(true)
  await screen.findByText('본문 동일')
  expect(screen.queryByText(candidate.name)).toBeNull()
  expect(screen.queryByText('운영 적용 완료')).toBeNull()
  if ('source_prompt_id' in source) {
    expect(screen.queryByText('원본 일치')).toBeNull()
    expect(screen.getAllByText(candidate.id)).toHaveLength(1)
    if (source.source_prompt_id) expect(screen.getByText(source.source_prompt_id)).toBeTruthy()
    else expect(screen.getByText(/확인 불가/)).toBeTruthy()
  }
  expect(screen.getByRole('button', { name: '운영 적용 검토', description: /다시 적용할 필요가 없습니다/ })).toHaveProperty('disabled', true)
  fireEvent.click(screen.getByRole('button', { name: '프롬프트 본문 펼치기' }))
  expect(screen.getAllByText(candidate.text)).toHaveLength(1)
  if ('run_id' in source) {
    expect(screen.getByText('원본 일치')).toBeTruthy()
    expect(screen.getByText(/다른 평가에서 적용한 프롬프트/)).toBeTruthy()
    expect(screen.getByRole('link', { name: '현재 운영 버전을 승인한 평가 보기' }).getAttribute('href')).toBe(`/ops/evaluations/${source.run_id}`)
  }
})

it('이름은 달라도 기본값과 본문이 같으면 이름을 생략하고 중복 적용을 막는다', async () => {
  const data = saved(0, 'c')
  data.release = { ...data.release, text: candidate.text, created_at: null, reason: null, actor: null }
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValue(data)
  panel(true)
  await screen.findByText('본문 동일')
  expect(screen.queryByText(candidate.name)).toBeNull()
  expect(screen.queryByText(data.release.name)).toBeNull()
  expect(screen.queryByText('운영 적용 완료')).toBeNull()
  expect(screen.queryByText('운영 v0')).toBeNull()
  expect(screen.queryByText('원본 프롬프트 ID')).toBeNull()
  expect(screen.getByText('서비스 기본값').parentElement?.querySelector('code')).toBeNull()
  expect(screen.getByRole('button', { name: '운영 적용 검토' })).toHaveProperty('disabled', true)
  fireEvent.click(screen.getByRole('button', { name: '프롬프트 본문 펼치기' }))
  expect(screen.getAllByText(candidate.text)).toHaveLength(1)
})

it('같은 평가에서 나온 운영 버전을 복원하면 직접 적용과 구분한다', async () => {
  const data = applied(4)
  data.release.restored_version = 2
  data.release.restored_prompt_id = servingIds[2]
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValue(data)
  panel(true)
  await screen.findByText('복원 후 운영 중')
  expect(screen.queryByText('운영 적용 완료')).toBeNull()
  expect(screen.getByText('운영 v4')).toBeTruthy()
  expect(screen.getByRole('button', { name: '운영 적용 검토' })).toHaveProperty('disabled', true)
  expect(screen.getByText('복원한 버전').nextElementSibling?.textContent).toContain('운영 v2')
  expect(screen.getByText('복원한 버전').nextElementSibling?.querySelector('code')?.textContent).toBe(servingIds[2])
  expect(screen.getByText('이전 버전').nextElementSibling?.textContent).toContain('운영 v3')
  expect(screen.getByText('이전 버전').nextElementSibling?.querySelector('code')?.textContent).toBe(servingIds[3])
})

it('승인한 버전과 운영 환경을 확인하고 사유와 함께 확정해야 변경한다', async () => {
  const initial = saved(0)
  initial.release.created_at = null
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValue(initial)
  const change = vi.spyOn(api, 'changeProductionPrompt').mockResolvedValue(applied(1))
  panel(true)
  expect(screen.getByRole('button', { name: '운영 적용 검토' })).toHaveProperty('disabled', true)
  await screen.findByText('프롬프트 서로 다름')
  expect(screen.getByText('평가 v17')).toBeTruthy()
  expect(screen.getByText('서비스 기본값')).toBeTruthy()
  expect(screen.queryByText('현재 운영 버전의 적용 기록')).toBeNull()
  expect(screen.queryByText(candidate.name)).toBeNull()
  expect(screen.queryByText(/development/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '두 프롬프트 본문 비교 펼치기' }))
  expect(screen.getByText('평가 당시 답변 생성에 사용한 본문 · 평가 v17').nextElementSibling?.textContent).toBe(candidate.text)
  expect(screen.getByText('현재 사용하는 본문 · 서비스 기본값').nextElementSibling?.textContent).toBe('지시문')
  expect(screen.getByText('지시문')).toBeTruthy()
  expect(screen.getByText(candidate.text)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '운영 적용 검토' }))
  expect(screen.getByText(`‘${candidate.name}’ (평가 v17) 적용 검토`)).toBeTruthy()
  expect(screen.getByText(/확정하면 개발 환경 \(development\)에서/)).toBeTruthy()
  expect(screen.getByText('운영 적용 확정')).toHaveProperty('disabled', true)
  expect(change).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('변경 사유'), { target: { value: '  검토 완료  ' } })
  fireEvent.click(screen.getByText('운영 적용 확정'))
  await screen.findByText('운영 적용 완료')
  expect(screen.queryByText(/development/)).toBeNull()
  expect(screen.getByRole('button', { name: '프롬프트 본문 펼치기', expanded: false })).toBeTruthy()
  expect(screen.getByRole('button', { name: '운영 적용 검토' })).toHaveProperty('disabled', true)
  expect(screen.queryByLabelText('변경 사유')).toBeNull()
  expect(change).toHaveBeenCalledWith({ expected_version: 0, environment: 'development', run_id: runId,
    review_id: 8, target_sha256: candidate.sha256, reason: '검토 완료' }, 'manager')
})

it('이전 운영 버전으로 복원하고 새 운영 번호를 표시한다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(applied(2)).mockResolvedValueOnce(saved(1, 'b'))
  const change = vi.spyOn(api, 'changeProductionPrompt').mockResolvedValue(saved(3, 'b'))
  management([original])
  await screen.findByRole('list', { name: '운영 프롬프트 버전 목록' })
  fireEvent.click(screen.getByRole('button', { name: '버전 비교' }))
  expect(screen.getByText('현재 운영 원본')).toBeTruthy()
  fireEvent.click(await screen.findByText('운영 v1 복원'))
  expect(screen.getByText('복원 확정')).toHaveProperty('disabled', true)
  fireEvent.change(screen.getByLabelText('변경 사유'), { target: { value: '인용 누락' } })
  fireEvent.click(screen.getByText('복원 확정'))
  await screen.findByText('운영 v3 사용 중')
  expect(screen.getByRole('article', { name: '운영 v2' })).toBeTruthy()
  expect(screen.getByRole('combobox', { name: '기준 버전' })).toHaveProperty('value', 'production-3')
  expect(screen.queryByText('현재 운영 원본')).toBeNull()
  expect(change).toHaveBeenCalledWith({ expected_version: 2, environment: 'development', restore_version: 1,
    target_sha256: 'b'.repeat(64), reason: '인용 누락' }, 'manager')
})

it('기본값 복원 중 다른 관리자가 먼저 바꾸면 재조회 전까지 재전송하지 않는다', async () => {
  vi.spyOn(api, 'getProductionPrompt').mockResolvedValueOnce(saved(1)).mockResolvedValueOnce(saved(0, 'd'))
    .mockResolvedValueOnce(saved(2)).mockResolvedValueOnce(saved(1))
  const change = vi.spyOn(api, 'changeProductionPrompt').mockRejectedValue(new api.OpsApiError('변경 충돌', 409))
  panel()
  fireEvent.click(await screen.findByText('서비스 기본값으로 복원'))
  fireEvent.change(await screen.findByLabelText('변경 사유'), { target: { value: '기본값 복원' } })
  fireEvent.click(screen.getByText('복원 확정'))
  await screen.findByText('변경 충돌')
  expect(screen.getByText('복원 확정')).toHaveProperty('disabled', true)
  expect(change).toHaveBeenCalledWith(expect.objectContaining({ restore_version: 0 }), 'manager')
  fireEvent.click(screen.getByRole('button', { name: '운영 버전 다시 조회' }))
  await waitFor(() => expect(screen.queryByText('복원 확정')).toBeNull())
  await screen.findByText('운영 v2 사용 중')
  expect(screen.queryByRole('button', { name: /운영 버전.*조회/ })).toBeNull()
  expect(change).toHaveBeenCalledTimes(1)
})
