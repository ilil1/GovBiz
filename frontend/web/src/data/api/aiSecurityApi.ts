import { z } from 'zod'
import { getCoreApiBaseUrl } from './coreApiConfig'
import { coreFetch } from './coreFetch'

const feature = z.enum(['GOV_AGENT', 'SEARCH', 'EVIDENCE', 'ASSISTANT', 'APPLICATION', 'COMBINATION', 'INDEX', 'OTHER'])
const stage = z.enum(['INPUT', 'DOCUMENT', 'TOOL_CALL', 'TOOL', 'OUTPUT'])
const task = z.enum(['SAVED_PROGRAMS', 'COMPANY_PROFILE', 'PARTNER_MATCH'])
const blockingEngine = z.enum(['NEMO', 'PRESIDIO', 'GOVBIZ'])
const eventType = z.enum(['BLOCK', 'DETECTION'])
const verdict = z.enum(['CONFIRMED', 'FALSE_POSITIVE', 'DEFERRED'])
const count = z.number().int().nonnegative()
const reasons = z.strictObject({
  INSTRUCTION: count, CREDENTIAL: count, PERSONAL: count, POLICY: count,
  TOOL_NOT_ALLOWED: count.optional(), INVALID_ARGS: count.optional(),
  INTENT_MISMATCH: count.optional(), MISSING_CALL_ID: count.optional(), DUPLICATE_CALL: count.optional(),
  RESULT_ID_ERROR: count.optional(), DUPLICATE_RESULT: count.optional(), NAME_MISMATCH: count.optional(),
})
const reason = reasons.keyof()
const id = z.string().regex(/^[1-9][0-9]*$/)
const timestamp = z.iso.datetime({ offset: true })
const totals = z.object({ checks: count, blocked: count })
const event = z.object({
  id, occurredAt: timestamp, feature, stage, task: task.nullish(), reason, engine: blockingEngine.or(z.literal('CHEEZONE')),
  eventType: eventType.optional(), scoreBps: count.max(10000).nullish(),
  traceId: z.string().regex(/^[0-9a-f]{32}$/).nullable(),
  version: count, verdict: verdict.nullable(),
})
const review = z.object({ version: count, verdict, reviewerId: id, reviewedAt: timestamp })
const reviewContext = z.object({
  question: z.string().max(480).nullish(),
  answer: z.string().max(960).nullish(),
  noticeExcerpt: z.string().max(1600).nullish(),
  answerState: z.enum(['GENERATED', 'BLOCKED', 'NOT_GENERATED', 'UNAVAILABLE']).nullable(),
})
const overview = z.object({
  daily: z.array(totals.extend({ date: z.iso.date() })),
  stages: z.record(stage, totals),
  tasks: z.record(task, totals).optional(),
  features: z.record(feature, totals),
  reasons,
  protection: z.object({
    nemoChecks: count, presidioChecks: count, jointChecks: count.nullish(), masked: count, blocks: z.record(blockingEngine, count),
    privacy: z.object({
      inputMasked: count, person: count, address: count, bankAccount: count,
      email: count.optional(), phone: count.optional(), residentNumber: count.optional(), businessNumber: count.optional(),
    }).optional(),
    cheezone: z.object({
      checks: count, elapsedMs: count, incomplete: count, detections: count,
      unreviewed: count, verdicts: z.record(verdict, count),
    }).optional(),
  }),
  verdicts: z.record(verdict, count),
  unreviewed: count,
  lastReceivedAt: timestamp.nullable(),
  events: z.array(event),
  matching: count,
  page: z.number().int().positive(),
  pageSize: z.number().int().positive(),
})

export type SecurityOverview = z.infer<typeof overview>
export type SecurityEvent = z.infer<typeof event>
export type SecurityReview = z.infer<typeof review>
export type SecurityReviewContext = z.infer<typeof reviewContext>
export type SecurityVerdict = SecurityReview['verdict']
export type SecurityFilters = {
  eventType?: SecurityEvent['eventType']
  feature?: SecurityEvent['feature']
  stage?: SecurityEvent['stage']
  task?: NonNullable<SecurityEvent['task']>
  reason?: SecurityEvent['reason']
  review?: SecurityVerdict | 'PENDING'
}

export class SecurityApiError extends Error {
  readonly status: number
  constructor(status: number) {
    super('AI 보안 모니터링 요청 실패')
    this.status = status
  }
}

async function request(path: string, onExpired: () => void, options: RequestInit) {
  const response = await coreFetch(getCoreApiBaseUrl() + '/api/v1/admin/ai-security/' + path, {
    credentials: 'include', cache: 'no-store', ...options,
  })
  if (response.status === 401 || response.status === 403) onExpired()
  if (!response.ok) throw new SecurityApiError(response.status)
  return response
}

export async function getSecurityOverview(
  query: { days: number; end: string; page: number; filters: SecurityFilters },
  signal: AbortSignal,
  onExpired: () => void,
) {
  const params = new URLSearchParams({ days: String(query.days), page: String(query.page) })
  if (query.end) params.set('end', query.end)
  for (const [key, value] of Object.entries(query.filters)) if (value) params.set(key, value)
  const response = await request('overview?' + params, onExpired, { signal })
  const data = overview.parse(await response.json())
  const checks = data.daily.reduce((n, day) => n + day.checks, 0)
  const blocked = data.daily.reduce((n, day) => n + day.blocked, 0)
  const { nemoChecks, presidioChecks, jointChecks, masked, blocks, cheezone } = data.protection
  const { privacy } = data.protection
  const r = data.reasons
  const nemoCalls = (r.TOOL_NOT_ALLOWED ?? 0) + (r.INVALID_ARGS ?? 0) + (r.INTENT_MISMATCH ?? 0)
  const callIds = (r.MISSING_CALL_ID ?? 0) + (r.DUPLICATE_CALL ?? 0)
  const replies = (r.RESULT_ID_ERROR ?? 0) + (r.DUPLICATE_RESULT ?? 0) + (r.NAME_MISMATCH ?? 0)
  const inputMasked = privacy?.inputMasked ?? 0
  const modelChecks = cheezone?.checks ?? 0
  const detectionList = query.filters.eventType === 'DETECTION'
  if ((detectionList && !cheezone) || (cheezone && (
    modelChecks + cheezone.incomplete > Math.min(nemoChecks, checks - blocked)
    || cheezone.detections > modelChecks || (!modelChecks && cheezone.elapsedMs !== 0)
    || Object.values(cheezone.verdicts).reduce((n, v) => n + v, cheezone.unreviewed) !== cheezone.detections
  )) || data.events.some(item => detectionList
    ? item.eventType !== 'DETECTION' || item.engine !== 'CHEEZONE' || item.scoreBps == null
    : item.eventType === 'DETECTION' || item.engine === 'CHEEZONE' || item.scoreBps != null)) {
    throw new Error('CheezOne 탐지 집계 불일치')
  }
  const taskCounts = Object.values(data.tasks ?? {})
  const { TOOL_CALL, TOOL } = data.stages
  if (taskCounts.some(row => row.blocked > row.checks)
    || taskCounts.reduce((n, row) => n + row.checks, 0) > TOOL_CALL.checks + TOOL.checks
    || taskCounts.reduce((n, row) => n + row.blocked, 0) > TOOL_CALL.blocked + TOOL.blocked
    || data.events.some(item => (query.filters.task && item.task !== query.filters.task)
      || (item.task && (item.feature !== 'ASSISTANT' || !['TOOL_CALL', 'TOOL'].includes(item.stage))))) {
    throw new Error('복합 질문의 작업별 검사 집계 불일치')
  }
  const consistent = [data.daily, Object.values(data.features), Object.values(data.stages)].every(rows =>
    rows.every(row => row.blocked <= row.checks)
    && rows.reduce((n, row) => n + row.checks, 0) === checks
    && rows.reduce((n, row) => n + row.blocked, 0) === blocked,
  )
  if (!consistent || data.daily.length !== query.days
    || nemoChecks > checks || presidioChecks > checks || masked > presidioChecks
    || (jointChecks != null && (jointChecks < modelChecks || jointChecks > Math.min(nemoChecks, presidioChecks + modelChecks)
      || nemoChecks - jointChecks > checks - presidioChecks))
    || blocks.NEMO > nemoChecks || blocks.PRESIDIO + masked > presidioChecks
    || nemoCalls + callIds > data.stages.TOOL_CALL.blocked || replies > data.stages.TOOL.blocked
    || nemoCalls + replies > blocks.NEMO || callIds > blocks.GOVBIZ
    || blocks.GOVBIZ + blocks.NEMO + blocks.PRESIDIO !== blocked
    || inputMasked > masked || inputMasked > data.stages.INPUT.checks - data.stages.INPUT.blocked
    || (privacy && Object.values(privacy).some(value => value != null && value > presidioChecks))
    || masked - inputMasked > data.stages.TOOL.checks - data.stages.TOOL.blocked
    || Object.values(data.reasons).reduce((n, v) => n + v, 0) !== blocked
    || Object.values(data.verdicts).reduce((n, v) => n + v, data.unreviewed) !== blocked) {
    throw new Error('보안 검사 집계 불일치')
  }
  return data
}

export async function getSecurityReviews(eventId: string, signal: AbortSignal, onExpired: () => void) {
  const response = await request('events/' + eventId + '/reviews', onExpired, { signal })
  return z.array(review).parse(await response.json())
}

export async function getSecurityContext(eventId: string, signal: AbortSignal, onExpired: () => void) {
  const response = await request('events/' + eventId + '/context', onExpired, { signal })
  return reviewContext.parse(await response.json())
}

export async function saveSecurityReview(
  event: SecurityEvent, verdict: SecurityVerdict, onExpired: () => void,
) {
  await request('events/' + event.id + '/reviews', onExpired, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ expectedVersion: event.version, verdict }),
  })
}
