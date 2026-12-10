import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { Link } from 'react-router'
import { z } from 'zod'
import { appContainer } from '../../../app/appContainer'
import { defaultAdminAiCostPeriod, formatAiCostUsd, type AdminAiCostSummary } from '../../../domain/entities/AdminAiCost'
import { adminAccessFailure } from '../admin/viewmodel/adminAccountAccess'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { MonitoringHelp } from './MonitoringHelp'
import { DailyTrend, type FunctionErrors } from './DailyTrend'
import { exampleCostUseCases, useMonitoringDemo } from './MonitoringDemoContext'
import { createMonitoringRequest, requireMonitoringResponse } from './monitoringRequest'
import { requestToTrace } from './requestMetricSchemas'

const count = z.number().int().nonnegative()
const requestRow = z.object({ feature: z.string().min(1), total: count, success: count, accepted: count,
  clientErrors: count, serverErrors: count, other: count, latencySamples: count })
  .refine((row) => row.total === row.success + row.accepted + row.clientErrors + row.serverErrors + row.other
    && row.latencySamples <= row.total)
const requestSchema = z.object({ from: z.iso.date(), to: z.iso.date(), scope: z.literal('core-http-requests'), features: z.array(requestRow) })
  .refine((value) => new Set(value.features.map((row) => row.feature)).size === value.features.length)
const dailySchema = z.object({
  from: z.iso.date(), to: z.iso.date(), scope: z.literal('core-http-requests'),
  days: z.array(z.object({ date: z.iso.date(), features: z.array(requestRow).min(1) })),
}).refine((value) => new Set(value.days.map((day) => day.date)).size === value.days.length
  && value.days.every((day) => day.date >= value.from && day.date <= value.to
    && new Set(day.features.map((row) => row.feature)).size === day.features.length))
const traceDailySchema = z.object({
  from_time: z.iso.datetime({ offset: true }), to_time: z.iso.datetime({ offset: true }),
  scope: z.literal('observed-root-traces'), environment: z.enum(['all', 'production', 'development', 'unknown', 'other']),
  results: z.array(z.object({ name: z.enum(['search.total', 'evidence.total', 'assistant.total', 'combination.total']), observed: count, completed: count, in_progress: count, errors: count,
    daily_errors: z.array(z.object({ date: z.iso.date(), errors: count })).optional() })),
}).refine((value) => new Set(value.results.map((row) => row.name)).size === value.results.length
  && value.results.every((row) => row.observed === row.completed + row.in_progress && row.errors <= row.completed))
const jobRow = z.object({ feature: z.enum(['APPLICATION_DISCOVERY', 'APPLICATION_DOCUMENT', 'COMBINATION_REVIEW']),
  total: count, queued: count, running: count, succeeded: count, failed: count, interrupted: count, unknown: count,
}).refine((row) => row.total === row.queued + row.running + row.succeeded + row.failed + row.interrupted + row.unknown)
const jobSchema = z.object({ from: z.iso.date(), to: z.iso.date(), scope: z.literal('stored-ai-jobs'), features: z.array(jobRow) })
  .refine((value) => new Set(value.features.map((row) => row.feature)).size === value.features.length)
const modelRow = z.object({ feature: z.enum(['search.ranking.model', 'evidence.model', 'assistant.model', 'combination.model', 'application.model', 'gov_agent.model', 'search.conversation.model', 'assistant.classification.model']), model: z.string().nullable(),
  observed: count, completed: count, errors: count, warnings: count, timeouts: count, timeout_unknown: count, in_progress: count,
}).refine((row) => row.observed === row.completed + row.in_progress && row.errors + row.warnings <= row.completed
  && row.timeouts + row.timeout_unknown <= row.errors)
const modelSchema = z.object({ from_time: z.iso.datetime({ offset: true }), to_time: z.iso.datetime({ offset: true }),
  scope: z.literal('observed-model-generations'), environment: z.enum(['all', 'production', 'development', 'unknown', 'other']), results: z.array(modelRow) })
  .refine((value) => new Set(value.results.map((row) => JSON.stringify([row.feature, row.model]))).size === value.results.length)

type Loadable<T> = { status: 'loading' } | { status: 'error' } | { status: 'ready'; data: T; fetchedAt: number; refreshing: boolean; stale: boolean }
type Requests = z.infer<typeof requestSchema>
type Daily = z.infer<typeof dailySchema>
type Jobs = z.infer<typeof jobSchema>
type Models = z.infer<typeof modelSchema>
type Cost = Loadable<AdminAiCostSummary> | { status: 'forbidden' }
const loading = { status: 'loading' } as const
const cardClass = 'group flex min-w-0 flex-col rounded-xl border border-line bg-white p-5 text-ink no-underline hover:border-brand-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary'
const dayMs = 86_400_000
const utcDate = (ms: number) => new Date(ms).toISOString().slice(0, 10)
const defaultTrendRange = () => {
  const now = new Date()
  const today = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate())
  return { from: utcDate(today - 13 * dayMs), to: utcDate(today) }
}

function startRefresh<T>(previous: Loadable<T>): Loadable<T> {
  return previous.status === 'ready' ? { ...previous, refreshing: true } : loading
}

function failedRefresh<T>(previous: Loadable<T>): Loadable<T> {
  return previous.status === 'ready' ? { ...previous, refreshing: false, stale: true } : { status: 'error' }
}

function SourceTime<T>({ state }: { state: Loadable<T> | { status: 'forbidden' } }) {
  if (state.status !== 'ready') return null
  const time = new Date(state.fetchedAt).toLocaleString('ko-KR', {
    timeZone: 'Asia/Seoul', year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  })
  return <span className={`mt-1 text-xs leading-5 ${state.stale ? 'font-semibold text-danger' : 'text-ink-muted'}`}>
    {state.refreshing ? '갱신 중 · 이전 조회' : state.stale ? '갱신 실패 · 이전 조회' : '조회 완료'} {time} (한국 시간)
  </span>
}

/** 운영 요약만 표시하며 각 수치의 상세 조사는 별도 페이지에서 합니다. */
export function MonitoringOverview({ onExpired }: { onExpired: () => void }) {
  const { isExample, monitoringFetch } = useMonitoringDemo()
  const expiry = useRef(onExpired); expiry.current = onExpired
  const [requests, setRequests] = useState<Loadable<Requests>>(loading)
  const [jobs, setJobs] = useState<Loadable<Jobs>>(loading)
  const [daily, setDaily] = useState<Loadable<Daily>>(loading)
  const [trend, setTrend] = useState<Loadable<Daily>>(loading)
  const [trendErrors, setTrendErrors] = useState<FunctionErrors>(loading)
  const [trendErrorsFetchedAt, setTrendErrorsFetchedAt] = useState<number | null>(null)
  const [trendRange, setTrendRange] = useState(defaultTrendRange)
  const [hasCustomTrend, setHasCustomTrend] = useState(false)
  const [trendFrom, setTrendFrom] = useState(() => defaultTrendRange().from)
  const [trendTo, setTrendTo] = useState(() => defaultTrendRange().to)
  const [trendError, setTrendError] = useState('')
  const [trendRevision, setTrendRevision] = useState(0)
  const [models, setModels] = useState<Loadable<Models>>(loading)
  const [costs, setCosts] = useState<Cost>(loading)
  const [revision, setRevision] = useState(0)
  const [costRevision, setCostRevision] = useState(0)
  const costRequestedAt = useRef(0)
  const suffix = isExample ? '?example=1' : ''
  const detail = (section: string) => `/ops/usage/${section}${suffix}`

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState !== 'hidden') {
        setRevision((value) => value + 1)
        if (Date.now() - costRequestedAt.current >= 300_000) setCostRevision((value) => value + 1)
      }
    }, 60_000)
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') { setRevision((value) => value + 1); setCostRevision((value) => value + 1) }
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisibilityChange) }
  }, [])

  useEffect(() => {
    const now = new Date()
    const today = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate())
    const from = new Date(today - 6 * 86_400_000).toISOString().slice(0, 10)
    const to = new Date(today).toISOString().slice(0, 10)
    const query = new URLSearchParams({ from, to })
    const todayQuery = new URLSearchParams({ from: to, to })
    const environment = import.meta.env.DEV && import.meta.env.MODE === 'development' ? 'development' : 'production'
    const fromTime = new Date(now.getTime() - 86_400_000).toISOString()
    const toTime = now.toISOString()
    const modelQuery = new URLSearchParams({ from_time: fromTime, to_time: toTime, environment })
    setRequests(startRefresh); setJobs(startRefresh); setDaily(startRefresh); setModels(startRefresh)
    const calls = [createMonitoringRequest(), createMonitoringRequest(), createMonitoringRequest(), createMonitoringRequest()]

    function read<T>(index: number, path: string, schema: z.ZodType<T>, matches: (data: T) => boolean, update: Dispatch<SetStateAction<Loadable<T>>>) {
      const request = calls[index]
      request.signal.addEventListener('abort', () => { if (request.isActive()) update(failedRefresh) }, { once: true })
      monitoringFetch(path, { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
        .then(async (response) => {
          if (request.signal.aborted) throw new Error('monitoring request timed out')
          if (response.status === 401 || response.status === 403) { if (request.isActive()) expiry.current(); return }
          requireMonitoringResponse(response)
          const parsed = schema.safeParse(await response.json())
          if (request.signal.aborted) throw new Error('monitoring request timed out')
          if (!parsed.success || !matches(parsed.data)) throw new Error('invalid monitoring response')
          if (request.isActive()) update({ status: 'ready', data: parsed.data, fetchedAt: Date.now(), refreshing: false, stale: false })
        })
        .catch(() => { if (request.isActive()) update(failedRefresh) })
        .finally(request.finish)
    }

    read(0, `/api/v1/admin/ai-request-metrics?${query}`, requestSchema, (data) => data.from === from && data.to === to, setRequests)
    read(1, `/api/v1/admin/ai-request-metrics/jobs?${todayQuery}`, jobSchema, (data) => data.from === to && data.to === to, setJobs)
    read(2, `/api/v1/admin/ai-request-metrics/daily?${todayQuery}`, dailySchema, (data) => data.from === to && data.to === to, setDaily)
    read(3, `/api/v1/ops/model-trace-metrics?${modelQuery}`, modelSchema,
      (data) => data.environment === environment && Date.parse(data.from_time) === Date.parse(fromTime) && Date.parse(data.to_time) === Date.parse(toTime), setModels)
    return () => { calls.forEach((call) => call.cancel()) }
  }, [monitoringFetch, revision])

  useEffect(() => {
    if (hasCustomTrend) return
    const current = defaultTrendRange()
    if (current.to !== trendRange.to) {
      setTrendRange(current); setTrendFrom(current.from); setTrendTo(current.to)
    }
  }, [hasCustomTrend, revision, trendRange.to])

  useEffect(() => {
    const request = createMonitoringRequest()
    const { from, to } = trendRange
    const query = new URLSearchParams({ from, to })
    setTrend((previous) => previous.status === 'ready' && previous.data.from === from && previous.data.to === to ? startRefresh(previous) : loading)
    request.signal.addEventListener('abort', () => { if (request.isActive()) setTrend(failedRefresh) }, { once: true })
    monitoringFetch(`/api/v1/admin/ai-request-metrics/daily?${query}`, { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
      .then(async (response) => {
        if (request.signal.aborted) throw new Error('monitoring request timed out')
        if (response.status === 401 || response.status === 403) { if (request.isActive()) expiry.current(); return }
        requireMonitoringResponse(response)
        const parsed = dailySchema.safeParse(await response.json())
        if (request.signal.aborted || !parsed.success || parsed.data.from !== from || parsed.data.to !== to) throw new Error('invalid monitoring response')
        if (request.isActive()) setTrend({ status: 'ready', data: parsed.data, fetchedAt: Date.now(), refreshing: false, stale: false })
      })
      .catch(() => { if (request.isActive()) setTrend(failedRefresh) })
      .finally(request.finish)
    return request.cancel
  }, [monitoringFetch, revision, trendRange, trendRevision])

  useEffect(() => {
    const request = createMonitoringRequest()
    const start = Date.parse(`${trendRange.from}T00:00:00Z`)
    const end = Date.parse(`${trendRange.to}T00:00:00Z`) + dayMs
    const environment = import.meta.env.DEV && import.meta.env.MODE === 'development' ? 'development' : 'production'
    const ranges: Array<{ from: number; to: number }> = []
    for (let from = start; from < end; from += 30 * dayMs) ranges.push({ from, to: Math.min(from + 30 * dayMs, end) })
    setTrendErrors(loading); setTrendErrorsFetchedAt(null)
    request.signal.addEventListener('abort', () => { if (request.isActive()) setTrendErrors({ status: 'error' }) }, { once: true })
    Promise.all(ranges.map(async ({ from, to }) => {
      const fromTime = new Date(from).toISOString()
      const toTime = new Date(to).toISOString()
      const query = new URLSearchParams({ from_time: fromTime, to_time: toTime, environment, include_daily: 'true' })
      const response = await monitoringFetch(`/api/v1/ops/trace-metrics?${query}`, { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
      if (request.signal.aborted) throw new Error('trace request timed out')
      if (response.status === 401 || response.status === 403) { if (request.isActive()) expiry.current(); throw new Error('trace access denied') }
      requireMonitoringResponse(response)
      const parsed = traceDailySchema.safeParse(await response.json())
      if (request.signal.aborted || !parsed.success || parsed.data.environment !== environment || Date.parse(parsed.data.from_time) !== from || Date.parse(parsed.data.to_time) !== to) throw new Error('invalid trace response')
      const dates: string[] = []
      for (let day = from; day < to; day += dayMs) dates.push(utcDate(day))
      if (parsed.data.results.some((row) => row.daily_errors && (row.daily_errors.length !== dates.length || row.daily_errors.some((day, index) => day.date !== dates[index]) || row.daily_errors.reduce((sum, day) => sum + day.errors, 0) !== row.errors))) throw new Error('invalid daily trace response')
      return { dates, results: parsed.data.results }
    })).then((parts) => {
      if (!request.isActive() || request.signal.aborted) return
      const dailyErrors = parts.every((part) => part.results.every((row) => row.daily_errors !== undefined))
        ? parts.flatMap((part) => part.dates.map((date, index) => ({ date, errors: part.results.reduce((sum, row) => sum + row.daily_errors![index].errors, 0) }))) : null
      setTrendErrors({ status: 'ready', complete: parts.every((part) => part.results.length === 4), dailyErrors }); setTrendErrorsFetchedAt(Date.now())
    }).catch(() => { if (request.isActive()) setTrendErrors({ status: 'error' }) }).finally(request.finish)
    return request.cancel
  }, [monitoringFetch, revision, trendRange, trendRevision])

  const applyTrendRange = () => {
    const fromMs = Date.parse(`${trendFrom}T00:00:00Z`)
    const toMs = Date.parse(`${trendTo}T00:00:00Z`)
    if (!z.iso.date().safeParse(trendFrom).success || !z.iso.date().safeParse(trendTo).success || toMs < fromMs || toMs - fromMs >= 31 * dayMs) {
      setTrendError('시작일과 종료일을 확인해 주세요. 조회 기간은 최대 31일입니다.')
      return
    }
    setTrendError('')
    setHasCustomTrend(true)
    setTrendRange({ from: trendFrom, to: trendTo })
  }

  useEffect(() => {
    const request = createMonitoringRequest()
    const now = Date.now()
    costRequestedAt.current = now
    setCosts((previous) => previous.status === 'forbidden' ? loading : startRefresh(previous))
    request.signal.addEventListener('abort', () => {
      if (request.isActive()) setCosts((previous) => previous.status === 'ready' ? failedRefresh(previous) : { status: 'error' })
    }, { once: true })
    const costPeriod = defaultAdminAiCostPeriod(now)
    const costUseCase = isExample ? exampleCostUseCases.getSummary : appContainer.resolve('getAdminAiCostSummaryUseCase')
    costUseCase.execute(costPeriod.from, costPeriod.to, request.signal)
      .then((data) => {
        if (request.signal.aborted) throw new Error('cost request timed out')
        if (data.from !== costPeriod.from || data.to !== costPeriod.to) throw new Error('invalid cost period')
        if (request.isActive()) setCosts({ status: 'ready', data, fetchedAt: Date.now(), refreshing: false, stale: false })
      })
      .catch((error: unknown) => {
        if (!request.isActive()) return
        if (request.signal.aborted) { setCosts((previous) => previous.status === 'ready' ? failedRefresh(previous) : { status: 'error' }); return }
        const access = adminAccessFailure(error)
        if (access === 'signed-out') { expiry.current(); return }
        if (access === 'forbidden') { setCosts({ status: 'forbidden' }); return }
        setCosts((previous) => previous.status === 'ready' ? failedRefresh(previous) : { status: 'error' })
      })
      .finally(request.finish)
    return request.cancel
  }, [isExample, costRevision])

  const requestTotals = requests.status === 'ready' ? requests.data.features.reduce((total, row) => ({ requests: total.requests + row.total, success: total.success + row.success, errors: total.errors + row.serverErrors }), { requests: 0, success: 0, errors: 0 }) : null
  const jobTotals = jobs.status === 'ready' ? jobs.data.features.reduce((total, row) => ({ total: total.total + row.total, succeeded: total.succeeded + row.succeeded, failed: total.failed + row.failed, active: total.active + row.queued + row.running }), { total: 0, succeeded: 0, failed: 0, active: 0 }) : null
  const modelTotals = models.status === 'ready' ? models.data.results.reduce((total, row) => ({ observed: total.observed + row.observed, completed: total.completed + row.completed, errors: total.errors + row.errors }), { observed: 0, completed: 0, errors: 0 }) : null
  const requestValue = requests.status === 'loading' ? '불러오는 중…' : requests.status === 'error' ? '조회 실패' : !requestTotals?.requests ? '기록 없음' : `${requestTotals.requests.toLocaleString('ko-KR')}건`
  const modelValue = models.status === 'loading' ? '불러오는 중…' : models.status === 'error' ? '조회 실패' : !modelTotals?.observed ? '기록 없음' : `${modelTotals.errors.toLocaleString('ko-KR')}건`
  const jobValue = jobs.status === 'loading' ? '불러오는 중…' : jobs.status === 'error' ? '조회 실패' : !jobTotals?.total ? '기록 없음' : `${jobTotals.succeeded.toLocaleString('ko-KR')}건`
  const costTotals = costs.status === 'ready' ? costs.data.totals : null
  const costValue = costs.status === 'loading' ? '불러오는 중…' : costs.status === 'forbidden' ? '권한 없음' : costs.status === 'error' ? '조회 실패'
    : costTotals?.calls === 0 ? '기록 없음'
      : costTotals && (costTotals.unpricedCalls === costTotals.calls || costTotals.incompleteUsageCalls === costTotals.calls) ? '미확정'
      : costTotals ? formatAiCostUsd(costTotals.estimatedUsd, costs.data.krwPerUsd) : '미확인'
  const containsTestData = !isExample && costs.status === 'ready' && costs.data.byModel.some((row) => row.key?.startsWith('demo-local-'))
  const costNote = costTotals && (costTotals.unpricedCalls > 0 || costTotals.incompleteUsageCalls > 0)
    ? `비용 미확정 ${costTotals.unpricedCalls.toLocaleString('ko-KR')}회 · 사용량 미확인 ${costTotals.incompleteUsageCalls.toLocaleString('ko-KR')}회`
    : null
  const today = new Date().toISOString().slice(0, 10)
  const todayInRange = daily.status === 'ready' && daily.data.from <= today && daily.data.to >= today
  const todayRows = todayInRange && daily.status === 'ready' ? daily.data.days.find((day) => day.date === today)?.features : undefined
  const todayRequests = todayRows?.reduce((total, row) => total + row.total, 0)

  return <>
    <section aria-label="주요 모니터링 수치">
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0"><MonitoringHelp label="주요 현황" title={<h2 className="m-0 text-xl font-bold tracking-tight text-ink">주요 현황</h2>}><p className="m-0">요청과 서버 오류는 Core에 기록된 HTTP 응답을 UTC 날짜 기준으로 집계하며 서버 오류는 5xx 응답입니다. 최근 요청은 반영이 지연될 수 있습니다. 표시된 기간과 집계 기준은 지표마다 다릅니다. 기록되지 않은 요청은 집계되지 않으며, 모델 실행 오류가 반드시 제공자 장애를 뜻하지는 않습니다. 정상 종료가 답변 품질을 보장하지는 않습니다. 비용은 앱에 기록된 사용량을 바탕으로 계산한 추정치입니다.</p></MonitoringHelp></div>
        <button type="button" onClick={() => { setRevision((value) => value + 1); setCostRevision((value) => value + 1) }} className={`${styles.secondaryButton} min-h-11`}>현황 새로고침</button>
      </div>
      <nav aria-label="상세 현황으로 이동" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <Link className={cardClass} to={detail('requests')}>
          <section aria-label="오늘의 요청 현황" className="flex min-w-0 flex-1 flex-col">
            <span className="text-sm font-semibold text-ink-muted">오늘 요청</span>
            {daily.status === 'loading' ? <strong role="status" className="mt-3 text-3xl font-bold tabular-nums text-ink">불러오는 중…</strong>
              : daily.status === 'error' ? <p role="alert" className="mt-3 mb-0 text-sm font-semibold text-danger">오늘 기록 조회 실패</p>
                : !todayInRange ? <p className="mt-3 mb-0 text-sm font-semibold text-danger">오늘 기록 확인 불가 · 이전 기간의 기록입니다.</p>
                  : todayRequests === undefined ? <p className="mt-3 mb-0 text-sm font-semibold text-ink-muted">오늘 기록 없음</p>
                    : <strong className="mt-3 text-3xl font-bold tabular-nums text-ink">{todayRequests.toLocaleString('ko-KR')}건</strong>}
            {daily.status === 'ready' && (daily.stale || daily.refreshing || requests.status !== 'ready') && <SourceTime state={daily} />}
          </section>
          <span className="mt-4 text-sm font-semibold text-brand-primary">요청과 추적 보기 →</span>
        </Link>
        <Link className={cardClass} to={`/ops/usage/requests?${new URLSearchParams({ ...(isExample ? { example: '1' } : {}), view: 'responses' })}`}><span className="text-sm font-semibold text-ink-muted">요청 응답 · 최근 7일 (UTC)</span><strong className={`mt-3 text-3xl font-bold tabular-nums ${requests.status === 'error' ? 'text-danger' : 'text-ink'}`}>{requestValue}</strong><span className="mt-2 text-sm leading-6 text-ink-muted">{requestTotals?.requests ? `정상 응답 ${requestTotals.success.toLocaleString('ko-KR')}건 · 서버 오류 ${requestTotals.errors.toLocaleString('ko-KR')}건` : '기록된 HTTP 응답 기준'}</span><span className="mt-1 text-xs leading-5 text-ink-muted">{requests.status === 'ready' ? `${requests.data.from} ~ ${requests.data.to} UTC` : '최근 7일 · UTC'}</span><SourceTime state={requests} />
          <span className="mt-4 text-sm font-semibold text-brand-primary">응답 현황 보기 →</span></Link>
        <Link className={cardClass} to={detail('models')}><span className="text-sm font-semibold text-ink-muted">수집된 모델 실행 오류</span><strong className={`mt-3 text-3xl font-bold tabular-nums ${models.status === 'error' || (modelTotals?.errors ?? 0) > 0 ? 'text-danger' : 'text-ink'}`}>{modelValue}</strong><span className="mt-2 text-sm leading-6 text-ink-muted">{modelTotals?.observed ? `수집 ${modelTotals.observed.toLocaleString('ko-KR')}건 · 종료 ${modelTotals.completed.toLocaleString('ko-KR')}건 중` : '추적 서버에 수집된 실행만'}</span><span className="mt-1 text-xs leading-5 text-ink-muted">최근 24시간 · {import.meta.env.DEV && import.meta.env.MODE === 'development' ? '개발' : '운영'} 환경</span><SourceTime state={models} /><span className="mt-4 text-sm font-semibold text-brand-primary">모델 상세 보기 →</span></Link>
        <Link className={cardClass} to={detail('jobs')}><span className="text-sm font-semibold text-ink-muted">완료된 작업</span><strong className={`mt-3 text-3xl font-bold tabular-nums ${jobs.status === 'error' ? 'text-danger' : 'text-ink'}`}>{jobValue}</strong><span className="mt-2 text-sm leading-6 text-ink-muted">{jobTotals?.total ? `실패 ${jobTotals.failed.toLocaleString('ko-KR')}건 · 대기·진행 ${jobTotals.active.toLocaleString('ko-KR')}건` : '접수 후 성공적으로 끝난 작업'}</span><span className="mt-1 text-xs leading-5 text-ink-muted">{jobs.status === 'ready' ? `접수일 ${jobs.data.from} · UTC` : '오늘 접수 · UTC'}</span><SourceTime state={jobs} /><span className="mt-4 text-sm font-semibold text-brand-primary">작업 상세 보기 →</span></Link>
        <Link className={cardClass} to={detail('costs')}><span className="text-sm font-semibold text-ink-muted">앱 기록 추정 비용</span><strong className={`mt-3 break-all text-3xl font-bold tabular-nums ${costs.status === 'error' || costs.status === 'forbidden' ? 'text-danger' : 'text-ink'}`}>{costValue}</strong>{(containsTestData || costNote) && <span className="mt-2 text-sm leading-6 text-ink-muted">{[containsTestData && '테스트 기록 포함', costNote].filter(Boolean).join(' · ')}</span>}<span className="mt-1 text-xs leading-5 text-ink-muted">{costs.status === 'ready' ? `${costs.data.from} ~ ${costs.data.to} UTC` : '이번 달 · UTC'}</span><SourceTime state={costs} /><span className="mt-4 text-sm font-semibold text-brand-primary">비용 상세 보기 →</span></Link>
      </nav>
    </section>

    <section aria-label="날짜별 요청 추세" className="rounded-xl border border-line bg-white p-5 sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3"><div className="min-w-0"><MonitoringHelp label="요청 추세" title={<h2 className="m-0 text-lg font-bold tracking-tight text-ink">최근 요청 추세</h2>}><p className="m-0">기능 오류는 기록된 요청 오류(4xx)·서버 오류(5xx)와 추적 서버에서 수집된 실행 오류를 합산합니다. 같은 장애가 중복 기록될 수 있습니다. 실행 기록은 {import.meta.env.DEV && import.meta.env.MODE === 'development' ? '개발' : '운영'} 환경 기준이며 기록이 없으면 0건으로 계산하지 않습니다.</p></MonitoringHelp></div><Link to={detail('requests')} className={`${styles.secondaryButton} min-h-11`}>요청 통계 보기</Link></div>
      <form className="mt-4 flex flex-wrap items-end gap-3" onSubmit={(event) => { event.preventDefault(); applyTrendRange() }}>
        <label className="grid gap-1 text-xs font-semibold text-ink-muted">시작일 (UTC)<input type="date" value={trendFrom} onChange={(event) => setTrendFrom(event.target.value)} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink" /></label>
        <label className="grid gap-1 text-xs font-semibold text-ink-muted">종료일 (UTC)<input type="date" value={trendTo} onChange={(event) => setTrendTo(event.target.value)} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink" /></label>
        <button type="submit" className="min-h-11 rounded-lg border border-line bg-white px-4 text-sm font-semibold text-ink">기간 적용</button>
      </form>
      {trendError && <p role="alert" className="mt-2 text-sm text-danger">{trendError}</p>}
      {trend.status === 'loading' ? <p role="status" className="mt-4 text-sm text-ink-muted">날짜별 기록을 불러오는 중…</p>
        : trend.status === 'error' ? <p role="alert" className="mt-4 text-sm text-danger">날짜별 기록을 불러오지 못했습니다. <button type="button" onClick={() => setTrendRevision((value) => value + 1)} className="font-bold underline">다시 조회</button></p>
          : <>{trendErrors.status === 'ready' && trendErrors.dailyErrors !== null && trendErrorsFetchedAt !== null && <SourceTime state={{ ...trend, fetchedAt: trend.stale ? trend.fetchedAt : Math.max(trend.fetchedAt, trendErrorsFetchedAt) }} />}<DailyTrend data={trend.data} functionErrors={trendErrors} incompleteDates={trend.data.days.filter((day) => day.features.some((row) => !requestToTrace[row.feature])).map((day) => day.date)} />{trendErrors.status === 'error' && <button type="button" onClick={() => setTrendRevision((value) => value + 1)} className="text-sm font-bold text-brand-primary underline">기능 오류 다시 조회</button>}</>}
    </section>

  </>
}
