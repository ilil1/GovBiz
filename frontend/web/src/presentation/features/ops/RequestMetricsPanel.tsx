import { useEffect, useRef, useState, type ReactNode } from 'react'
import { z } from 'zod'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { MonitoringHelp } from './MonitoringHelp'
import { DailyTrend } from './DailyTrend'
import { useMonitoringDemo } from './MonitoringDemoContext'
import { createMonitoringRequest, MonitoringResponseError, monitoringFailureMessage, requireMonitoringResponse } from './monitoringRequest'
import { dailySchema, labels, requestToTrace, responseSchema } from './requestMetricSchemas'

type Result = z.infer<typeof responseSchema>
export type RequestFeature = Result['features'][number]
export type RequestLookupStatus = 'loading' | 'error' | 'ready'
export type TraceErrorSummary = { status: 'loading' } | { status: 'error' } | { status: 'ready'; total: number; complete: boolean; dailyErrors: Array<{ date: string; errors: number }> | null; dailyFeatures: Array<{ date: string; feature: string; errors: number }> | null }
export const featureErrorHelp = '기능 오류는 기록된 HTTP 요청 오류(4xx)와 서버 오류(5xx), 추적 서버에 수집된 종료 실행의 오류를 합한 건수입니다. 날짜별 실행 오류는 실행을 시작한 UTC 날짜에 집계합니다. 같은 장애가 여러 기록에 포함될 수 있으며 저장 작업의 별도 실패는 포함하지 않습니다. HTTP 기록에는 실행 환경 필터가 적용되지 않고 실행 기록에는 선택한 환경이 적용됩니다. 일부 기록이 없으면 확인된 건수와 미확인 범위를 표시합니다.'
type Daily = z.infer<typeof dailySchema>
export type RequestMetricsSummary =
  | { status: 'loading' | 'error' | 'empty' }
  | { status: 'ready'; total: number; serverErrors: number; from: string; to: string }
function duration(value: number | null, samples: number): string {
  if (!samples) return '미측정'
  return value === null ? '120초 초과' : `${(value / 1000).toLocaleString('ko-KR', { maximumFractionDigits: 3 })}초 이하`
}

type DateRange = { from: string; to: string }

export function RequestMetricsPanel({ onExpired, onSummaryChange, detailPage = false, sharedDays, sharedAsOf, sharedRevision, headerActions, traceMetrics }: { onExpired: () => void; onSummaryChange?: (summary: RequestMetricsSummary) => void; detailPage?: boolean; sharedDays?: string; sharedAsOf?: Date; sharedRevision?: number; headerActions?: ReactNode; traceMetrics?: (features: RequestFeature[], dates: DateRange, applyDates: (dates: DateRange) => void, filterTarget: HTMLDivElement | null, requestStatus: RequestLookupStatus, reportTraceErrors: (summary: TraceErrorSummary) => void) => ReactNode }) {
  const { isExample, monitoringFetch } = useMonitoringDemo()
  const [days, setDays] = useState('7')
  const [localRange, setRange] = useState('7')
  const range = sharedDays ?? localRange
  const usesSharedDates = Boolean(traceMetrics)
  const [asOf, setAsOf] = useState(() => new Date())
  const [selectedDates, setSelectedDates] = useState<DateRange>(() => {
    const today = Date.parse(`${new Date().toISOString().slice(0, 10)}T00:00:00Z`)
    return { from: new Date(today - 6 * 86_400_000).toISOString().slice(0, 10), to: new Date(today).toISOString().slice(0, 10) }
  })
  const [data, setData] = useState<Result | null>(null)
  const [error, setError] = useState('')
  const [daily, setDaily] = useState<Daily | null>(null)
  const [dailyError, setDailyError] = useState('')
  const [dailyOpen, setDailyOpen] = useState(detailPage)
  const [featureOpen, setFeatureOpen] = useState(detailPage)
  const [dailyRevision, setDailyRevision] = useState(0)
  const [lookupRevision, setLookupRevision] = useState(0)
  const [filterTarget, setFilterTarget] = useState<HTMLDivElement | null>(null)
  const [traceErrors, setTraceErrors] = useState<TraceErrorSummary>({ status: 'loading' })
  const expiry = useRef(onExpired); expiry.current = onExpired
  const report = useRef(onSummaryChange); report.current = onSummaryChange
  const totals = data?.features.reduce((acc, row) => ({
    requests: acc.requests + row.total,
    success: acc.success + row.success,
    serverErrors: acc.serverErrors + row.serverErrors,
    clientErrors: acc.clientErrors + row.clientErrors,
    accepted: acc.accepted + row.accepted,
    other: acc.other + row.other,
  }), { requests: 0, success: 0, serverErrors: 0, clientErrors: 0, accepted: 0, other: 0 })
  const missingErrorRecords = !!data && (data.features.length === 0 || data.features.some((row) => !requestToTrace[row.feature]) || (traceErrors.status === 'ready' && !traceErrors.complete))
  useEffect(() => {
    const request = createMonitoringRequest()
    const selectedDate = sharedAsOf ?? asOf
    const today = Date.UTC(selectedDate.getUTCFullYear(), selectedDate.getUTCMonth(), selectedDate.getUTCDate())
    const from = usesSharedDates ? selectedDates.from : new Date(today - (Number(range) - 1) * 86_400_000).toISOString().slice(0, 10)
    const to = usesSharedDates ? selectedDates.to : new Date(today).toISOString().slice(0, 10)
    const query = new URLSearchParams({ from, to })
    setData(null); setError(''); report.current?.({ status: 'loading' })
    monitoringFetch(`/api/v1/admin/ai-request-metrics?${query}`, { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
      .then(async (response) => {
        if (response.status === 401 || response.status === 403) { expiry.current(); return }
        requireMonitoringResponse(response)
        const parsed = responseSchema.safeParse(await response.json().catch(() => { throw new MonitoringResponseError('invalid') }))
        if (!parsed.success || parsed.data.from !== from || parsed.data.to !== to) throw new MonitoringResponseError('invalid')
        if (request.isActive()) {
          setData(parsed.data)
          const total = parsed.data.features.reduce((sum, row) => sum + row.total, 0)
          const serverErrors = parsed.data.features.reduce((sum, row) => sum + row.serverErrors, 0)
          report.current?.(total ? { status: 'ready', total, serverErrors, from, to } : { status: 'empty' })
        }
      }).catch((reason: unknown) => { if (request.isActive()) { setError(monitoringFailureMessage(reason, '요청 현황을')); report.current?.({ status: 'error' }) } }).finally(request.finish)
    return request.cancel
  }, [range, asOf, sharedAsOf, sharedRevision, selectedDates.from, selectedDates.to, lookupRevision, usesSharedDates, monitoringFetch])
  useEffect(() => {
    if (!dailyOpen) return
    const request = createMonitoringRequest()
    const selectedDate = sharedAsOf ?? asOf
    const today = Date.UTC(selectedDate.getUTCFullYear(), selectedDate.getUTCMonth(), selectedDate.getUTCDate())
    const from = usesSharedDates ? selectedDates.from : new Date(today - (Number(range) - 1) * 86_400_000).toISOString().slice(0, 10)
    const to = usesSharedDates ? selectedDates.to : new Date(today).toISOString().slice(0, 10)
    const query = new URLSearchParams({ from, to })
    setDaily(null); setDailyError('')
    monitoringFetch(`/api/v1/admin/ai-request-metrics/daily?${query}`, { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
      .then(async (response) => {
        if (response.status === 401 || response.status === 403) { expiry.current(); return }
        requireMonitoringResponse(response)
        const parsed = dailySchema.safeParse(await response.json().catch(() => { throw new MonitoringResponseError('invalid') }))
        if (!parsed.success || parsed.data.from !== from || parsed.data.to !== to) throw new MonitoringResponseError('invalid')
        if (request.isActive()) setDaily(parsed.data)
      }).catch((reason: unknown) => { if (request.isActive()) setDailyError(monitoringFailureMessage(reason, '날짜별 기록을')) }).finally(request.finish)
    return request.cancel
  }, [range, asOf, sharedAsOf, sharedRevision, selectedDates.from, selectedDates.to, lookupRevision, usesSharedDates, dailyOpen, dailyRevision, monitoringFetch])
  return <section className={`${styles.card} min-w-0`} aria-label="AI 기능 HTTP 요청 집계">
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="max-w-2xl">
        <MonitoringHelp label="요청 통계" title={<h2 className="m-0 text-lg font-bold tracking-tight text-ink">요청 통계</h2>}>
          Core에서 기록한 HTTP 응답을 UTC 날짜로 집계합니다. 저장 실패·프로세스 종료나 Core 도착 전의 실패는 빠질 수 있으며 평가 요청이 포함될 수 있습니다. 최근 요청은 잠시 후 반영될 수 있습니다. 요청 오류는 입력·로그인 오류 등을, 서버 오류는 서비스 처리 실패를 포함합니다. 기록이 AI 모델 호출을 뜻하지는 않습니다. 기능별 실행은 추적 서버에 기록된 시작 단계를 집계합니다. 환경이 기록되지 않은 실행은 전체 환경 또는 환경 미기록에서 확인할 수 있습니다. 실행 오류·주의는 종료된 실행을 기준으로 하며 시간은 측정된 실행만 사용합니다.
        </MonitoringHelp>
        {isExample && !detailPage && <p className="mt-2 mb-0 text-xs font-bold text-warning">예시 데이터 · 실제 기록 아님</p>}
      </div>
      {headerActions ?? (sharedDays === undefined && <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); setRange(days); setAsOf(new Date()) }}>
        <label className="grid gap-1 text-xs font-semibold text-ink-muted">확인 기간<select value={days} onChange={(event) => setDays(event.target.value)} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink focus-visible:outline-2 focus-visible:outline-brand-primary">
          <option value="1">오늘 (UTC)</option><option value="7">최근 7일 (UTC)</option><option value="30">최근 30일 (UTC)</option>
        </select></label>
        <button className={styles.secondaryButton}>요청 현황 보기</button>
      </form>)}
    </div>
    {traceMetrics && <div ref={setFilterTarget} />}
    {error ? <div className="rounded-xl border border-[#f0c7cb] bg-danger-soft p-4 text-sm text-danger" role="alert"><p className="m-0">{error}</p><button className="mt-2 min-h-10 font-bold underline focus-visible:outline-2 focus-visible:outline-danger" type="button" onClick={() => setAsOf(new Date())}>다시 조회</button></div> : !data ? <p className="text-sm text-ink-muted" role="status">요청 현황을 불러오고 있습니다.</p> : !data.features.length && <div className="rounded-xl border border-dashed border-[#bed4c4] bg-[#f6faf7] p-5"><p className="m-0 text-sm font-bold text-ink">이 기간에 저장된 요청 기록이 없습니다.</p><p className="mt-1 mb-0 text-sm leading-6 text-ink-muted">AI 기능을 사용한 요청이 없었거나 기록되지 않았을 수 있어요. 다른 기간도 확인해 보세요.</p></div>}
    {(traceMetrics || !!data?.features.length) && <dl className={`grid grid-cols-2 gap-4 border-y border-line py-4 ${(totals?.other ?? 0) > 0 ? 'lg:grid-cols-4' : 'lg:grid-cols-3'}`} aria-label="요청 요약">
      <SummaryMetric label="기록된 요청" value={error ? '조회 불가' : !data ? '조회 중…' : data.features.length ? `${totals!.requests.toLocaleString('ko-KR')}건` : '미기록'} />
      <SummaryMetric label="정상 응답" value={error ? '조회 불가' : !data ? '조회 중…' : data.features.length ? `${totals!.success.toLocaleString('ko-KR')}건` : '미기록'} />
      {traceMetrics ? <SummaryMetric label="기능 오류" value={error ? '조회 불가' : !data || traceErrors.status === 'loading' ? '조회 중…' : traceErrors.status === 'error' ? '조회 불가' : `${(totals!.clientErrors + totals!.serverErrors + traceErrors.total).toLocaleString('ko-KR')}건`} note={!error && data && traceErrors.status === 'ready' && missingErrorRecords ? '일부 기록 미확인' : undefined} attention={!error && !!data && traceErrors.status === 'ready' && totals!.clientErrors + totals!.serverErrors + traceErrors.total > 0} help={featureErrorHelp} /> : <SummaryMetric label="서버 오류 (5xx)" value={`${totals!.serverErrors.toLocaleString('ko-KR')}건`} attention={totals!.serverErrors > 0} />}
      {(totals?.other ?? 0) > 0 && <SummaryMetric label="그 밖의 응답" value={`${totals!.other.toLocaleString('ko-KR')}건`} note="위 항목에 포함되지 않은 응답" />}
    </dl>}
    {(traceMetrics || !!data?.features.length) && <details open={featureOpen} onToggle={(event) => setFeatureOpen(event.currentTarget.open)} className="pt-3">
          <summary className="min-h-11 cursor-pointer content-center text-sm font-bold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">{traceMetrics ? '기능별 요청과 실행 살펴보기' : '기능별 요청과 응답 시간 보기'}</summary>
          {!traceMetrics && !!data?.features.length && <div className="divide-y divide-line border-t border-line">
          {data.features.map((row) => <article key={row.feature} className="min-w-0 py-4">
            <div className="flex flex-wrap items-baseline justify-between gap-2"><h3 className="m-0 text-base font-bold text-ink">{labels[row.feature] ?? row.feature}</h3><p className="m-0 text-sm text-ink-muted">기록된 요청 {row.total.toLocaleString('ko-KR')}건</p></div>
            <RequestFeatureDetails row={row} />
          </article>)}
          </div>}
          {traceMetrics?.(data?.features ?? [], selectedDates, (dates) => { setTraceErrors({ status: 'loading' }); setData(null); setDaily(null); setSelectedDates(dates); setLookupRevision((value) => value + 1) }, filterTarget, error ? 'error' : data ? 'ready' : 'loading', setTraceErrors)}
        </details>}
    <details open={dailyOpen} className="border-t border-line pt-3" onToggle={(event) => setDailyOpen(event.currentTarget.open)}>
      <summary className="min-h-10 cursor-pointer content-center text-sm font-bold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">날짜별 요청 기록 보기</summary>
      {dailyError ? <div role="alert" className="mt-3 text-sm text-danger"><p>{dailyError}</p><button type="button" className="min-h-10 font-bold underline" onClick={() => setDailyRevision((value) => value + 1)}>날짜별 기록 다시 조회</button></div> : !daily ? <p role="status" className="mt-3 text-sm">날짜별 기록을 불러오고 있습니다.</p> : <DailyTable data={daily} functionErrors={traceMetrics ? traceErrors : undefined} />}
    </details>
  </section>
}

export function RequestFeatureDetails({ row, showTiming = true, showAccepted = true, documentSuccess, children }: { row: RequestFeature; showTiming?: boolean; showAccepted?: boolean; documentSuccess?: string; children?: ReactNode }) {
  const showClientErrors = !['AI_SEARCH', 'EVIDENCE_QUESTION', 'GOV_AGENT'].includes(row.feature)
  return <>
            <dl className={`mt-3 grid grid-cols-2 gap-x-4 gap-y-3 ${children ? 'sm:grid-cols-3 xl:grid-cols-6' : showAccepted ? (showClientErrors ? 'sm:grid-cols-4' : 'sm:grid-cols-3') : (showClientErrors ? 'sm:grid-cols-3' : '')}`}>
              {documentSuccess === undefined ? <Metric label="정상 응답" value={`${row.success.toLocaleString('ko-KR')}건`} /> : <DocumentSuccessMetric value={documentSuccess} />}
              {showAccepted && <Metric label="접수" value={`${row.accepted.toLocaleString('ko-KR')}건`} />}
              {showClientErrors && <Metric label="요청 오류 (4xx)" value={`${row.clientErrors.toLocaleString('ko-KR')}건`} />}
              <Metric label="서버 오류 (5xx)" value={`${row.serverErrors.toLocaleString('ko-KR')}건`} attention={row.serverErrors > 0} />
              {children}
            </dl>
            {showTiming ? <div className="mt-4 rounded-xl bg-surface-muted p-3">
              <div className="grid gap-3 text-sm leading-6 sm:grid-cols-3">
                <p className="m-0 text-ink-muted">서버 오류 비율 <strong className={`block text-lg tabular-nums ${row.serverErrors > 0 ? 'text-danger' : 'text-ink'}`}>{row.total ? `전체 기록 중 ${(row.serverErrors * 100 / row.total).toLocaleString('ko-KR', { maximumFractionDigits: 1 })}%` : '오류 비율 미측정'}</strong></p>
                <p className="m-0 text-ink-muted">절반의 요청 <strong className="block text-lg tabular-nums text-ink">{duration(row.p50UpperMs, row.latencySamples)}</strong></p>
                <p className="m-0 text-ink-muted">대부분의 요청 <strong className="block text-lg tabular-nums text-ink">{duration(row.p95UpperMs, row.latencySamples)}</strong></p>
              </div>
              <p className="mt-2 mb-0 text-xs leading-5 text-ink-muted">시간 기록 {row.latencySamples.toLocaleString('ko-KR')}건 · 50%, 95% 구간 상한 근삿값</p>
              {row.other > 0 && <p className="mt-1 mb-0 text-xs text-ink-muted">그 밖의 응답 {row.other.toLocaleString('ko-KR')}건</p>}
            </div> : row.other > 0 && <p className="mt-2 mb-0 text-xs text-ink-muted">그 밖의 응답 {row.other.toLocaleString('ko-KR')}건</p>}
  </>
}

export function DocumentSuccessMetric({ value }: { value: string }) {
  return <div>
    <dt className="text-xs leading-4"><MonitoringHelp compact label="신청 문서 생성 정상 응답" title={<span className="text-xs text-ink-muted">정상 응답</span>}>
      선택한 UTC 기간에 접수된 저장 작업 중 현재 문서 생성이 완료된 건수입니다. 위의 HTTP 정상 응답과 집계 기준이 다르며 재접수는 한 작업으로 세고 삭제된 작업은 제외합니다.
    </MonitoringHelp></dt>
    <dd className="mt-1 text-sm font-bold tabular-nums">{value}</dd>
  </div>
}

function SummaryMetric({ label, value, note, attention = false, help }: { label: string; value: string; note?: string; attention?: boolean; help?: string }) {
  return <div className="min-w-0"><dt className="flex min-h-11 items-center">{help ? <MonitoringHelp compact label={label} title={<span className="text-xs font-semibold text-ink-muted">{label}</span>}>{help}</MonitoringHelp> : <span className="text-xs font-semibold text-ink-muted">{label}</span>}</dt><dd className={`mt-1 break-words text-2xl font-bold tabular-nums tracking-tight ${attention ? 'text-danger' : 'text-ink'}`}>{value}</dd>{note && <dd className="mt-1 text-xs leading-5 text-ink-muted">{note}</dd>}</div>
}

function Metric({ label, value, attention = false }: { label: string; value: string; attention?: boolean }) {
  return <div><dt className="text-xs text-ink-muted">{label}</dt><dd className={`mt-1 text-sm font-bold tabular-nums ${attention ? 'text-danger' : 'text-ink'}`}>{value}</dd></div>
}

function DailyTable({ data, functionErrors }: { data: Daily; functionErrors?: TraceErrorSummary }) {
  const dates: string[] = []
  for (let day = Date.parse(`${data.from}T00:00:00Z`); day <= Date.parse(`${data.to}T00:00:00Z`); day += 86_400_000) dates.push(new Date(day).toISOString().slice(0, 10))
  const byDay = new Map(data.days.map((day) => [day.date, day.features]))
  const traceDays = functionErrors?.status === 'ready' ? functionErrors.dailyFeatures : null
  const traceByFeatureDay = new Map(traceDays?.map((day) => [`${day.date}:${day.feature}`, day.errors]) ?? [])
  const featureError = (date: string, feature: string, row?: RequestFeature) => {
    const httpErrors = row ? row.clientErrors + row.serverErrors : null
    if (!requestToTrace[feature]) return httpErrors === null ? '미기록' : `${httpErrors.toLocaleString('ko-KR')}건 · 실행 오류 미확인`
    if (functionErrors?.status === 'loading') return '조회 중…'
    if (functionErrors?.status !== 'ready' || traceDays === null) return '조회 불가'
    const trace = traceByFeatureDay.get(`${date}:${feature}`)
    if (trace === undefined) return httpErrors === null ? '미기록' : `${httpErrors.toLocaleString('ko-KR')}건 · 실행 오류 미확인`
    return `${((httpErrors ?? 0) + trace).toLocaleString('ko-KR')}건${row ? '' : ' · 요청 오류 미확인'}`
  }
  const orderedDates = dates.toReversed()
  return <>
    <section className="mt-3 min-w-0" aria-label="날짜별 요청 추세">
      <DailyTrend data={data} showDailyValues={false} serverErrorLabel="서버 오류 (5xx)" functionErrors={functionErrors} incompleteDates={data.days.filter((day) => day.features.some((row) => !requestToTrace[row.feature])).map((day) => day.date)} />
    </section>
    <details className="mt-3">
      <summary className="min-h-10 cursor-pointer content-center text-sm font-semibold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">날짜·기능별 상세 보기</summary>
    <div className="mt-3 overflow-x-auto focus-visible:outline-2 focus-visible:outline-brand-primary" role="region" aria-label="날짜별 요청 표 가로 스크롤" tabIndex={0}><table className="w-full min-w-[760px] text-left text-sm tabular-nums">
    <caption className="sr-only">날짜와 기능별 기록된 요청 및 오류</caption>
    <thead><tr className="border-b border-line text-ink-muted"><th className="p-2">날짜 (UTC)</th><th className="p-2">기능</th><th className="p-2">기록된 요청</th><th className="p-2">정상 응답</th><th className="p-2">접수</th><th className="p-2">요청 오류</th><th className="p-2">서버 오류</th>{functionErrors && <th className="p-2">기능 오류</th>}<th className="p-2">그 밖의 응답</th><th className="p-2">느린 요청 기준</th></tr></thead>
    <tbody>{orderedDates.flatMap((date) => {
      const features = byDay.get(date) ?? []
      const known = new Set(features.map((row) => row.feature))
      const traceOnly = (traceDays ?? []).filter((day) => day.date === date && day.errors > 0 && !known.has(day.feature)).map((day) => day.feature)
      const rows: Array<{ feature: string; row?: RequestFeature }> = [...features.map((row) => ({ feature: row.feature, row })), ...traceOnly.map((feature) => ({ feature }))]
      if (!rows.length) return [<tr key={date} className="border-b border-line"><th scope="row" className="p-2 font-normal">{date}</th><td colSpan={functionErrors ? 9 : 8} className="p-2 text-ink-muted">기록 없음</td></tr>]
      return rows.map(({ feature, row }) => <tr key={`${date}:${feature}`} className="border-b border-line"><th scope="row" className="p-2 font-normal">{date}</th><td className="p-2">{labels[feature] ?? feature}</td><td className="p-2">{row ? `${row.total.toLocaleString('ko-KR')}건` : '미기록'}</td><td className="p-2">{row ? `${row.success.toLocaleString('ko-KR')}건` : '미기록'}</td><td className="p-2">{row ? `${row.accepted.toLocaleString('ko-KR')}건` : '미기록'}</td><td className="p-2">{row ? `${row.clientErrors.toLocaleString('ko-KR')}건` : '미기록'}</td><td className="p-2">{row ? `${row.serverErrors.toLocaleString('ko-KR')}건` : '미기록'}</td>{functionErrors && <td className="p-2">{featureError(date, feature, row)}</td>}<td className="p-2">{row ? `${row.other.toLocaleString('ko-KR')}건` : '미기록'}</td><td className="p-2">{row ? duration(row.p95UpperMs, row.latencySamples) : '미기록'}</td></tr>)
    })}</tbody>
  </table><p className="mt-2 text-xs text-ink-muted">느린 요청 기준은 상위 5%를 제외한 요청이 끝난 시간의 구간 상한입니다. 값은 실제 시간의 근삿값입니다.</p></div>
    </details>
  </>
}
