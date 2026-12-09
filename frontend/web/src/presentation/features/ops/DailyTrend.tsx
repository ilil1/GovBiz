type DailyTrendData = {
  from: string
  to: string
  days: Array<{ date: string; features: Array<{ total: number; serverErrors: number }> }>
}

const dayMs = 86_400_000
const utcDate = (ms: number) => new Date(ms).toISOString().slice(0, 10)

export function DailyTrend({ data, showDailyValues = true }: { data: DailyTrendData; showDailyValues?: boolean }) {
  const byDay = new Map(data.days.map((day) => [day.date, day.features.reduce((sum, row) => ({ requests: sum.requests + row.total, errors: sum.errors + row.serverErrors }), { requests: 0, errors: 0 })]))
  const dates: string[] = []
  for (let day = Date.parse(`${data.from}T00:00:00Z`); day <= Date.parse(`${data.to}T00:00:00Z`); day += dayMs) dates.push(utcDate(day))
  const largest = Math.max(1, ...Array.from(byDay.values(), (row) => row.requests))
  const showTick = (index: number, limit: number) => dates.length <= limit || Array.from(
    { length: limit }, (_, tick) => Math.round(tick * (dates.length - 1) / (limit - 1)),
  ).includes(index)
  return <div className="mt-5">
    <div className="flex flex-wrap gap-4 text-xs text-ink-muted" aria-label="차트 범례"><span><span aria-hidden="true" className="mr-1 inline-block h-2 w-2 rounded-full bg-[#9ac7a7]" />요청</span><span><span aria-hidden="true" className="mr-1 inline-block h-2 w-2 rounded-full bg-danger" />서버 오류</span><span><span aria-hidden="true" className="mr-1 inline-block h-1 w-3 rounded-full bg-[#a0aba4] align-middle" />기록 없음</span></div>
    <div role="img" aria-label={showDailyValues ? '날짜별 요청과 서버 오류 막대 그래프. 각 날짜의 수치는 아래 날짜별 수치 보기에서 확인하세요.' : '날짜별 요청과 서버 오류 막대 그래프. 날짜별 수치는 아래 날짜·기능별 상세 보기에서 확인하세요.'} className="relative mt-5 min-w-0">
      {byDay.size > 0 && <><span aria-hidden="true" className="absolute left-0 top-0 text-xs tabular-nums text-ink-muted">{Math.max(...Array.from(byDay.values(), (row) => row.requests)).toLocaleString('ko-KR')}</span><span aria-hidden="true" className="absolute bottom-20 left-0 text-xs text-ink-muted">0</span></>}
      <div className="ml-9 mr-12" aria-hidden="true">
        <ol className="m-0 flex h-36 list-none items-end gap-px border-b border-line p-0">{dates.map((date) => {
          const total = byDay.get(date)
          return <li key={date} data-state={total ? 'recorded' : 'missing'} title={total ? `${date} · 요청 ${total.requests.toLocaleString('ko-KR')}건 · 서버 오류 ${total.errors.toLocaleString('ko-KR')}건` : `${date} · 기록 없음`} className="flex h-full min-w-0 flex-1 items-end justify-center">{total ? <div className="flex w-full max-w-8 flex-col justify-end overflow-hidden rounded-t bg-[#9ac7a7]" style={{ height: `${total.requests / largest * 100}%` }}>{total.requests > 0 && <span className="w-full bg-danger" style={{ height: `${total.errors / total.requests * 100}%` }} />}</div> : <span className="h-1 w-full max-w-3 rounded-full bg-[#a0aba4]" />}</li>
        })}</ol>
        <div className="flex h-20">{dates.map((date, index) => <div key={date} className="relative min-w-0 flex-1"><time dateTime={date} className={`absolute left-1/2 top-2 origin-top-left rotate-45 whitespace-nowrap text-[11px] font-semibold tabular-nums text-ink-muted ${showTick(index, 4) ? 'block' : 'hidden'} ${showTick(index, 8) ? 'sm:block' : 'sm:hidden'} ${showTick(index, 10) ? 'lg:block' : 'lg:hidden'} ${showTick(index, 14) ? 'xl:block' : 'xl:hidden'}`}>{date.slice(2).replaceAll('-', '.')}</time></div>)}</div>
      </div>
    </div>
    {showDailyValues && <details className="text-sm"><summary className="min-h-10 cursor-pointer content-center font-semibold text-brand-primary focus-visible:outline-2 focus-visible:outline-brand-primary">날짜별 수치 보기</summary><ol className="m-0 grid list-none gap-2 p-0 sm:grid-cols-2 lg:grid-cols-3">{dates.map((date) => {
      const total = byDay.get(date)
      return <li key={date} className="flex flex-wrap items-baseline justify-between gap-x-3 rounded-lg bg-surface-muted px-3 py-2 text-xs text-ink-muted"><span className="font-semibold tabular-nums text-ink">{date}</span>{total ? <span>요청 <strong className="tabular-nums text-ink">{total.requests.toLocaleString('ko-KR')}건</strong> · 오류 <strong className={total.errors ? 'tabular-nums text-danger' : 'tabular-nums text-ink'}>{total.errors.toLocaleString('ko-KR')}건</strong></span> : <span>기록 없음</span>}</li>
    })}</ol></details>}
  </div>
}
