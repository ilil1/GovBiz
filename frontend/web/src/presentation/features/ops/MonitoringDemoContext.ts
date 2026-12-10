import { createContext, createElement, useContext, type ReactNode } from 'react'
import type { AdminAiCostSummary, AiUsageTotals } from '../../../domain/entities/AdminAiCost'
import { getCoreApiBaseUrl } from '../../../data/api/coreApiConfig'
import { coreFetch } from '../../../data/api/coreFetch'

type MonitoringDemo = { isExample: boolean; monitoringFetch: typeof fetch }

// Core 관리자 통계는 다른 Core API와 같은 주소·쿠키를 사용한다. Ops API는 기존 same-origin 프록시를 유지한다.
const liveFetch: typeof fetch = async (input, init) => {
  if (typeof input === 'string' && input.startsWith('/api/v1/admin/')) {
    return coreFetch(`${getCoreApiBaseUrl()}${input}`, { ...init, credentials: 'include' })
  }
  return globalThis.fetch(input, init)
}
const liveContext: MonitoringDemo = { isExample: false, monitoringFetch: liveFetch }

const requestRows = [
  { feature: 'AI_SEARCH', total: 18, success: 15, accepted: 0, clientErrors: 2, serverErrors: 1, other: 0, latencySamples: 18, p50UpperMs: 2500, p95UpperMs: 10000 },
  { feature: 'EVIDENCE_QUESTION', total: 12, success: 11, accepted: 0, clientErrors: 0, serverErrors: 1, other: 0, latencySamples: 12, p50UpperMs: 5000, p95UpperMs: 30000 },
  { feature: 'APPLICATION_DOCUMENT', total: 6, success: 0, accepted: 6, clientErrors: 0, serverErrors: 0, other: 0, latencySamples: 6, p50UpperMs: 250, p95UpperMs: 1000 },
  { feature: 'GOV_AGENT', total: 10, success: 8, accepted: 0, clientErrors: 1, serverErrors: 1, other: 0, latencySamples: 10, p50UpperMs: 2500, p95UpperMs: 10000 },
  { feature: 'SEARCH_CONVERSATION', total: 9, success: 8, accepted: 0, clientErrors: 1, serverErrors: 0, other: 0, latencySamples: 9, p50UpperMs: 1000, p95UpperMs: 5000 },
  { feature: 'ASSISTANT', total: 14, success: 12, accepted: 0, clientErrors: 1, serverErrors: 1, other: 0, latencySamples: 14, p50UpperMs: 2500, p95UpperMs: 10000 },
  { feature: 'APPLICATION_DISCOVERY', total: 11, success: 3, accepted: 7, clientErrors: 1, serverErrors: 0, other: 0, latencySamples: 11, p50UpperMs: 1000, p95UpperMs: 5000 },
  { feature: 'APPLICATION_SECTION', total: 8, success: 7, accepted: 0, clientErrors: 0, serverErrors: 1, other: 0, latencySamples: 8, p50UpperMs: 5000, p95UpperMs: 30000 },
  { feature: 'COMBINATION_REVIEW', total: 9, success: 1, accepted: 7, clientErrors: 1, serverErrors: 0, other: 0, latencySamples: 9, p50UpperMs: 250, p95UpperMs: 1000 },
]

// 날짜에 따라 값이 달라지되 같은 날짜는 어떤 조회 기간에서도 같은 예시를 보여준다.
function exampleRequestRows(date: string) {
  const variations = [-7, 1, 7, -2, 3, 9, -4, 4, -1, 6, 12, -3, 5, 2]
  const ordinal = Date.parse(`${date}T00:00:00Z`) / 86_400_000
  const index = ((ordinal % variations.length) + variations.length) % variations.length
  const delta = variations[index]
  return requestRows.map((row, featureIndex) => {
    const success = row.success ? Math.max(0, row.success + delta) : 0
    const accepted = row.accepted ? Math.max(0, row.accepted + Math.trunc(delta / 4)) : 0
    const clientErrors = row.clientErrors ? (index + featureIndex) % 4 : 0
    const serverErrors = row.serverErrors ? (index + featureIndex) % 3 : 0
    const total = success + accepted + clientErrors + serverErrors + row.other
    return { ...row, total, success, accepted, clientErrors, serverErrors, latencySamples: total }
  })
}

function utcDates(from: string, to: string, maxDays = 31): string[] {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(from) || !/^\d{4}-\d{2}-\d{2}$/.test(to)) throw new Error('Invalid example period')
  const start = Date.parse(`${from}T00:00:00Z`)
  const end = Date.parse(`${to}T00:00:00Z`)
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start || end - start >= maxDays * 86_400_000) throw new Error('Invalid example period')
  const days: string[] = []
  for (let date = start; date <= end; date += 86_400_000) days.push(new Date(date).toISOString().slice(0, 10))
  return days
}

const exampleTraceFeatures = [
  { name: 'search.total', feature: 'AI_SEARCH', seconds: 1.3 },
  { name: 'evidence.total', feature: 'EVIDENCE_QUESTION', seconds: 2.2 },
  { name: 'assistant.total', feature: 'ASSISTANT', seconds: 1.7 },
  { name: 'combination.total', feature: 'COMBINATION_REVIEW', seconds: 2.6 },
] as const

/** 같은 날짜의 HTTP 응답에서 고정된 시각의 추적을 만들어 기간이 겹쳐도 같은 실행을 센다. */
function exampleTraceEvents(date: string, feature: (typeof exampleTraceFeatures)[number]) {
  const row = exampleRequestRows(date).find((item) => item.feature === feature.feature)!
  const start = Date.parse(`${date}T00:00:00Z`)
  const events: Array<{ startedAt: number; error: boolean; seconds: number }> = []
  let position = 0
  const append = (amount: number, traced: number, error: boolean) => {
    for (let index = 0; index < amount; index += 1) {
      const startedAt = start + Math.floor((position + 1) * 86_400_000 / (row.total + 1))
      if (index < traced) events.push({ startedAt, error, seconds: Number((feature.seconds * (1 + position % 7 / 5)).toFixed(3)) })
      position += 1
    }
  }
  // 정상 동기 요청은 추적하고 4xx는 실행 전에 거절된 예시다. 비동기 접수는 실행이 시작된 일부만 센다.
  append(row.success, row.success, false)
  append(row.accepted, Math.floor(row.accepted * 0.8), false)
  append(row.clientErrors, 0, false)
  // 서버 오류 중 일부는 실행 중에, 나머지는 실행 진입 전에 발생한 예시다.
  append(row.serverErrors, Math.ceil(row.serverErrors / 2), true)
  append(row.other, 0, false)
  return events
}

function exampleResponse(path: string): unknown {
  if (!path.startsWith('/api/v1/')) throw new Error('Example request blocked')
  const url = new URL(path, 'http://localhost')
  const from = url.searchParams.get('from') || ''
  const to = url.searchParams.get('to') || ''
  if (url.pathname === '/api/v1/admin/ai-request-metrics' || url.pathname === '/api/v1/admin/ai-request-metrics/daily') {
    const days = utcDates(from, to)
    const daily = days.map((date) => ({ date, features: exampleRequestRows(date) }))
    if (url.pathname.endsWith('/daily')) return { from, to, scope: 'core-http-requests', days: daily }
    const features = daily[0].features.map((row, index) => daily.slice(1).reduce((sum, day) => {
      const next = day.features[index]
      return { ...sum, total: sum.total + next.total, success: sum.success + next.success, accepted: sum.accepted + next.accepted, clientErrors: sum.clientErrors + next.clientErrors, serverErrors: sum.serverErrors + next.serverErrors, other: sum.other + next.other, latencySamples: sum.latencySamples + next.latencySamples }
    }, row))
    return { from, to, scope: 'core-http-requests', features }
  }
  if (url.pathname === '/api/v1/admin/ai-request-metrics/jobs') {
    utcDates(from, to)
    return { from, to, scope: 'stored-ai-jobs', features: [
      { feature: 'APPLICATION_DISCOVERY', total: 13, queued: 1, running: 1, succeeded: 10, failed: 1, interrupted: 0, unknown: 0, durationSamples: 11, averageDurationMs: 18200 },
      { feature: 'APPLICATION_DOCUMENT', total: 8, queued: 0, running: 1, succeeded: 6, failed: 1, interrupted: 0, unknown: 0, durationSamples: 7, averageDurationMs: 26400 },
      { feature: 'COMBINATION_REVIEW', total: 5, queued: 0, running: 0, succeeded: 4, failed: 0, interrupted: 1, unknown: 0, durationSamples: 5, averageDurationMs: 12400 },
    ] }
  }
  if (url.pathname === '/api/v1/admin/ai-costs/trace-coverage') {
    utcDates(from, to)
    return { from, to, features: [
      { feature: 'AI_SEARCH', calls: 48, linkedCalls: 42 },
      { feature: 'EVIDENCE_QUESTION', calls: 24, linkedCalls: 21 },
      { feature: 'ASSISTANT', calls: 12, linkedCalls: 10 },
    ] }
  }
  if (url.pathname === '/api/v1/ops/model-trace-metrics') {
    const environment = url.searchParams.get('environment') || 'all'
    if (!['all', 'production', 'development', 'unknown', 'other'].includes(environment)) throw new Error('Invalid example environment')
    const fromTime = url.searchParams.get('from_time')
    const toTime = url.searchParams.get('to_time')
    if (!fromTime || !toTime) throw new Error('Invalid example period')
    return { from_time: fromTime, to_time: toTime, scope: 'observed-model-generations', environment, results: [
      { feature: 'search.ranking.model', model: 'example-model-a', observed: 16, completed: 15, errors: 1, warnings: 0, timeouts: 1, timeout_unknown: 0, in_progress: 1, latency_samples: 15, missing_latency: 0, p50_seconds: 1.2, p95_seconds: 3.7 },
      { feature: 'search.ranking.model', model: 'example-model-b', observed: 7, completed: 7, errors: 0, warnings: 0, timeouts: 0, timeout_unknown: 0, in_progress: 0, latency_samples: 7, missing_latency: 0, p50_seconds: 0.8, p95_seconds: 2.4 },
      { feature: 'search.conversation.model', model: 'example-model-b', observed: 10, completed: 10, errors: 0, warnings: 0, timeouts: 0, timeout_unknown: 0, in_progress: 0, latency_samples: 10, missing_latency: 0, p50_seconds: 0.9, p95_seconds: 2.8 },
      { feature: 'evidence.model', model: 'example-model-a', observed: 8, completed: 8, errors: 1, warnings: 1, timeouts: 0, timeout_unknown: 1, in_progress: 0, latency_samples: 7, missing_latency: 1, p50_seconds: 2.2, p95_seconds: 6.1 },
      { feature: 'assistant.model', model: 'example-model-b', observed: 12, completed: 11, errors: 1, warnings: 0, timeouts: 0, timeout_unknown: 0, in_progress: 1, latency_samples: 11, missing_latency: 0, p50_seconds: 1.5, p95_seconds: 4.3 },
      { feature: 'assistant.classification.model', model: 'example-model-b', observed: 6, completed: 6, errors: 0, warnings: 0, timeouts: 0, timeout_unknown: 0, in_progress: 0, latency_samples: 6, missing_latency: 0, p50_seconds: 0.6, p95_seconds: 1.8 },
      { feature: 'combination.model', model: 'example-model-a', observed: 5, completed: 5, errors: 0, warnings: 0, timeouts: 0, timeout_unknown: 0, in_progress: 0, latency_samples: 5, missing_latency: 0, p50_seconds: 3.1, p95_seconds: 7.2 },
      { feature: 'application.model', model: 'example-model-a', observed: 9, completed: 8, errors: 1, warnings: 0, timeouts: 1, timeout_unknown: 0, in_progress: 1, latency_samples: 8, missing_latency: 0, p50_seconds: 4.2, p95_seconds: 9.6 },
      { feature: 'gov_agent.model', model: 'example-model-b', observed: 11, completed: 11, errors: 0, warnings: 1, timeouts: 0, timeout_unknown: 0, in_progress: 0, latency_samples: 10, missing_latency: 1, p50_seconds: 1.7, p95_seconds: 5.4 },
    ] }
  }
  if (url.pathname === '/api/v1/ops/trace-metrics') {
    const environment = url.searchParams.get('environment') || 'all'
    if (!['all', 'production', 'development', 'unknown', 'other'].includes(environment)) throw new Error('Invalid example environment')
    const fromTime = url.searchParams.get('from_time')
    const toTime = url.searchParams.get('to_time')
    if (!fromTime || !toTime) throw new Error('Invalid example period')
    const start = Date.parse(fromTime); const end = Date.parse(toTime)
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start || end - start > 30 * 86_400_000) throw new Error('Invalid example period')
    const dates = utcDates(new Date(start).toISOString().slice(0, 10), new Date(end - 1).toISOString().slice(0, 10))
    const exampleEnvironment = import.meta.env.DEV && import.meta.env.MODE === 'development' ? 'development' : 'production'
    const includeEvents = environment === 'all' || environment === exampleEnvironment
    const results = exampleTraceFeatures.map((feature) => {
      const events = includeEvents ? dates.flatMap((date) => exampleTraceEvents(date, feature)).filter((event) => event.startedAt >= start && event.startedAt < end) : []
      const durations = events.map((event) => event.seconds).sort((a, b) => a - b)
      const percentile = (percent: number) => durations.length ? durations[Math.ceil(durations.length * percent) - 1] : null
      const daily_errors = dates.map((date) => ({ date, errors: events.filter((event) => event.error && new Date(event.startedAt).toISOString().slice(0, 10) === date).length }))
      return { name: feature.name, observed: events.length, completed: events.length, in_progress: 0,
        errors: daily_errors.reduce((sum, day) => sum + day.errors, 0), warnings: 0,
        latency_samples: durations.length, missing_latency: 0, p50_seconds: percentile(0.5), p95_seconds: percentile(0.95),
        ...(url.searchParams.get('include_daily') === 'true' ? { daily_errors } : {}) }
    })
    return { from_time: fromTime, to_time: toTime, scope: 'observed-root-traces', environment, results }
  }
  throw new Error('Example request blocked')
}

/** 예시에서는 허용한 GET만 메모리에서 응답하고 그 외 요청은 서버에 전달하지 않습니다. */
const exampleFetch: typeof fetch = async (input, init) => {
  if (typeof input !== 'string' || (init?.method && init.method.toUpperCase() !== 'GET')) throw new Error('Example request blocked')
  if (init?.signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  return new Response(JSON.stringify(exampleResponse(input)), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

const exampleContext: MonitoringDemo = { isExample: true, monitoringFetch: exampleFetch }
const Context = createContext<MonitoringDemo>(liveContext)

/** 예시는 명시적으로 선택할 때만 사용하며 실제 요청으로 대체하지 않습니다. */
export function MonitoringDemoProvider({ enabled, children }: { enabled: boolean; children: ReactNode }) {
  return createElement(Context.Provider, { value: enabled ? exampleContext : liveContext }, children)
}

export function useMonitoringDemo(): MonitoringDemo {
  return useContext(Context)
}

const exampleProfiles = [
  { feature: 'AI_SEARCH', model: 'example-model-a', accountId: 1, email: 'minji@example.invalid', planCode: 'FREE' },
  { feature: 'EVIDENCE_QUESTION', model: 'example-model-a', accountId: 2, email: 'jiyun@example.invalid', planCode: 'FREE' },
  { feature: 'APPLICATION_DRAFT', model: 'example-model-b', accountId: 3, email: 'seojun@example.invalid', planCode: 'FREE' },
  { feature: 'COMBINATION_REVIEW', model: 'example-model-b', accountId: 2, email: 'jiyun@example.invalid', planCode: 'FREE' },
  { feature: 'GOV_AGENT', model: 'example-model-a', accountId: 1, email: 'minji@example.invalid', planCode: 'FREE' },
] as const

function sumExampleTotals(rows: AiUsageTotals[]): AiUsageTotals {
  const sums = rows.reduce((sum, row) => ({
    calls: sum.calls + row.calls, inputTokens: sum.inputTokens + row.inputTokens,
    cachedInputTokens: sum.cachedInputTokens + row.cachedInputTokens,
    cacheWriteInputTokens: sum.cacheWriteInputTokens + (row.cacheWriteInputTokens ?? 0),
    cacheWrite12hInputTokens: sum.cacheWrite12hInputTokens + (row.cacheWrite12hInputTokens ?? 0),
    outputTokens: sum.outputTokens + row.outputTokens,
    costMicros: sum.costMicros + Math.round(Number(row.estimatedUsd) * 1_000_000),
  }), { calls: 0, inputTokens: 0, cachedInputTokens: 0, cacheWriteInputTokens: 0, cacheWrite12hInputTokens: 0, outputTokens: 0, costMicros: 0 })
  const { costMicros, ...tokens } = sums
  return { ...tokens, estimatedUsd: (costMicros / 1_000_000).toFixed(6), unpricedCalls: 0, incompleteUsageCalls: 0 }
}

function exampleCostSummary(from: string, to: string): AdminAiCostSummary {
  const days = utcDates(from, to, 92).map((date) => {
    const ordinal = Date.parse(`${date}T00:00:00Z`) / 86_400_000
    const records = exampleProfiles.map((profile, index) => {
      const calls = ((ordinal + index * 3) % 7 + 7) % 7 + 1
      const totals: AiUsageTotals = {
        calls, inputTokens: calls * (1500 + index * 310), cachedInputTokens: calls * (300 + index * 40),
        cacheWriteInputTokens: 0, cacheWrite12hInputTokens: 0, outputTokens: calls * (140 + index * 35),
        estimatedUsd: ((calls * (1100 + index * 400)) / 1_000_000).toFixed(6), unpricedCalls: 0, incompleteUsageCalls: 0,
      }
      return { ...profile, totals }
    })
    const totals = sumExampleTotals(records.map((row) => row.totals))
    const actualUsd = (Math.round(Number(totals.estimatedUsd) * 1_000_000 * 1.05) / 1_000_000).toFixed(6)
    return { date, records, totals, actualUsd }
  })
  const records = days.flatMap((day) => day.records)
  const totals = sumExampleTotals(records.map((row) => row.totals))
  const actualUsd = (days.reduce((sum, day) => sum + Math.round(Number(day.actualUsd) * 1_000_000), 0) / 1_000_000).toFixed(6)
  const byFeature = [...new Set(records.map((row) => row.feature))].map((key) => ({ key, totals: sumExampleTotals(records.filter((row) => row.feature === key).map((row) => row.totals)) }))
  const byModel = [...new Set(records.map((row) => row.model))].map((key) => ({ key, serviceTier: 'default', totals: sumExampleTotals(records.filter((row) => row.model === key).map((row) => row.totals)) }))
  const topAccounts = [...new Set(records.map((row) => row.accountId))].map((accountId) => {
    const account = records.find((row) => row.accountId === accountId)!
    return { accountId, email: account.email, planCode: account.planCode, totals: sumExampleTotals(records.filter((row) => row.accountId === accountId).map((row) => row.totals)) }
  })
  const fetchedAt = new Date().toISOString()
  return {
    from, to, totals, actualUsd, actualConfigured: true, actualFetchedAt: fetchedAt, krwPerUsd: null,
    comparison: { timezone: 'UTC', from, to, fetchedAt, status: 'ready', includesCurrentDay: to === fetchedAt.slice(0, 10),
      totals, actualUsd, days: days.map(({ date, totals: dailyTotals, actualUsd: actual }) => ({ date, totals: dailyTotals, actualUsd: actual })) },
    byFeature, byModel, days: days.map(({ date, totals: dailyTotals, actualUsd: actual }) => ({ date, estimatedUsd: dailyTotals.estimatedUsd, calls: dailyTotals.calls, actualUsd: actual })), topAccounts,
  }
}

/** 비용 화면의 실제 use case를 대체합니다. 변경·동기화는 서버에 전달하지 않습니다. */
export const exampleCostUseCases = {
  getSummary: { execute: async (from: string, to: string): Promise<AdminAiCostSummary> => exampleCostSummary(from, to) },
  getPrices: { execute: async () => [] },
  sync: { execute: async (): Promise<never> => { throw new Error('Example is read only') } },
  addPrice: { execute: async (): Promise<never> => { throw new Error('Example is read only') } },
}
