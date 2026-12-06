import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'
import { z } from 'zod'

import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { useMonitoringDemo } from './MonitoringDemoContext'
import { createMonitoringRequest, MonitoringResponseError, monitoringFailureMessage, requireMonitoringResponse } from './monitoringRequest'
import { dailySchema, labels, responseSchema } from './requestMetricSchemas'

type Summary = z.infer<typeof responseSchema>
type Daily = z.infer<typeof dailySchema>

export function ServerErrorPanel({ onExpired, days, asOf, revision }: { onExpired: () => void; days: string; asOf: Date; revision: number }) {
  const { isExample, monitoringFetch } = useMonitoringDemo()
  const [summary, setSummary] = useState<Summary | null>(null)
  const [daily, setDaily] = useState<Daily | null>(null)
  const [summaryError, setSummaryError] = useState('')
  const [dailyError, setDailyError] = useState('')
  const [summaryRetry, setSummaryRetry] = useState(0)
  const [dailyRetry, setDailyRetry] = useState(0)
  const expiry = useRef(onExpired); expiry.current = onExpired
  const today = Date.UTC(asOf.getUTCFullYear(), asOf.getUTCMonth(), asOf.getUTCDate())
  const from = new Date(today - (Number(days) - 1) * 86_400_000).toISOString().slice(0, 10)
  const to = new Date(today).toISOString().slice(0, 10)

  useEffect(() => {
    const request = createMonitoringRequest()
    setSummary(null); setSummaryError('')
    request.signal.addEventListener('abort', () => { if (request.isActive()) setSummaryError('서버 오류 현황을 불러오지 못했습니다. 연결 상태를 확인한 뒤 다시 조회해 주세요.') }, { once: true })
    monitoringFetch(`/api/v1/admin/ai-request-metrics?${new URLSearchParams({ from, to })}`, { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
      .then(async (response) => {
        if (request.signal.aborted) return
        if (response.status === 401 || response.status === 403) { if (request.isActive()) expiry.current(); return }
        requireMonitoringResponse(response)
        const parsed = responseSchema.safeParse(await response.json().catch(() => { throw new MonitoringResponseError('invalid') }))
        if (!parsed.success || parsed.data.from !== from || parsed.data.to !== to) throw new MonitoringResponseError('invalid')
        if (request.isActive() && !request.signal.aborted) setSummary(parsed.data)
      }).catch((error: unknown) => { if (request.isActive()) setSummaryError(monitoringFailureMessage(error, '서버 오류 현황을')) }).finally(request.finish)
    return request.cancel
  }, [from, to, revision, summaryRetry, monitoringFetch])

  useEffect(() => {
    const request = createMonitoringRequest()
    setDaily(null); setDailyError('')
    request.signal.addEventListener('abort', () => { if (request.isActive()) setDailyError('날짜별 서버 오류를 불러오지 못했습니다. 연결 상태를 확인한 뒤 다시 조회해 주세요.') }, { once: true })
    monitoringFetch(`/api/v1/admin/ai-request-metrics/daily?${new URLSearchParams({ from, to })}`, { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
      .then(async (response) => {
        if (request.signal.aborted) return
        if (response.status === 401 || response.status === 403) { if (request.isActive()) expiry.current(); return }
        requireMonitoringResponse(response)
        const parsed = dailySchema.safeParse(await response.json().catch(() => { throw new MonitoringResponseError('invalid') }))
        if (!parsed.success || parsed.data.from !== from || parsed.data.to !== to) throw new MonitoringResponseError('invalid')
        if (request.isActive() && !request.signal.aborted) setDaily(parsed.data)
      }).catch((error: unknown) => { if (request.isActive()) setDailyError(monitoringFailureMessage(error, '날짜별 서버 오류를')) }).finally(request.finish)
    return request.cancel
  }, [from, to, revision, dailyRetry, monitoringFetch])

  const total = summary?.features.reduce((sum, row) => sum + row.total, 0) ?? 0
  const errors = summary?.features.reduce((sum, row) => sum + row.serverErrors, 0) ?? 0
  const errorRows = summary?.features.filter((row) => row.serverErrors > 0) ?? []
  const dates: string[] = []
  for (let day = Date.parse(`${from}T00:00:00Z`); day <= Date.parse(`${to}T00:00:00Z`); day += 86_400_000) dates.push(new Date(day).toISOString().slice(0, 10))
  const byDay = new Map(daily?.days.map((day) => [day.date, day.features.reduce((sum, row) => ({ requests: sum.requests + row.total, errors: sum.errors + row.serverErrors }), { requests: 0, errors: 0 })]) ?? [])

  return <section className={`${styles.card} min-w-0`} aria-label="서버 오류 응답">
    <div className="flex flex-wrap items-start justify-between gap-3"><div><h2 className="m-0 text-lg font-bold text-ink">서버 오류 응답</h2>{isExample && <p className="mt-2 text-xs font-bold text-warning">예시 데이터 · 실제 기록 아님</p>}</div><Link className={styles.secondaryButton} to={`/ops/usage/requests${isExample ? '?example=1' : ''}`}>전체 요청 통계 보기</Link></div>
    <p className="m-0 text-xs leading-5 text-ink-muted">{from} ~ {to} UTC · Core에 기록된 HTTP 5xx 응답 기준입니다. 기록되지 않은 요청이 있을 수 있습니다.</p>
    {summaryError ? <p role="alert" className="text-sm text-danger">{summaryError} <button type="button" className="min-h-10 font-bold underline" onClick={() => setSummaryRetry((value) => value + 1)}>서버 오류 다시 조회</button></p>
      : !summary ? <p role="status" className="text-sm text-ink-muted">서버 오류를 불러오고 있습니다.</p>
        : !summary.features.length ? <p className="text-sm text-ink-muted">이 기간에 기록된 요청이 없습니다. 요청이 없었거나 기록되지 않았을 수 있습니다.</p>
          : !total ? <p className="text-sm text-ink-muted">기록된 요청 0건 · 서버 오류 0건</p>
          : <><p className="text-sm text-ink-muted">서버 오류 <strong className={errors ? 'text-danger' : 'text-ink'}>{errors.toLocaleString('ko-KR')}건</strong> · 기록된 요청 {total.toLocaleString('ko-KR')}건 중 {(errors * 100 / total).toLocaleString('ko-KR', { maximumFractionDigits: 1 })}%</p>
            {!errors ? <p className="text-sm text-ink-muted">이 기간에 기록된 서버 오류가 없습니다.</p> : <div className="grid gap-3" aria-label="기능별 서버 오류">{errorRows.map((row) => <article key={row.feature} className="rounded-xl border border-line p-4"><h3 className="font-semibold text-ink">{labels[row.feature] ?? row.feature}</h3><p className="mt-1 text-sm text-ink-muted">서버 오류 <strong className="text-danger">{row.serverErrors.toLocaleString('ko-KR')}건</strong> · 기록된 요청 {row.total.toLocaleString('ko-KR')}건 중 {(row.serverErrors * 100 / row.total).toLocaleString('ko-KR', { maximumFractionDigits: 1 })}%</p></article>)}</div>}
          </>}
    <section aria-label="날짜별 서버 오류" className="border-t border-line pt-4"><h3 className="font-semibold text-ink">날짜별 서버 오류</h3>
      {dailyError ? <p role="alert" className="text-sm text-danger">{dailyError} <button type="button" className="min-h-10 font-bold underline" onClick={() => setDailyRetry((value) => value + 1)}>날짜별 오류 다시 조회</button></p>
        : !daily ? <p role="status" className="text-sm text-ink-muted">날짜별 서버 오류를 불러오고 있습니다.</p>
          : <ul className="mt-3 grid gap-2 text-sm">{dates.toReversed().map((date) => { const row = byDay.get(date); return <li key={date} className="flex flex-wrap items-baseline justify-between gap-2 rounded-lg bg-surface-muted p-3"><time dateTime={date} className="tabular-nums">{date}</time><span>{!row ? '요청 기록 없음' : <>서버 오류 <strong className={row.errors ? 'text-danger' : 'text-ink'}>{row.errors.toLocaleString('ko-KR')}건</strong>{row.requests === 0 && ' · 기록된 요청 0건'}</>}</span></li> })}</ul>}
    </section>
  </section>
}
