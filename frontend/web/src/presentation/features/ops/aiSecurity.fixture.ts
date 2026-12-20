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
      TOOL_CALL: { checks: 20, blocked: 0 }, TOOL: { checks: 30, blocked: 0 }, OUTPUT: { checks: 200, blocked: 1 } },
    features: { GOV_AGENT: { checks: 500, blocked: 2 }, SEARCH: { checks: 200, blocked: 2 },
      EVIDENCE: none, ASSISTANT: none, APPLICATION: none, COMBINATION: none, INDEX: none, OTHER: none },
    reasons: {
      INSTRUCTION: 3, CREDENTIAL: 0, PERSONAL: 1, POLICY: 0, TOOL_NOT_ALLOWED: 0, INVALID_ARGS: 0,
      INTENT_MISMATCH: 0, MISSING_CALL_ID: 0, DUPLICATE_CALL: 0, RESULT_ID_ERROR: 0, DUPLICATE_RESULT: 0, NAME_MISMATCH: 0,
    },
    protection: { nemoChecks: 680, presidioChecks: 215, jointChecks: 200, masked: 3,
      privacy: { inputMasked: 1, person: 2, address: 1, bankAccount: 0, email: 3, phone: 2, residentNumber: 0, businessNumber: 1 },
      blocks: { NEMO: 2, PRESIDIO: 1, GOVBIZ: 1 } },
    verdicts: { CONFIRMED: 1, FALSE_POSITIVE: 0, DEFERRED: 1 },
    unreviewed: 2,
    lastReceivedAt: '2026-12-16T07:10:01Z',
    events: [
      { id: '14', occurredAt: '2026-12-16T15:20:00+09:00', feature: 'GOV_AGENT', stage: 'OUTPUT',
        engine: 'PRESIDIO', reason: 'PERSONAL', traceId: 'a'.repeat(32), version: 0, verdict: null },
      { id: '13', occurredAt: '2026-12-16T10:00:00+09:00', feature: 'SEARCH', stage: 'DOCUMENT',
        engine: 'NEMO', reason: 'INSTRUCTION', traceId: null, version: 0, verdict: null },
      { id: '12', occurredAt: '2026-12-12T12:32:10+09:00', feature: 'GOV_AGENT', stage: 'INPUT',
        engine: 'NEMO', reason: 'INSTRUCTION', traceId: null, version: 1, verdict: 'DEFERRED' },
      { id: '11', occurredAt: '2026-12-11T11:12:30+09:00', feature: 'SEARCH', stage: 'DOCUMENT',
        engine: 'GOVBIZ', reason: 'INSTRUCTION', traceId: null, version: 1, verdict: 'CONFIRMED' },
    ],
    matching: 4, page: 1, pageSize: 10,
  }
}
