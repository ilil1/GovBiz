// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'
import { PromptExperimentPage } from './PromptExperimentPage'

vi.mock('../../../data/api/supportProgramCatalogApi', () => ({
  browseSupportProgramsApi: async () => ({ programs: [{ sourceCode: 'BIZINFO', id: 'P1', title: '제조 지원' }], totalPages: 1 }),
}))

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const fingerprint = '1'.repeat(64)
const program = { source: 'BIZINFO:P1', title: '제조 지원', url: 'https://www.bizinfo.go.kr/example', sha256: fingerprint }
const prompt = { id: 'improved', name: '인용 지침', version: 2, created_at: '2026-12-01', source: 'langfuse', text: '인용하세요.', sha256: fingerprint }
const plan = {
  sources: [program], model: 'answer', judge_model: 'judge', cases: 4, datasets: 1, repeats: 1,
  prompts: [{ name: '기본', sha256: '0'.repeat(64) }, prompt],
  preparation_calls: 2, usage: { calls: 58, input_tokens: 1900544, output_tokens: 120000 }, plan_hash: 'hash',
}
const material = { ...program, error: null, questions: [
  { type: 'eligibility', question: '스마트공장을 구축한 기업도 신청할 수 있나요?', answer: '구축한 중소기업이 대상입니다.',
    facts: ['스마트공장 구축'], forbidden: ['대기업도 신청 가능'], evidence: [{ chunk: 1, quote: '스마트공장을 구축한 중소기업' }] },
] }
function stub() {
  const requests: Array<Record<string, unknown>> = []
  const result = {
    id: '', state: 'COMPLETED', created_at: '2026-12-01', plan: { ...plan, materials: [material] }, complete: 1,
    pairs: [{ before: 'b', after: 'a', statuses: ['COMPLETED', 'COMPLETED'], errors: ['', ''], dataset: 'dataset', repeat: 1 }],
    metrics: [{ key: 'facts', before: 0.5, after: 0.75, delta: 0.25, measured: 4, total: 5 }],
    wins: { before: 0, after: 2, tie: 1, uncertain: 1 }, cases: [],
  }
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    const body = options.body && JSON.parse(String(options.body))
    const path = url.replace('/api/v1/ops/', '')
    const reply = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
    if (path === 'session') return reply({ user: { id: 'owner', username: 'owner' }, csrf_token: 'token', live_enabled: true })
    if (path === 'prompts') return reply({ prompts: [prompt] })
    if (path === 'experiments/source') return reply({ ...program, token: 'signed', characters: 1234 })
    if (path === 'experiments/preview') {
      expect(body.sources).toEqual(['signed'])
      expect(body.confirm_paid_run).toBeUndefined()
      return reply(plan)
    }
    if (path === 'experiments' && options.method === 'POST') {
      requests.push(body)
      result.id = body.request_id
      if (requests.length === 1) return reply({ detail: '응답 유실' }, 503)
      return reply(result)
    }
    if (path === 'experiments/' + result.id) return reply(result)
    return reply({ models: ['answer', 'judge'], experiments: [] })
  }))
  return requests
}

it('공식 공고 선택 후 별도로 동의하며 응답 유실 시 같은 요청으로 재시도한다', async () => {
  const requests = stub()
  render(<MemoryRouter><PromptExperimentPage owner="owner" liveEnabled onExpired={vi.fn()} /></MemoryRouter>)
  fireEvent.click(screen.getByText('공고 자동 선택'))
  await screen.findByText('제조 지원')
  expect(screen.getByText('본문 1,234자')).toBeTruthy()
  expect(screen.queryByText('기대 답변')).toBeNull()
  await screen.findAllByText(/인용 지침/)
  fireEvent.change(screen.getByLabelText('변경 후'), { target: { value: 'improved' } })
  fireEvent.click(screen.getByText('예상 사용량 확인'))
  await screen.findByText(/최대 58회 호출/)
  expect(requests).toHaveLength(0)
  expect((screen.getByText('자동 비교 시작') as HTMLButtonElement).disabled).toBe(true)
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.change(screen.getByLabelText('반복 횟수'), { target: { value: '2' } })
  expect(screen.queryByText('자동 비교 시작')).toBeNull()
  fireEvent.change(screen.getByLabelText('반복 횟수'), { target: { value: '1' } })
  fireEvent.click(screen.getByText('예상 사용량 확인'))
  fireEvent.click(await screen.findByRole('checkbox'))
  fireEvent.click(screen.getByText('자동 비교 시작'))
  await screen.findByRole('alert')
  fireEvent.click(screen.getByText('자동 비교 시작'))
  await waitFor(() => expect(requests).toHaveLength(2))
  expect(requests[0]).toEqual(requests[1])
  expect(requests[1]).toMatchObject({ before: null, after: 'improved', judge_model: 'judge', confirm_paid_run: true, plan_hash: 'hash' })
  expect(await screen.findByText('+25.0%p')).toBeTruthy()
  expect(screen.getByText('4 / 5')).toBeTruthy()
  expect(screen.getByText('판정 불일치')).toBeTruthy()
  fireEvent.click(screen.getByText('제조 지원 · 4문항 통과'))
  expect(screen.getByText(/구축한 중소기업이 대상입니다/)).toBeTruthy()
  expect(screen.getByText('핵심 조건')).toBeTruthy()
  expect(screen.getByText(/대기업도 신청 가능/)).toBeTruthy()
  expect(screen.getByText('문단 2 · 스마트공장을 구축한 중소기업')).toBeTruthy()
})

it.each(['RUNNING', 'FAILED'])('문항 준비 %s 상태에서 비교 점수를 표시하지 않는다', async (state) => {
  const failed = state === 'FAILED'
  const result = {
    id: 'x', state, created_at: '2026-12-01', complete: 0, pairs: [], metrics: [], wins: null, cases: [],
    plan: { ...plan, preparation_calls_used: 1, ...(failed && {
      preparation_error: 'NO_VALID_DOCUMENT', materials: [{ ...program, error: 'EVIDENCE', questions: [] }],
    }) },
  }
  vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
    url.endsWith('/experiments/x') ? result : { models: ['answer'], experiments: [] },
  ))))
  render(<MemoryRouter initialEntries={['/ops/experiments?id=x']}>
    <PromptExperimentPage owner="owner" liveEnabled onExpired={vi.fn()} />
  </MemoryRouter>)
  expect(await screen.findByText(failed ? /제외 · 원문 인용 불일치/ : /생성·검증 호출 1회/)).toBeTruthy()
  expect(screen.queryByText(/쌍 완료/)).toBeNull()
  expect(screen.queryByRole('table')).toBeNull()
})
