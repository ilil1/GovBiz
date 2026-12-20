import { afterEach, describe, expect, it, vi } from 'vitest'

import type { AssistantQuestion } from '../../../domain/repositories/AssistantRepository'
import { AssistantRepositoryImpl } from '../../repositories/AssistantRepositoryImpl'
import { askAssistantApi, AssistantApiError } from '../assistantApi'

afterEach(() => {
  vi.unstubAllGlobals()
})

const question: AssistantQuestion = {
  message: '점수가 무슨 뜻이야?',
  history: [{ role: 'ASSISTANT', content: '무엇을 도와드릴까요?' }],
  context: { route: '/', programSelected: false },
  helpEntries: [{
    id: 'search-score-meaning', title: '점수는 무엇을 뜻하나요', question: '점수는 무슨 뜻인가요?',
    summary: '점수는 검색어와 공고의 관련도입니다.', body: ['점수는 순서를 정하는 값입니다.'], limitation: null,
    audience: 'public', status: 'available', action: { label: '검색 화면 열기', to: '/app/chat' },
  }],
}
const answer = {
  intent: 'PRODUCT_HELP', answer: '점수는 관련도입니다.', citations: ['search-score-meaning'],
  clarificationQuestion: null, searchQuery: null, accountTopic: null, navigation: { label: '검색 화면 열기', to: '/app/chat' }, cards: [],
}

describe('askAssistantApi', () => {
  it('복합 질문 응답을 작업별 줄바꿈과 함께 읽는다', async () => {
    const multi = { ...answer, intent: 'MULTI_TASK', answer: '관심 공고 · 2건\n파트너 검색 · 1건', navigation: null, citations: [] }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(multi)))
    await expect(askAssistantApi(question)).resolves.toEqual(multi)
  })

  it('posts the question with cookies and validates the intent answer', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(answer))
    vi.stubGlobal('fetch', fetchMock)

    await expect(askAssistantApi(question)).resolves.toEqual(answer)

    const [requestUrl, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(new URL(requestUrl).pathname).toBe('/api/v1/assistant/messages')
    expect(init.method).toBe('POST')
    expect(init.credentials).toBe('include')
    expect(JSON.parse(String(init.body))).toEqual(question)
  })

  it('rejects answers whose navigation is not an absolute path or whose intent is unknown', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({ ...answer, navigation: { label: '열기', to: 'https://evil.example' } })))
    await expect(askAssistantApi(question)).rejects.toThrow()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({ ...answer, intent: 'ELIGIBILITY' })))
    await expect(askAssistantApi(question)).rejects.toThrow()
  })

  it('accepts agent cards with internal detail routes and rejects other card routes', async () => {
    const card = { kind: 'RECRUITMENT', id: '21', title: 'AI 실증 참여기관 구합니다', subtitle: null, reason: '지역이 맞아요.', quote: null, to: '/app/partners/detail?recruitmentId=21' }
    const agentAnswer = { ...answer, intent: 'PARTNER_MATCH', citations: [], navigation: { label: '파트너 모집 열기', to: '/app/partners' }, cards: [card] }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(agentAnswer)))
    await expect(askAssistantApi(question)).resolves.toEqual(agentAnswer)
    for (const to of ['https://evil.example/x', '/login', '/app/partners/detail?next=<script>']) {
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({ ...agentAnswer, cards: [{ ...card, to }] })))
      await expect(askAssistantApi(question)).rejects.toThrow()
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({ ...agentAnswer, cards: Array(6).fill(card) })))
    await expect(askAssistantApi(question)).rejects.toThrow()
  })

  it('surfaces the problem code and retry seconds of a failed response', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(problemResponse(429, 'SUPPORT_PROGRAM_RATE_LIMITED', { retryAfterSeconds: 12 })))
    const error = await askAssistantApi(question).catch((thrown: unknown) => thrown)
    expect(error).toBeInstanceOf(AssistantApiError)
    expect((error as AssistantApiError).status).toBe(429)
    expect((error as AssistantApiError).code).toBe('SUPPORT_PROGRAM_RATE_LIMITED')
    expect((error as AssistantApiError).retryAfterSeconds).toBe(12)
  })
})

describe('AssistantRepositoryImpl', () => {
  it('maps rate limits and AI failures to outcomes and rethrows other errors', async () => {
    const repository = new AssistantRepositoryImpl()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(answer)))
    await expect(repository.ask(question)).resolves.toEqual({ outcome: 'answered', answer })

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(problemResponse(429, 'SUPPORT_PROGRAM_RATE_LIMITED', { retryAfterSeconds: 5 })))
    await expect(repository.ask(question)).resolves.toEqual({ outcome: 'rate-limited', retryAfterSeconds: 5 })

    for (const status of [502, 503, 504]) {
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(problemResponse(status, 'AI_SERVICE_UNAVAILABLE')))
      await expect(repository.ask(question)).resolves.toEqual({ outcome: 'unavailable' })
    }

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(problemResponse(400, null)))
    await expect(repository.ask(question)).rejects.toBeInstanceOf(AssistantApiError)
  })
})

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function problemResponse(status: number, code: string | null, extra: Record<string, unknown> = {}) {
  return new Response(JSON.stringify({ status, code, ...extra }), { status, headers: { 'Content-Type': 'application/problem+json' } })
}


describe('도우미 공고 카드 식별자 계약', () => {
  const card = { kind: 'PROGRAM', id: 'BIZINFO:PBLN_1', title: '지원사업 공고', subtitle: null, reason: '저장한 공고입니다.', quote: null,
    to: '/app/support-programs/detail?sourceCode=BIZINFO&sourceProgramId=PBLN_1' }

  it.each(['공고:2026~추가 모집', '가'.repeat(255), '😀'.repeat(255)])('공고 목록에서 허용하는 원본 ID %s를 카드에서도 허용한다', async (sourceProgramId) => {
    const sourceCode = 'A'.repeat(64)
    const id = `${sourceCode}:${sourceProgramId}`
    const to = `/app/support-programs/detail?sourceCode=${sourceCode}&sourceProgramId=${encodeURIComponent(sourceProgramId)}`
    const payload = { ...answer, intent: 'SAVED_PROGRAMS_QUESTION', cards: [{ ...card, id, to }] }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(payload)))
    await expect(askAssistantApi(question)).resolves.toEqual(payload)
  })

  it.each(['bizinfo:ID', 'BIZINFO:', 'BIZINFO: ID', 'BIZINFO:ID ', `BIZINFO:${'가'.repeat(256)}`, 'BIZINFO:bad\u200bID'])('잘못된 복합 식별자 %s는 계속 거부한다', async (id) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({ ...answer, cards: [{ ...card, id }] })))
    await expect(askAssistantApi(question)).rejects.toThrow()
  })
})
