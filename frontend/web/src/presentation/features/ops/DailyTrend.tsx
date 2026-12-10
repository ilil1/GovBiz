type DailyTrendData = {
  from: string
  to: string
  days: Array<{ date: string; features: Array<{ total: number; serverErrors: number; clientErrors?: number }> }>
}
export type FunctionErrors = { status: 'loading' } | { status: 'error' } | { status: 'ready'; complete: boolean; dailyErrors: Array<{ date: string; errors: number }> | null }

const dayMs = 86_400_000
const utcDate = (ms: number) => new Date(ms).toISOString().slice(0, 10)

export function DailyTrend({ data, showDailyValues = true, serverErrorLabel = '서버 오류', functionErrors, incompleteDates = [] }: { data: DailyTrendData; showDailyValues?: boolean; serverErrorLabel?: string; functionErrors?: FunctionErrors; incompleteDates?: string[] }) {
  if (functionErrors) return <FunctionErrorTrend data={data} functionErrors={functionErrors} incompleteDates={incompleteDates} showDailyValues={showDailyValues} />
  const byDay = new Map(data.days.map((day) => [day.date, day.features.reduce((sum, row) => ({ requests: sum.requests + row.total, errors: sum.errors + row.serverErrors }), { requests: 0, errors: 0 })]))
  const dates: string[] = []
  for (let day = Date.parse(`${data.from}T00:00:00Z`); day <= Date.parse(`${data.to}T00:00:00Z`); day += dayMs) dates.push(utcDate(day))
  const largest = Math.max(1, ...Array.from(byDay.values(), (row) => row.requests))
  const showTick = (index: number, limit: number) => dates.length <= limit || Array.from(
    { length: limit }, (_, tick) => Math.round(tick * (dates.length - 1) / (limit - 1)),
  ).includes(index)
  return <div className="mt-5">
    <div className="flex flex-wrap gap-4 text-xs text-ink-muted" aria-label="차트 범례"><span><span aria-hidden="true" className="mr-1 inline-block h-2 w-2 rounded-full bg-[#9ac7a7]" />요청</span><span><span aria-hidden="true" className="mr-1 inline-block h-2 w-2 rounded-full bg-danger" />{serverErrorLabel}</span><span><span aria-hidden="true" className="mr-1 inline-block h-1 w-3 rounded-full bg-[#a0aba4] align-middle" />기록 없음</span></div>
    <div role="img" aria-label={showDailyValues ? `날짜별 요청과 ${serverErrorLabel} 막대 그래프. 각 날짜의 수치는 아래 날짜별 수치 보기에서 확인하세요.` : `날짜별 요청과 ${serverErrorLabel} 막대 그래프. 날짜별 수치는 아래 날짜·기능별 상세 보기에서 확인하세요.`} className="relative mt-5 min-w-0">
      {byDay.size > 0 && <><span aria-hidden="true" className="absolute left-0 top-0 text-xs tabular-nums text-ink-muted">{Math.max(...Array.from(byDay.values(), (row) => row.requests)).toLocaleString('ko-KR')}</span><span aria-hidden="true" className="absolute bottom-20 left-0 text-xs text-ink-muted">0</span></>}
      <div className="ml-9 mr-12" aria-hidden="true">
        <ol className="m-0 flex h-36 list-none items-end gap-px border-b border-line p-0">{dates.map((date) => {
          const total = byDay.get(date)
          return <li key={date} data-state={total ? 'recorded' : 'missing'} title={total ? `${date} · 요청 ${total.requests.toLocaleString('ko-KR')}건 · ${serverErrorLabel} ${total.errors.toLocaleString('ko-KR')}건` : `${date} · 기록 없음`} className="flex h-full min-w-0 flex-1 items-end justify-center">{total ? <div className="flex w-full max-w-8 flex-col justify-end overflow-hidden rounded-t bg-[#9ac7a7]" style={{ height: `${total.requests / largest * 100}%` }}>{total.requests > 0 && <span className="w-full bg-danger" style={{ height: `${total.errors / total.requests * 100}%` }} />}</div> : <span className="h-1 w-full max-w-3 rounded-full bg-[#a0aba4]" />}</li>
        })}</ol>
        <div className="flex h-20">{dates.map((date, index) => <div key={date} className="relative min-w-0 flex-1"><time dateTime={date} className={`absolute left-1/2 top-2 origin-top-left rotate-45 whitespace-nowrap text-[11px] font-semibold tabular-nums text-ink-muted ${showTick(index, 4) ? 'block' : 'hidden'} ${showTick(index, 8) ? 'sm:block' : 'sm:hidden'} ${showTick(index, 10) ? 'lg:block' : 'lg:hidden'} ${showTick(index, 14) ? 'xl:block' : 'xl:hidden'}`}>{date.slice(2).replaceAll('-', '.')}</time></div>)}</div>
      </div>
    </div>
    {showDailyValues && <details className="mt-3">
      <summary className="min-h-10 cursor-pointer content-center text-sm font-semibold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">날짜별 수치 보기</summary>
      <div className="mt-3 overflow-x-auto focus-visible:outline-2 focus-visible:outline-brand-primary" role="region" aria-label="날짜별 요청 표 가로 스크롤" tabIndex={0}>
        <table className="w-full min-w-[320px] text-left text-sm tabular-nums">
          <caption className="sr-only">날짜별 요청과 {serverErrorLabel} 수치</caption>
          <thead><tr className="border-b border-line text-ink-muted"><th className="p-2" scope="col">날짜 (UTC)</th><th className="p-2" scope="col">요청</th><th className="p-2" scope="col">{serverErrorLabel}</th></tr></thead>
          <tbody>{dates.slice().reverse().map((date) => {
            const total = byDay.get(date)
            return <tr key={date} className="border-b border-line"><th scope="row" className="p-2 font-normal"><time dateTime={date}>{date}</time></th>{total ? <><td className="p-2">{total.requests.toLocaleString('ko-KR')}건</td><td className={`p-2 ${total.errors ? 'text-danger' : ''}`}>{total.errors.toLocaleString('ko-KR')}건</td></> : <td colSpan={2} className="p-2 text-ink-muted">기록 없음</td>}</tr>
          })}</tbody>
        </table>
      </div>
    </details>}
  </div>
}

function FunctionErrorTrend({ data, functionErrors, incompleteDates, showDailyValues }: { data: DailyTrendData; functionErrors: FunctionErrors; incompleteDates: string[]; showDailyValues: boolean }) {
  const requestsByDay = new Map(data.days.map((day) => [day.date, day.features.reduce((sum, row) => ({ requests: sum.requests + row.total, errors: sum.errors + (row.clientErrors ?? 0) + row.serverErrors }), { requests: 0, errors: 0 })]))
  const traceByDay = functionErrors.status === 'ready' && functionErrors.dailyErrors !== null ? new Map(functionErrors.dailyErrors.map((day) => [day.date, day.errors])) : null
  const dates: string[] = []
  for (let day = Date.parse(`${data.from}T00:00:00Z`); day <= Date.parse(`${data.to}T00:00:00Z`); day += dayMs) dates.push(utcDate(day))
  const values = dates.map((date) => {
    const requests = requestsByDay.get(date)
    const trace = traceByDay?.get(date)
    return { date, requests: requests?.requests, responseErrors: requests?.errors, executionErrors: trace, partial: incompleteDates.includes(date) || functionErrors.status !== 'ready' || !functionErrors.complete }
  })
  const largest = Math.max(1, ...values.flatMap((value) => [value.requests ?? 0, value.responseErrors ?? 0, value.executionErrors ?? 0]))
  const showTick = (index: number, limit: number) => dates.length <= limit || Array.from({ length: limit }, (_, tick) => Math.round(tick * (dates.length - 1) / (limit - 1))).includes(index)
  const missingExecution = functionErrors.status === 'loading' ? '조회 중' : functionErrors.status === 'error' || functionErrors.dailyErrors === null ? '조회 불가' : '미기록'
  const text = (value: typeof values[number]) => `${value.date} · 요청 ${value.requests === undefined ? '미기록' : `${value.requests.toLocaleString('ko-KR')}건`} · 오류 응답 ${value.responseErrors === undefined ? '미기록' : `${value.responseErrors.toLocaleString('ko-KR')}건`} · 실행 오류 ${value.executionErrors === undefined ? missingExecution : `${value.executionErrors.toLocaleString('ko-KR')}건${value.partial && !showDailyValues ? ' · 일부 실행 기록 미확인' : ''}`}`
  return <div className="mt-5">
    <div className="flex flex-wrap gap-4 text-xs text-ink-muted" aria-label="차트 범례"><span><span aria-hidden="true" className="mr-1 inline-block h-2 w-2 rounded-full bg-[#9ac7a7]" />요청</span><span><span aria-hidden="true" className="mr-1 inline-block h-2 w-2 rounded-full bg-[#c1841d]" />오류 응답</span><span><span aria-hidden="true" className="mr-1 inline-block h-2 w-2 rounded-full bg-danger" />실행 오류</span><span><span aria-hidden="true" className="mr-1 inline-block h-1 w-3 rounded-full bg-[#a0aba4] align-middle" />기록 없음</span></div>
    {functionErrors.status === 'loading' ? <p role="status" className="mt-3 text-sm text-ink-muted">실행 오류를 불러오고 있습니다.</p> : functionErrors.status === 'error' ? <p role="alert" className="mt-3 text-sm text-danger">실행 오류를 조회하지 못했습니다.</p> : functionErrors.dailyErrors === null && <p role="alert" className="mt-3 text-sm text-danger">일별 실행 오류 기록을 확인할 수 없습니다.</p>}
    {functionErrors.status === 'ready' && functionErrors.dailyErrors !== null && values.some((value) => value.partial) && <p className="mt-3 text-xs text-ink-muted">일부 실행 기록이 없어 확인된 실행 오류만 표시됩니다.</p>}
    <div role="img" aria-label="날짜별 요청과 오류 응답 및 실행 오류 막대 그래프" className="relative mt-5 min-w-0">
      {values.some((value) => value.requests !== undefined || value.executionErrors !== undefined) && <><span aria-hidden="true" className="absolute left-0 top-0 text-xs tabular-nums text-ink-muted">{Math.max(...values.flatMap((value) => [value.requests ?? 0, value.responseErrors ?? 0, value.executionErrors ?? 0])).toLocaleString('ko-KR')}</span><span aria-hidden="true" className="absolute bottom-20 left-0 text-xs text-ink-muted">0</span></>}
      <div className="ml-9 mr-12" aria-hidden="true">
        <ol className="m-0 flex h-36 list-none items-end gap-px border-b border-line p-0">{values.map((value) => <li key={value.date} data-date={value.date} title={text(value)} className="flex h-full min-w-0 flex-1 items-end justify-center gap-px">
          {value.requests === undefined ? <span data-metric="requests" data-state="missing" className="h-1 w-1/3 max-w-3 rounded-full bg-[#a0aba4]" /> : <div data-metric="requests" data-state="recorded" data-value={value.requests} className="w-1/3 max-w-4 rounded-t bg-[#9ac7a7]" style={{ height: `${value.requests / largest * 100}%` }} />}
          {value.responseErrors === undefined ? <span data-metric="response-errors" data-state="missing" className="h-1 w-1/3 max-w-3 rounded-full bg-[#a0aba4]" /> : <div data-metric="response-errors" data-state="recorded" data-value={value.responseErrors} className="w-1/3 max-w-4 rounded-t bg-[#c1841d]" style={{ height: `${value.responseErrors / largest * 100}%` }} />}
          {value.executionErrors === undefined ? <span data-metric="execution-errors" data-state="missing" className="h-1 w-1/3 max-w-3 rounded-full bg-[#a0aba4]" /> : <div data-metric="execution-errors" data-state="recorded" data-value={value.executionErrors} data-completeness={value.partial ? 'partial' : 'complete'} className="w-1/3 max-w-4 rounded-t bg-danger" style={{ height: `${value.executionErrors / largest * 100}%` }} />}
        </li>)}</ol>
        <div className="flex h-20">{dates.map((date, index) => <div key={date} className="relative min-w-0 flex-1"><time dateTime={date} className={`absolute left-1/2 top-2 origin-top-left rotate-45 whitespace-nowrap text-[11px] font-semibold tabular-nums text-ink-muted ${showTick(index, 4) ? 'block' : 'hidden'} ${showTick(index, 8) ? 'sm:block' : 'sm:hidden'} ${showTick(index, 10) ? 'lg:block' : 'lg:hidden'} ${showTick(index, 14) ? 'xl:block' : 'xl:hidden'}`}>{date.slice(2).replaceAll('-', '.')}</time></div>)}</div>
      </div>
    </div>
    <ol className="sr-only" aria-label="날짜별 요청과 오류 수치">{values.map((value) => <li key={value.date}>{text(value)}</li>)}</ol>
    {showDailyValues && <details className="mt-3">
      <summary className="min-h-10 cursor-pointer content-center text-sm font-semibold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">날짜별 수치 보기</summary>
      <div className="mt-3 overflow-x-auto focus-visible:outline-2 focus-visible:outline-brand-primary" role="region" aria-label="날짜별 요청 표 가로 스크롤" tabIndex={0}>
        <table className="w-full min-w-[320px] text-left text-sm tabular-nums">
          <caption className="sr-only">날짜별 요청과 오류 수치</caption>
          <thead><tr className="border-b border-line text-ink-muted"><th className="p-2" scope="col">날짜 (UTC)</th><th className="p-2" scope="col">요청</th><th className="p-2" scope="col">오류 응답</th><th className="p-2" scope="col">실행 오류</th></tr></thead>
          <tbody>{values.slice().reverse().map((value) => <tr key={value.date} className="border-b border-line"><th scope="row" className="p-2 font-normal"><time dateTime={value.date}>{value.date}</time></th><td className="p-2">{value.requests === undefined ? '미기록' : `${value.requests.toLocaleString('ko-KR')}건`}</td><td className={`p-2 ${value.responseErrors ? 'text-danger' : ''}`}>{value.responseErrors === undefined ? '미기록' : `${value.responseErrors.toLocaleString('ko-KR')}건`}</td><td className={`p-2 ${value.executionErrors ? 'text-danger' : ''}`}>{value.executionErrors === undefined ? missingExecution : `${value.executionErrors.toLocaleString('ko-KR')}건`}</td></tr>)}</tbody>
        </table>
      </div>
    </details>}
  </div>
}
