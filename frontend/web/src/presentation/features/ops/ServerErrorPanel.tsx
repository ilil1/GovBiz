import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router'
import { z } from 'zod'

import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { useMonitoringDemo } from './MonitoringDemoContext'
import { createMonitoringRequest, MonitoringResponseError, monitoringFailureMessage, requireMonitoringResponse } from './monitoringRequest'
import { dailySchema, labels, responseSchema } from './requestMetricSchemas'

type Summary = z.infer<typeof responseSchema>
type Daily = z.infer<typeof dailySchema>
const dayMs = 86_400_000
const utcDate = (time: number) => new Date(time).toISOString().slice(0, 10)
const initialPeriod = () => {
  const today = Date.parse(`${utcDate(Date.now())}T00:00:00Z`)
  return { from: utcDate(today - 13 * dayMs), to: utcDate(today) }
}
const seoulTime = (time: number) => new Intl.DateTimeFormat('ko-KR', {
  timeZone: 'Asia/Seoul', year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
}).format(time)
const responseTypes = [
  ['total', '전체 응답'], ['success', '정상 응답'],
  ['clientErrors', '요청 오류 (4xx)'], ['serverErrors', '서버 오류 (5xx)'],
] as const
type ResponseType = (typeof responseTypes)[number][0]
const responseParts = [
  ['nonError', '오류 외 응답', 'bg-[#298a50]'],
  ['clientErrors', '요청 오류 (4xx)', 'bg-[#c1841d]'],
  ['serverErrors', '서버 오류 (5xx)', 'bg-[#c63743]'],
] as const

export function ServerErrorPanel({ onExpired, days, asOf, revision, headerActions, detailPage = false, showAllResponses = false }: { onExpired: () => void; days: string; asOf: Date; revision: number; headerActions?: ReactNode; detailPage?: boolean; showAllResponses?: boolean }) {
  const { isExample, monitoringFetch } = useMonitoringDemo()
  const [summary, setSummary] = useState<Summary | null>(null)
  const [daily, setDaily] = useState<Daily | null>(null)
  const [summaryError, setSummaryError] = useState('')
  const [dailyError, setDailyError] = useState('')
  const [summaryRetry, setSummaryRetry] = useState(0)
  const [dailyRetry, setDailyRetry] = useState(0)
  const [period, setPeriod] = useState(initialPeriod)
  const [appliedPeriod, setAppliedPeriod] = useState(period)
  const [periodRevision, setPeriodRevision] = useState(0)
  const [periodError, setPeriodError] = useState('')
  const [completedAt, setCompletedAt] = useState<number | null>(null)
  const [responseType, setResponseType] = useState<ResponseType>('total')
  const expiry = useRef(onExpired); expiry.current = onExpired
  const today = Date.UTC(asOf.getUTCFullYear(), asOf.getUTCMonth(), asOf.getUTCDate())
  const from = detailPage ? appliedPeriod.from : utcDate(today - (Number(days) - 1) * dayMs)
  const to = detailPage ? appliedPeriod.to : utcDate(today)

  useEffect(() => {
    if (summary?.from === from && summary.to === to && daily?.from === from && daily.to === to) setCompletedAt(Date.now())
  }, [summary, daily, from, to])

  const applyPeriod = () => {
    const start = Date.parse(`${period.from}T00:00:00Z`)
    const end = Date.parse(`${period.to}T00:00:00Z`)
    if (!z.iso.date().safeParse(period.from).success || !z.iso.date().safeParse(period.to).success || end < start || end - start >= 31 * dayMs) {
      setPeriodError('시작일과 종료일을 확인해 주세요. 최대 31일을 조회할 수 있습니다.')
      return
    }
    setPeriodError(''); setCompletedAt(null); setSummary(null); setDaily(null); setAppliedPeriod(period); setPeriodRevision((value) => value + 1)
  }

  useEffect(() => {
    const request = createMonitoringRequest()
    setCompletedAt(null); setSummary(null); setSummaryError('')
    request.signal.addEventListener('abort', () => { if (request.isActive()) setSummaryError(`${showAllResponses ? '응답 현황' : '서버 오류 현황'}을 불러오지 못했습니다. 연결 상태를 확인한 뒤 다시 조회해 주세요.`) }, { once: true })
    monitoringFetch(`/api/v1/admin/ai-request-metrics?${new URLSearchParams({ from, to })}`, { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
      .then(async (response) => {
        if (request.signal.aborted) return
        if (response.status === 401 || response.status === 403) { if (request.isActive()) expiry.current(); return }
        requireMonitoringResponse(response)
        const parsed = responseSchema.safeParse(await response.json().catch(() => { throw new MonitoringResponseError('invalid') }))
        if (!parsed.success || parsed.data.from !== from || parsed.data.to !== to) throw new MonitoringResponseError('invalid')
        if (request.isActive() && !request.signal.aborted) setSummary(parsed.data)
      }).catch((error: unknown) => { if (request.isActive()) setSummaryError(monitoringFailureMessage(error, showAllResponses ? '응답 현황을' : '서버 오류 현황을')) }).finally(request.finish)
    return request.cancel
  }, [from, to, revision, periodRevision, summaryRetry, monitoringFetch, showAllResponses])

  useEffect(() => {
    const request = createMonitoringRequest()
    setCompletedAt(null); setDaily(null); setDailyError('')
    request.signal.addEventListener('abort', () => { if (request.isActive()) setDailyError(`날짜별 ${showAllResponses ? '응답' : '서버 오류'}를 불러오지 못했습니다. 연결 상태를 확인한 뒤 다시 조회해 주세요.`) }, { once: true })
    monitoringFetch(`/api/v1/admin/ai-request-metrics/daily?${new URLSearchParams({ from, to })}`, { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
      .then(async (response) => {
        if (request.signal.aborted) return
        if (response.status === 401 || response.status === 403) { if (request.isActive()) expiry.current(); return }
        requireMonitoringResponse(response)
        const parsed = dailySchema.safeParse(await response.json().catch(() => { throw new MonitoringResponseError('invalid') }))
        if (!parsed.success || parsed.data.from !== from || parsed.data.to !== to) throw new MonitoringResponseError('invalid')
        if (request.isActive() && !request.signal.aborted) setDaily(parsed.data)
      }).catch((error: unknown) => { if (request.isActive()) setDailyError(monitoringFailureMessage(error, showAllResponses ? '날짜별 응답을' : '날짜별 서버 오류를')) }).finally(request.finish)
    return request.cancel
  }, [from, to, revision, periodRevision, dailyRetry, monitoringFetch, showAllResponses])

  const total = summary?.features.reduce((sum, row) => sum + row.total, 0) ?? 0
  const errors = summary?.features.reduce((sum, row) => sum + row.serverErrors, 0) ?? 0
  const errorRows = summary?.features.filter((row) => row.serverErrors > 0) ?? []
  const dates: string[] = []
  for (let day = Date.parse(`${from}T00:00:00Z`); day <= Date.parse(`${to}T00:00:00Z`); day += 86_400_000) dates.push(new Date(day).toISOString().slice(0, 10))
  const byDay = new Map(daily?.days.map((day) => [day.date, day.features.reduce((sum, row) => ({
    requests: sum.requests + row.total,
    errors: sum.errors + (showAllResponses ? row[responseType] : row.serverErrors),
    nonError: sum.nonError + row.success + row.accepted + row.other,
    clientErrors: sum.clientErrors + row.clientErrors,
    serverErrors: sum.serverErrors + row.serverErrors,
  }), { requests: 0, errors: 0, nonError: 0, clientErrors: 0, serverErrors: 0 })]) ?? [])
  const showBreakdown = showAllResponses && responseType === 'total'
  const trendLabel = showAllResponses ? responseTypes.find(([key]) => key === responseType)![1] : '서버 오류'
  const trendColor = showAllResponses && ['total', 'success'].includes(responseType) ? 'bg-[#9ac7a7]' : 'bg-danger'
  const maximum = Math.max(0, ...Array.from(byDay.values(), (row) => row.errors))
  const largest = Math.max(1, maximum)
  const showTick = (index: number, limit: number) => dates.length <= limit || Array.from(
    { length: limit }, (_, tick) => Math.round(tick * (dates.length - 1) / (limit - 1)),
  ).includes(index)

  return <section className={`${styles.card} min-w-0`} aria-label={showAllResponses ? '요청 응답 현황' : '서버 오류 응답'}>
    <div className="flex flex-wrap items-start justify-between gap-3"><div><h2 className="m-0 text-lg font-bold text-ink">{showAllResponses ? '요청 응답 현황' : '서버 오류 응답'}</h2>{isExample && !showAllResponses && <p className="mt-2 text-xs font-bold text-warning">예시 데이터 · 실제 기록 아님</p>}</div><Link className={styles.secondaryButton} to={`/ops/usage/requests${isExample ? '?example=1' : ''}`}>전체 요청 통계 보기</Link></div>
    {detailPage ? <>
      <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => { event.preventDefault(); applyPeriod() }}>
        <label className="grid gap-1 text-xs font-semibold text-ink-muted">시작일 (UTC)<input type="date" value={period.from} onChange={(event) => setPeriod((value) => ({ ...value, from: event.target.value }))} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink" /></label>
        <label className="grid gap-1 text-xs font-semibold text-ink-muted">종료일 (UTC)<input type="date" value={period.to} onChange={(event) => setPeriod((value) => ({ ...value, to: event.target.value }))} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink" /></label>
        <button type="submit" className={styles.secondaryButton}>기간 적용</button>
        {!showAllResponses && completedAt !== null && <span className="text-xs text-ink-muted">조회 완료 {seoulTime(completedAt)} (한국 시간)</span>}
      </form>
      {periodError && <p role="alert" className="m-0 text-sm text-danger">{periodError}</p>}
    </> : headerActions}
    <p className="m-0 text-xs leading-5 text-ink-muted">{from} ~ {to} UTC · {showAllResponses ? 'Core에 기록된 HTTP 응답 기준입니다.' : 'Core에 기록된 HTTP 5xx 응답 기준입니다.'} 기록되지 않은 요청이 있을 수 있습니다.</p>
    {summaryError ? <p role="alert" className="text-sm text-danger">{summaryError} <button type="button" className="min-h-10 font-bold underline" onClick={() => { setCompletedAt(null); setSummary(null); setSummaryRetry((value) => value + 1) }}>{showAllResponses ? '응답 현황 다시 조회' : '서버 오류 다시 조회'}</button></p>
      : !summary ? <p role="status" className="text-sm text-ink-muted">{showAllResponses ? '응답 현황' : '서버 오류'}를 불러오고 있습니다.</p>
        : !summary.features.length ? <p className="text-sm text-ink-muted">이 기간에 기록된 요청이 없습니다. 요청이 없었거나 기록되지 않았을 수 있습니다.</p>
          : showAllResponses ? <ResponseSummary features={summary.features} />
          : !total ? <p className="text-sm text-ink-muted">기록된 요청 0건 · 서버 오류 0건</p>
          : <><p className="text-sm text-ink-muted">서버 오류 <strong className={errors ? 'text-danger' : 'text-ink'}>{errors.toLocaleString('ko-KR')}건</strong> · 기록된 요청 {total.toLocaleString('ko-KR')}건 중 {(errors * 100 / total).toLocaleString('ko-KR', { maximumFractionDigits: 1 })}%</p>
            {!errors ? <p className="text-sm text-ink-muted">이 기간에 기록된 서버 오류가 없습니다.</p> : <div className="grid gap-3" aria-label="기능별 서버 오류">{errorRows.map((row) => <article key={row.feature} className="rounded-xl border border-line p-4"><h3 className="font-semibold text-ink">{labels[row.feature] ?? row.feature}</h3><p className="mt-1 text-sm text-ink-muted">서버 오류 <strong className="text-danger">{row.serverErrors.toLocaleString('ko-KR')}건</strong> · 기록된 요청 {row.total.toLocaleString('ko-KR')}건 중 {(row.serverErrors * 100 / row.total).toLocaleString('ko-KR', { maximumFractionDigits: 1 })}%</p></article>)}</div>}
          </>}
    <section aria-label={showAllResponses ? '날짜별 응답' : '날짜별 서버 오류'} className="border-t border-line pt-4"><div className="flex flex-wrap items-end justify-between gap-3"><h3 className="font-semibold text-ink">{showAllResponses ? '날짜별 응답' : '날짜별 서버 오류'}</h3>{showAllResponses && <label className="grid gap-1 text-xs font-semibold text-ink-muted">응답 상태<select value={responseType} onChange={(event) => setResponseType(event.target.value as ResponseType)} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink focus-visible:outline-2 focus-visible:outline-brand-primary">{responseTypes.map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>}</div>
      {dailyError ? <p role="alert" className="text-sm text-danger">{dailyError} <button type="button" className="min-h-10 font-bold underline" onClick={() => { setCompletedAt(null); setDaily(null); setDailyRetry((value) => value + 1) }}>{showAllResponses ? '날짜별 응답 다시 조회' : '날짜별 오류 다시 조회'}</button></p>
        : !daily ? <p role="status" className="text-sm text-ink-muted">날짜별 {showAllResponses ? '응답' : '서버 오류'}를 불러오고 있습니다.</p>
          : <div className="mt-5">
            <div className="flex flex-wrap gap-4 text-xs text-ink-muted" aria-label="차트 범례">{showBreakdown ? responseParts.map(([key, label, color]) => <span key={key}><span aria-hidden="true" className={`mr-1 inline-block h-2 w-2 rounded-full ${color}`} />{label}</span>) : <span><span aria-hidden="true" className={`mr-1 inline-block h-2 w-2 rounded-full ${trendColor}`} />{trendLabel}</span>}<span><span aria-hidden="true" className="mr-1 inline-block h-1 w-3 rounded-full bg-[#a0aba4] align-middle" />요청 기록 없음</span></div>
            <div role="img" aria-label={`날짜별 ${trendLabel} 막대 그래프. 각 날짜의 수치는 아래 날짜별 수치 보기에서 확인하세요.`} className="relative mt-5 min-w-0">
              {byDay.size > 0 && <>{maximum > 0 && <span aria-hidden="true" className="absolute left-0 top-0 text-xs tabular-nums text-ink-muted">{maximum.toLocaleString('ko-KR')}</span>}<span aria-hidden="true" className="absolute bottom-20 left-0 text-xs text-ink-muted">0</span></>}
              <div className="ml-9 mr-12" aria-hidden="true">
                <ol className="m-0 flex h-36 list-none items-end gap-px border-b border-line p-0">{dates.map((date) => {
                  const row = byDay.get(date)
                  const breakdown = row && showBreakdown ? responseParts.map(([key, label]) => `${label} ${row[key].toLocaleString('ko-KR')}건`).join(' · ') : ''
                  return <li key={date} data-state={row ? 'recorded' : 'missing'} className="flex h-full min-w-0 flex-1 items-end justify-center" title={row ? `${date} · ${trendLabel} ${row.errors.toLocaleString('ko-KR')}건${breakdown ? ` · ${breakdown}` : ''}` : `${date} · 요청 기록 없음`}>{row ? showBreakdown
                    ? <div className="flex w-full max-w-8 flex-col-reverse overflow-hidden rounded-t" style={{ height: `${row.errors / largest * 100}%` }}>{responseParts.map(([key, , color]) => <div key={key} data-response-type={key} className={`w-full ${color}`} style={{ height: `${row.requests ? row[key] / row.requests * 100 : 0}%` }} />)}</div>
                    : <div className={`w-full max-w-8 rounded-t ${trendColor}`} style={{ height: `${row.errors / largest * 100}%` }} /> : <span className="h-1 w-full max-w-3 rounded-full bg-[#a0aba4]" />}</li>
                })}</ol>
                <div className="flex h-20">{dates.map((date, index) => <div key={date} className="relative min-w-0 flex-1"><time dateTime={date} className={`absolute left-1/2 top-2 origin-top-left rotate-45 whitespace-nowrap text-[11px] font-semibold tabular-nums text-ink-muted ${showTick(index, 4) ? 'block' : 'hidden'} ${showTick(index, 8) ? 'sm:block' : 'sm:hidden'} ${showTick(index, 10) ? 'lg:block' : 'lg:hidden'} ${showTick(index, 14) ? 'xl:block' : 'xl:hidden'}`}>{date.slice(2).replaceAll('-', '.')}</time></div>)}</div>
              </div>
            </div>
            {showAllResponses ? <details className="mt-3">
              <summary className="min-h-10 cursor-pointer content-center text-sm font-semibold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">날짜별 수치 보기</summary>
              <div className="mt-3 overflow-x-auto focus-visible:outline-2 focus-visible:outline-brand-primary" role="region" aria-label="날짜별 응답 표 가로 스크롤" tabIndex={0}>
                <table className={`w-full ${showBreakdown ? 'min-w-[600px]' : 'min-w-[320px]'} text-left text-sm tabular-nums`}>
                  <caption className="sr-only">날짜별 {trendLabel} 수치</caption>
                  <thead><tr className="border-b border-line text-ink-muted"><th className="p-2" scope="col">날짜 (UTC)</th><th className="p-2" scope="col">{trendLabel}</th>{showBreakdown && responseParts.map(([key, label]) => <th className="p-2" scope="col" key={key}>{label}</th>)}</tr></thead>
                  <tbody>{dates.slice().reverse().map((date) => {
                    const row = byDay.get(date)
                    return <tr key={date} className="border-b border-line"><th scope="row" className="p-2 font-normal"><time dateTime={date}>{date}</time></th>{row ? <><td className="p-2">{row.errors.toLocaleString('ko-KR')}건</td>{showBreakdown && responseParts.map(([key]) => <td className="p-2" key={key}>{row[key].toLocaleString('ko-KR')}건</td>)}</> : <td colSpan={showBreakdown ? responseParts.length + 1 : 1} className="p-2 text-ink-muted">요청 기록 없음</td>}</tr>
                  })}</tbody>
                </table>
              </div>
            </details> : <details className="text-sm"><summary className="min-h-10 cursor-pointer content-center font-semibold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">날짜별 수치 보기</summary><ol className="m-0 grid list-none gap-2 p-0 sm:grid-cols-2 lg:grid-cols-3">{dates.map((date) => { const row = byDay.get(date); return <li key={date} className="flex flex-wrap items-baseline justify-between gap-x-3 rounded-lg bg-surface-muted px-3 py-2 text-xs text-ink-muted"><time dateTime={date} className="font-semibold tabular-nums text-ink">{date}</time><span>{!row ? '요청 기록 없음' : <>{trendLabel} <strong className={row.errors && trendColor === 'bg-danger' ? 'text-danger' : 'text-ink'}>{row.errors.toLocaleString('ko-KR')}건</strong>{row.requests === 0 && ' · 기록된 요청 0건'}</>}</span></li> })}</ol></details>}
          </div>}
    </section>
  </section>
}

function ResponseSummary({ features }: { features: Summary['features'] }) {
  return <>
    <dl className="grid grid-cols-2 gap-4 border-y border-line py-4 sm:grid-cols-4" aria-label="응답 상태 요약">
      {responseTypes.map(([key, label]) => {
        const value = features.reduce((sum, row) => sum + row[key], 0)
        return <div key={key} className="min-w-0"><dt className="text-xs font-semibold text-ink-muted">{label}</dt><dd className={`mt-1 text-xl font-bold tabular-nums ${key === 'serverErrors' && value > 0 ? 'text-danger' : 'text-ink'}`}>{value.toLocaleString('ko-KR')}건</dd></div>
      })}
    </dl>
    <details open className="pt-1">
      <summary className="min-h-10 cursor-pointer content-center text-sm font-bold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">기능별 응답 보기</summary>
      <div className="divide-y divide-line border-t border-line" aria-label="기능별 응답">{features.map((row) => <article key={row.feature} className="min-w-0 py-4">
        <h3 className="m-0 text-sm font-bold text-ink">{labels[row.feature] ?? row.feature}</h3>
        <dl className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">{responseTypes.map(([key, label]) => <div key={key} className="min-w-0"><dt className="text-xs text-ink-muted">{label}</dt><dd className={`mt-1 text-sm font-bold tabular-nums ${key === 'serverErrors' && row[key] > 0 ? 'text-danger' : 'text-ink'}`}>{row[key].toLocaleString('ko-KR')}건</dd></div>)}</dl>
      </article>)}</div>
    </details>
  </>
}
