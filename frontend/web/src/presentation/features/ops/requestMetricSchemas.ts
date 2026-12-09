import { z } from 'zod'

const count = z.number().int().nonnegative()
const upper = z.number().finite().nonnegative().nullable()
const featureSchema = z.object({
  feature: z.string().min(1), total: count, success: count, accepted: count, clientErrors: count,
  serverErrors: count, other: count, latencySamples: count, p50UpperMs: upper, p95UpperMs: upper,
}).refine((row) => row.total === row.success + row.accepted + row.clientErrors + row.serverErrors + row.other
  && row.latencySamples <= row.total)
export const responseSchema = z.object({ from: z.iso.date(), to: z.iso.date(), scope: z.literal('core-http-requests'), features: z.array(featureSchema) })
export const dailySchema = z.object({ from: z.iso.date(), to: z.iso.date(), scope: z.literal('core-http-requests'), days: z.array(z.object({ date: z.iso.date(), features: z.array(featureSchema) })) })
  .refine((data) => new Set(data.days.map((day) => day.date)).size === data.days.length
    && data.days.every((day) => day.date >= data.from && day.date <= data.to && day.features.length > 0
      && new Set(day.features.map((feature) => feature.feature)).size === day.features.length))

export const labels: Record<string, string> = {
  AI_SEARCH: '공고 검색', EVIDENCE_QUESTION: '공고 근거 답변', SEARCH_CONVERSATION: '검색 대화',
  ASSISTANT: 'AI 도우미', GOV_AGENT: '관리자 에이전트', APPLICATION_DISCOVERY: '신청 양식 탐색',
  APPLICATION_SECTION: '신청서 문항 작성', APPLICATION_DOCUMENT: '신청 문서 생성', COMBINATION_REVIEW: '중복 지원 검토',
}
export const requestToTrace: Record<string, string> = { AI_SEARCH: 'search.total', EVIDENCE_QUESTION: 'evidence.total', ASSISTANT: 'assistant.total', COMBINATION_REVIEW: 'combination.total' }
