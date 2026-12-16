import type { SecurityOverview } from '../../../data/api/aiSecurityApi'

export function securityFixture(days = 7): SecurityOverview {
  const none = { checks: 0, blocked: 0 }
  const daily = Array.from({ length: days }, (_, i) => ({
    date: new Date(Date.UTC(2026, 11, 16 - days + 1 + i)).toISOString().slice(0, 10),
    checks: i < days - 7 ? 0 : 100,
    blocked: [0, 1, 1, 0, 0, 0, 2][i - days + 7] ?? 0,
  }))
  return {
    daily,
    stages: { INPUT: { checks: 300, blocked: 1 }, DOCUMENT: { checks: 150, blocked: 2 },
      TOOL: { checks: 50, blocked: 0 }, OUTPUT: { checks: 200, blocked: 1 } },
    features: { GOV_AGENT: { checks: 500, blocked: 2 }, SEARCH: { checks: 200, blocked: 2 },
      EVIDENCE: none, ASSISTANT: none, APPLICATION: none, COMBINATION: none, INDEX: none, OTHER: none },
    reasons: { INSTRUCTION: 3, CREDENTIAL: 0, PERSONAL: 1 },
    verdicts: { CONFIRMED: 1, FALSE_POSITIVE: 0, DEFERRED: 1 },
    unreviewed: 2,
    lastReceivedAt: '2026-12-16T07:10:01Z',
    events: [
      { id: '14', occurredAt: '2026-12-16T15:20:00+09:00', feature: 'GOV_AGENT', stage: 'OUTPUT',
        reason: 'PERSONAL', traceId: 'a'.repeat(32), version: 0, verdict: null },
      { id: '13', occurredAt: '2026-12-16T10:00:00+09:00', feature: 'SEARCH', stage: 'DOCUMENT',
        reason: 'INSTRUCTION', traceId: null, version: 0, verdict: null },
      { id: '12', occurredAt: '2026-12-12T12:32:10+09:00', feature: 'GOV_AGENT', stage: 'INPUT',
        reason: 'INSTRUCTION', traceId: null, version: 1, verdict: 'DEFERRED' },
      { id: '11', occurredAt: '2026-12-11T11:12:30+09:00', feature: 'SEARCH', stage: 'DOCUMENT',
        reason: 'INSTRUCTION', traceId: null, version: 1, verdict: 'CONFIRMED' },
    ],
    matching: 4, page: 1, pageSize: 10,
  }
}
