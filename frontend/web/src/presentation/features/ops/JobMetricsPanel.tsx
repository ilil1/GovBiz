import { useEffect, useRef, useState, type ReactNode } from 'react'
import { z } from 'zod'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { MonitoringHelp } from './MonitoringHelp'
import { useMonitoringDemo } from './MonitoringDemoContext'
import { createMonitoringRequest, MonitoringResponseError, monitoringFailureMessage, requireMonitoringResponse } from './monitoringRequest'

const count = z.number().int().nonnegative()
const jobSchema = z.object({
  feature: z.enum(['APPLICATION_DISCOVERY', 'APPLICATION_DOCUMENT', 'COMBINATION_REVIEW']),
  total: count, queued: count, running: count, succeeded: count, failed: count,
  interrupted: count, unknown: count, durationSamples: count,
  averageDurationMs: z.number().finite().nonnegative().nullable(),
}).refine((row) => row.total === row.queued + row.running + row.succeeded + row.failed + row.interrupted + row.unknown
  && row.durationSamples <= row.total && (row.durationSamples > 0 || row.averageDurationMs === null))
const responseSchema = z.object({
  from: z.iso.date(), to: z.iso.date(), scope: z.literal('stored-ai-jobs'), features: z.array(jobSchema),
}).refine((value) => new Set(value.features.map((row) => row.feature)).size === value.features.length)
type Result = z.infer<typeof responseSchema>
const requestRowSchema = z.object({
  feature: z.string(), total: count, success: count, accepted: count, clientErrors: count,
  serverErrors: count, other: count,
}).refine((row) => row.total === row.success + row.accepted + row.clientErrors + row.serverErrors + row.other)
const requestResponseSchema = z.object({
  from: z.iso.date(), to: z.iso.date(), scope: z.literal('core-http-requests'), features: z.array(requestRowSchema),
}).refine((value) => new Set(value.features.map((row) => row.feature)).size === value.features.length)
type RequestResult = z.infer<typeof requestResponseSchema>
export type JobMetricsSummary =
  | { status: 'loading' | 'error' | 'empty' }
  | { status: 'ready'; succeeded: number; failed: number; from: string; to: string }

const labels: Record<Result['features'][number]['feature'], string> = {
  APPLICATION_DISCOVERY: '신청 양식 찾기',
  APPLICATION_DOCUMENT: '신청 문서 만들기',
  COMBINATION_REVIEW: '중복 지원 검토',
}
const duration = (ms: number | null) => ms === null ? '기록 없음' : `${(ms / 1000).toLocaleString('ko-KR', { maximumFractionDigits: 1 })}초`
const dayMs = 86_400_000
const utcDate = (time: number) => new Date(time).toISOString().slice(0, 10)
const initialPeriod = () => {
  const today = Date.parse(`${utcDate(Date.now())}T00:00:00Z`)
  return { from: utcDate(today - 13 * dayMs), to: utcDate(today) }
}
const seoulTime = (time: number) => new Intl.DateTimeFormat('ko-KR', {
  timeZone: 'Asia/Seoul', year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
}).format(time)

/** 접수 응답과 실제 작업 결과를 구분해 보여줍니다. */
export function JobMetricsPanel({ onExpired, onSummaryChange, detailPage = false, sharedDays, sharedAsOf, sharedRevision, headerActions, filterActions }: { onExpired: () => void; onSummaryChange?: (summary: JobMetricsSummary) => void; detailPage?: boolean; sharedDays?: string; sharedAsOf?: Date; sharedRevision?: number; headerActions?: ReactNode; filterActions?: ReactNode }) {
  const { isExample, monitoringFetch } = useMonitoringDemo()
  const [detailOpen, setDetailOpen] = useState(detailPage)
  const [localDays, setDays] = useState('7')
  const days = sharedDays ?? localDays
  const [revision, setRevision] = useState(0)
  const [periodRevision, setPeriodRevision] = useState(0)
  const [data, setData] = useState<Result | null>(null)
  const [error, setError] = useState('')
  const [period, setPeriod] = useState(initialPeriod)
  const [appliedPeriod, setAppliedPeriod] = useState(period)
  const [periodError, setPeriodError] = useState('')
  const [completedAt, setCompletedAt] = useState<number | null>(null)
  const now = sharedAsOf ?? new Date()
  const utcToday = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate())
  const to = detailPage ? appliedPeriod.to : new Date(utcToday).toISOString().slice(0, 10)
  const from = detailPage ? appliedPeriod.from : new Date(utcToday - (Number(days) - 1) * dayMs).toISOString().slice(0, 10)
  const expiry = useRef(onExpired); expiry.current = onExpired
  const report = useRef(onSummaryChange); report.current = onSummaryChange
  const requests = useImmediateRequestResults(from, to, onExpired, sharedRevision, periodRevision)

  useEffect(() => {
    if (data?.from === from && data.to === to && requests.data?.from === from && requests.data.to === to) setCompletedAt(Date.now())
  }, [data, requests.data, from, to])

  const applyPeriod = () => {
    const start = Date.parse(`${period.from}T00:00:00Z`)
    const end = Date.parse(`${period.to}T00:00:00Z`)
    if (!z.iso.date().safeParse(period.from).success || !z.iso.date().safeParse(period.to).success || end < start || end - start >= 31 * dayMs) {
      setPeriodError('시작일과 종료일을 확인해 주세요. 최대 31일을 조회할 수 있습니다.')
      return
    }
    setPeriodError(''); setCompletedAt(null); setData(null); setAppliedPeriod(period); setPeriodRevision((value) => value + 1)
  }

  useEffect(() => {
    const request = createMonitoringRequest()
    const query = new URLSearchParams({ from, to })
    setData(null); setError(''); report.current?.({ status: 'loading' })
    monitoringFetch(`/api/v1/admin/ai-request-metrics/jobs?${query}`, {
      credentials: 'same-origin', cache: 'no-store', signal: request.signal,
    }).then(async (response) => {
      if (response.status === 401 || response.status === 403) { if (request.isActive()) expiry.current(); return }
      requireMonitoringResponse(response)
      const parsed = responseSchema.safeParse(await response.json().catch(() => { throw new MonitoringResponseError('invalid') }))
      if (!parsed.success || parsed.data.from !== from || parsed.data.to !== to) throw new MonitoringResponseError('invalid')
      if (request.isActive()) {
        setData(parsed.data)
        const total = parsed.data.features.reduce((sum, row) => sum + row.total, 0)
        const succeeded = parsed.data.features.reduce((sum, row) => sum + row.succeeded, 0)
        const failed = parsed.data.features.reduce((sum, row) => sum + row.failed, 0)
        report.current?.(total ? { status: 'ready', succeeded, failed, from, to } : { status: 'empty' })
      }
    }).catch((reason: unknown) => { if (request.isActive()) { setError(monitoringFailureMessage(reason, '작업 결과를')); report.current?.({ status: 'error' }) } }).finally(request.finish)
    return request.cancel
  }, [from, to, revision, sharedRevision, periodRevision, monitoringFetch])

  return <section className={`${styles.card} min-w-0`} aria-label="작업 결과">
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div><MonitoringHelp label="작업 결과" title={<h2 className="m-0 text-lg font-bold tracking-tight text-ink">작업 결과</h2>}>저장 작업의 성공 건수와 HTTP 정상 응답을 구분해 보여줍니다. 정상 응답이 작업의 완료나 답변의 정확성을 보장하지는 않습니다. 저장 작업은 같은 작업을 다시 접수해도 한 건으로 세며 삭제된 작업은 포함되지 않습니다. HTTP 요청은 일부 기록이 빠질 수 있습니다.</MonitoringHelp>{isExample && <p className="mt-2 mb-0 text-xs font-bold text-warning">예시 데이터 · 실제 기록 아님</p>}</div>
      {headerActions}
      {!detailPage && sharedDays === undefined && <label className="grid gap-1 text-xs font-semibold text-ink-muted">접수 기간 (UTC)<select value={days} onChange={(event) => setDays(event.target.value)} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink focus-visible:outline-2 focus-visible:outline-brand-primary"><option value="1">오늘</option><option value="7">최근 7일</option><option value="30">최근 30일</option></select></label>}
    </div>
    {filterActions}
    {detailPage && <>
      <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => { event.preventDefault(); applyPeriod() }}>
        <label className="grid gap-1 text-xs font-semibold text-ink-muted">시작일 (UTC)<input type="date" value={period.from} onChange={(event) => setPeriod((value) => ({ ...value, from: event.target.value }))} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink" /></label>
        <label className="grid gap-1 text-xs font-semibold text-ink-muted">종료일 (UTC)<input type="date" value={period.to} onChange={(event) => setPeriod((value) => ({ ...value, to: event.target.value }))} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink" /></label>
        <button type="submit" className={styles.secondaryButton}>기간 적용</button>
        {completedAt !== null && <span className="text-xs text-ink-muted">조회 완료 {seoulTime(completedAt)} (한국 시간)</span>}
      </form>
      {periodError && <p role="alert" className="m-0 text-sm text-danger">{periodError}</p>}
    </>}
    {!detailPage && <p className="m-0 text-xs leading-5 text-ink-muted">{from} ~ {to} UTC 기준입니다.</p>}
    {error ? <div className="rounded-xl bg-danger-soft p-4 text-sm text-danger" role="alert">저장 작업: {error} <button type="button" className="min-h-10 font-bold underline focus-visible:outline-2 focus-visible:outline-danger" onClick={() => { setCompletedAt(null); setRevision((value) => value + 1) }}>저장 작업 다시 조회</button></div>
      : !data && <p role="status" className="text-sm text-ink-muted">저장 작업을 불러오고 있습니다.</p>}
    {requests.error ? <div role="alert" className="rounded-xl bg-danger-soft p-4 text-sm text-danger">HTTP 요청: {requests.error} <button type="button" className="min-h-10 font-bold underline focus-visible:outline-2 focus-visible:outline-danger" onClick={() => { setCompletedAt(null); requests.retry() }}>요청 결과 다시 조회</button></div>
      : !requests.data && <p role="status" className="text-sm text-ink-muted">요청 결과를 불러오고 있습니다.</p>}
    <details open={detailOpen} onToggle={(event) => setDetailOpen(event.currentTarget.open)} className="pt-3">
      <summary className="min-h-11 cursor-pointer content-center text-sm font-bold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">기능별 완료와 정상 응답 보기</summary>
      <p className="mt-1 mb-3 text-xs leading-5 text-ink-muted">저장 작업의 성공 건수와 HTTP 정상 응답은 서로 다른 기준으로 표시합니다.</p>
      <div className="grid gap-3 lg:grid-cols-3" role="group" aria-label="작업 종류별 결과">
        {data && (Object.keys(labels) as (keyof typeof labels)[]).map((feature) => {
          const row = data.features.find((item) => item.feature === feature)
          return <article key={feature} className="min-w-0 rounded-2xl border border-line bg-[#fafbfa] p-4">
            <div className="flex flex-wrap items-baseline justify-between gap-2"><h3 className="m-0 text-sm font-bold text-ink">{labels[feature]}</h3><span className="text-xs text-ink-muted">저장 작업</span></div>
            {!row || row.total === 0 ? <p className="mt-4 mb-1 text-sm text-ink-muted">이 기간에 저장된 작업이 없습니다.</p> : <>
              <p className="mt-3 mb-0 text-2xl font-bold tabular-nums tracking-tight text-ink">{row.succeeded.toLocaleString('ko-KR')}<span className="ml-1 text-sm font-normal text-ink-muted">건 성공</span></p>
              <details className="mt-3 border-t border-line pt-3 text-xs text-ink-muted">
                <summary className="min-h-10 cursor-pointer content-center font-semibold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">다른 상태와 전체 처리 시간 보기</summary>
                <p className="mt-2 mb-0">총 {row.total.toLocaleString('ko-KR')}건 · 대기 {row.queued.toLocaleString('ko-KR')}건 · 진행 {row.running.toLocaleString('ko-KR')}건 · <span className={row.failed ? 'font-bold text-danger' : ''}>실패 {row.failed.toLocaleString('ko-KR')}건</span></p>
                {(row.interrupted > 0 || row.unknown > 0) && <p className="mt-1 mb-0">중단 {row.interrupted.toLocaleString('ko-KR')}건 · 확인 필요 {row.unknown.toLocaleString('ko-KR')}건</p>}
                <p className="mt-2 mb-0">종료 작업 전체 평균 {duration(row.averageDurationMs)} · 시간 기록 {row.durationSamples.toLocaleString('ko-KR')}건</p>
                <p className="mt-1 mb-0">성공과 실패 등 종료된 작업의 평균이며 시간 기록이 없는 작업은 제외됩니다.</p>
              </details>
            </>}
          </article>
        })}
        {requests.data && <ImmediateRequestResults data={requests.data} />}
      </div>
    </details>
  </section>
}

const immediateFeatures = [
  ['AI_SEARCH', '공고 검색'],
  ['EVIDENCE_QUESTION', '공고 근거 답변'],
  ['GOV_AGENT', '관리자 에이전트'],
] as const

function useImmediateRequestResults(from: string, to: string, onExpired: () => void, sharedRevision?: number, periodRevision?: number) {
  const { monitoringFetch } = useMonitoringDemo()
  const [data, setData] = useState<RequestResult | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const expiry = useRef(onExpired); expiry.current = onExpired
  useEffect(() => {
    const request = createMonitoringRequest()
    const query = new URLSearchParams({ from, to })
    setData(null); setError('')
    monitoringFetch(`/api/v1/admin/ai-request-metrics?${query}`, {
      credentials: 'same-origin', cache: 'no-store', signal: request.signal,
    }).then(async (response) => {
      if (response.status === 401 || response.status === 403) { if (request.isActive()) expiry.current(); return }
      requireMonitoringResponse(response)
      const parsed = requestResponseSchema.safeParse(await response.json().catch(() => { throw new MonitoringResponseError('invalid') }))
      if (!parsed.success || parsed.data.from !== from || parsed.data.to !== to) throw new MonitoringResponseError('invalid')
      if (request.isActive()) setData(parsed.data)
    }).catch((reason: unknown) => {
      if (request.isActive()) setError(monitoringFailureMessage(reason, '요청 결과를'))
    }).finally(request.finish)
    return request.cancel
  }, [from, to, revision, sharedRevision, periodRevision, monitoringFetch])
  return { data, error, retry: () => setRevision((value) => value + 1) }
}

function ImmediateRequestResults({ data }: { data: RequestResult }) {
  return <>
    {immediateFeatures.map(([feature, label]) => {
      const row = data.features.find((item) => item.feature === feature)
      return <article key={feature} className="min-w-0 rounded-2xl border border-line bg-[#fafbfa] p-4">
        <div className="flex flex-wrap items-baseline justify-between gap-2"><h3 className="m-0 text-sm font-bold text-ink">{label}</h3><span className="text-xs text-ink-muted">HTTP 요청</span></div>
        {!row || row.total === 0 ? <p className="mt-3 mb-0 text-sm text-ink-muted">기록된 요청이 없습니다. 요청이 없었거나 기록되지 않았을 수 있습니다.</p> : <>
          <p className="mt-3 mb-0 text-2xl font-bold tabular-nums tracking-tight text-ink">{row.success.toLocaleString('ko-KR')}<span className="ml-1 text-sm font-normal text-ink-muted">건 정상 응답</span></p>
          <details className="mt-3 border-t border-line pt-3 text-xs text-ink-muted">
            <summary className="min-h-10 cursor-pointer content-center font-semibold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">다른 응답 상태 보기</summary>
            <p className="mt-2 mb-0">기록된 요청 {row.total.toLocaleString('ko-KR')}건 · 요청 오류 {row.clientErrors.toLocaleString('ko-KR')}건 · 서버 오류 {row.serverErrors.toLocaleString('ko-KR')}건</p>
            {(row.accepted > 0 || row.other > 0) && <p className="mt-1 mb-0">접수 {row.accepted.toLocaleString('ko-KR')}건 · 그 밖의 응답 {row.other.toLocaleString('ko-KR')}건</p>}
          </details>
        </>}
      </article>
    })}
  </>
}
