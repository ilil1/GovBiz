import { z } from 'zod'
import { getCoreApiBaseUrl } from './coreApiConfig'
import { coreFetch } from './coreFetch'

const feature = z.enum(['GOV_AGENT', 'SEARCH', 'EVIDENCE', 'ASSISTANT', 'APPLICATION', 'COMBINATION', 'INDEX', 'OTHER'])
const stage = z.enum(['INPUT', 'DOCUMENT', 'TOOL_CALL', 'TOOL', 'OUTPUT'])
const reason = z.enum(['INSTRUCTION', 'CREDENTIAL', 'PERSONAL', 'POLICY'])
const engine = z.enum(['NEMO', 'PRESIDIO', 'GOVBIZ'])
const verdict = z.enum(['CONFIRMED', 'FALSE_POSITIVE', 'DEFERRED'])
const count = z.number().int().nonnegative()
const id = z.string().regex(/^[1-9][0-9]*$/)
const timestamp = z.iso.datetime({ offset: true })
const totals = z.object({ checks: count, blocked: count })
const event = z.object({
  id, occurredAt: timestamp, feature, stage, reason, engine,
  traceId: z.string().regex(/^[0-9a-f]{32}$/).nullable(),
  version: count, verdict: verdict.nullable(),
})
const review = z.object({ version: count, verdict, reviewerId: id, reviewedAt: timestamp })
const overview = z.object({
  daily: z.array(totals.extend({ date: z.iso.date() })),
  stages: z.record(stage, totals),
  features: z.record(feature, totals),
  reasons: z.record(reason, count),
  protection: z.object({
    nemoChecks: count, presidioChecks: count, jointChecks: count.nullish(), masked: count, blocks: z.record(engine, count),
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
export type SecurityVerdict = SecurityReview['verdict']
export type SecurityFilters = {
  feature?: SecurityEvent['feature']
  stage?: SecurityEvent['stage']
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
  query: { days: 7 | 30; end: string; page: number; filters: SecurityFilters },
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
  const { nemoChecks, presidioChecks, jointChecks, masked, blocks } = data.protection
  const consistent = [data.daily, Object.values(data.features), Object.values(data.stages)].every(rows =>
    rows.every(row => row.blocked <= row.checks)
    && rows.reduce((n, row) => n + row.checks, 0) === checks
    && rows.reduce((n, row) => n + row.blocked, 0) === blocked,
  )
  if (!consistent || data.daily.length !== query.days
    || nemoChecks > checks || presidioChecks > checks || masked > presidioChecks
    || (jointChecks != null && (jointChecks > Math.min(nemoChecks, presidioChecks)
      || nemoChecks - jointChecks > checks - presidioChecks))
    || blocks.NEMO > nemoChecks || blocks.PRESIDIO + masked > presidioChecks
    || blocks.GOVBIZ + blocks.NEMO + blocks.PRESIDIO !== blocked
    || masked > data.stages.TOOL.checks - data.stages.TOOL.blocked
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

export async function saveSecurityReview(
  event: SecurityEvent, verdict: SecurityVerdict, onExpired: () => void,
) {
  await request('events/' + event.id + '/reviews', onExpired, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ expectedVersion: event.version, verdict }),
  })
}
