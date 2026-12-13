import { useEffect, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'
import { OpsApiError, productionScopes } from '../../../data/ops/opsApi'
import { getTrace, listTraces, type TraceDetail, type TracePage, type TraceSummary } from '../../../data/ops/traceApi'
import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'
import { MonitoringHelp } from './MonitoringHelp'
import { TraceCost, TraceUsagePanel } from './TraceUsagePanel'
import { useTraceUsage } from './useTraceUsage'

const path = '/ops/traces'
const names = [
  ['support-program-search', '공고 검색'], ['assistant-agent', 'AI 도우미'], ['support-program-evidence', '공고 근거 답변'],
  ['combination-review', '중복 지원 검토'],
] as const
const field = 'min-h-11 w-full rounded-xl border border-line bg-white px-3 text-sm focus:outline-2 focus:outline-brand-primary'
const date = (value: string | null) => value ? new Date(value).toLocaleString('ko-KR') : '기록 없음'
const dayMs = 86_400_000
const utcDay = (time: number) => new Date(time).toISOString().slice(0, 10)
const defaultPeriod = () => ({ from: utcDay(Date.now() - 7 * dayMs), to: utcDay(Date.now()) })
const periodFromTimes = (from: string | null, to: string | null) => {
  const start = Date.parse(from ?? '')
  const end = Date.parse(to ?? '')
  return Number.isFinite(start) && Number.isFinite(end) && end > start
    ? { from: utcDay(start), to: utcDay(end - 1) } : null
}
const parseUtcDay = (value: string) => {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return NaN
  const time = Date.parse(`${value}T00:00:00Z`)
  return Number.isFinite(time) && utcDay(time) === value ? time : NaN
}
const seoulTime = (value: number) => new Intl.DateTimeFormat('ko-KR', {
  timeZone: 'Asia/Seoul', year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
}).format(value)
const stageNames: Record<string, string> = {
  'search.total': '공고 검색', 'search.ranking.request': '공고 검색 순위 요청', 'search.ranking.model': '공고 검색 모델 호출',
  'search.semantic.request': '공고 의미 검색 요청',
  'assistant.total': 'AI 도우미', 'assistant.agent': 'AI 도우미 에이전트', 'assistant.model': 'AI 도우미 모델 호출',
  'evidence.total': '공고 근거 답변', 'evidence.answer': '공고 근거 답변', 'evidence.model': '공고 근거 답변 모델 호출',
  'combination.total': '중복 지원 검토', 'combination.review': '중복 지원 검토', 'combination.model': '중복 지원 검토 모델 호출',
  'evidence.index': '공고 문서 색인', 'evidence.search': '공고 근거 검색', 'evidence.embedding.request': '공고 문서 임베딩 호출',
}
const nameLabel = (value: string) => stageNames[value] ?? names.find(([name]) => name === value)?.[1] ?? (value || '이름 없는 실행')
const isModelCall = (item: TraceSummary) => ['GENERATION', 'EMBEDDING'].includes(item.type.toUpperCase())
const environmentLabel = (value: string | null) => {
  const environment = value?.trim()
  return environment === 'production' ? '운영 (production)' : environment === 'development' ? '개발 (development)' : environment || '기록 없음'
}
const message = (error: unknown) => error instanceof Error ? error.message : '실행 추적을 불러오지 못했습니다.'
const listKeys = ['name', 'from_time', 'to_time', 'cursor'] as const
function listQuery(search: URLSearchParams) {
  const query = new URLSearchParams()
  for (const key of listKeys) { const value = search.get(key); if (value) query.set(key, value) }
  return query
}
function ErrorNotice({ error, onRetry }: { error: string; onRetry: () => void }) {
  return <div className="rounded-xl border border-red-200 bg-red-50 p-4" role="alert"><p>{error}</p><button className={`${styles.secondaryButton} mt-3`} onClick={onRetry}>다시 조회</button></div>
}
function Level({ value }: { value: string }) {
  return <span className={workspaceTagClassName(value === 'ERROR' ? 'danger' : value === 'WARNING' ? 'warn' : 'muted')}>{value === 'ERROR' ? '오류' : value === 'WARNING' ? '주의' : value || '미기록'}</span>
}
function Metrics({ item }: { item: TraceSummary }) {
  const missingModelMetric = isModelCall(item) ? '기록 없음' : '모델 호출 단계에서 확인'
  return <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
    <div><dt className="text-ink-muted">모델</dt><dd className="mt-1 break-all">{item.model?.trim() || missingModelMetric}</dd></div>
    <div><dt className="text-ink-muted">소요 시간</dt><dd className="mt-1">{item.latency_seconds === null ? '기록 없음' : `${item.latency_seconds.toLocaleString('ko-KR', { maximumFractionDigits: 3 })}초`}</dd></div>
    <div><dt className="text-ink-muted">단계별 Langfuse 비용 (USD)</dt><dd className="mt-1">{item.total_cost === null ? missingModelMetric : `$${item.total_cost.toLocaleString('en-US', { maximumFractionDigits: 8 })}`}</dd></div>
    <div><dt className="text-ink-muted">환경</dt><dd className="mt-1 break-all">{environmentLabel(item.environment)}</dd></div>
  </dl>
}
function ListMetrics({ item, usage }: { usage: ReturnType<typeof useTraceUsage>; item: TracePage['results'][number] }) {
  const summary = item.call_summary
  const partial = summary.status === 'partial'
  return <>
    <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
      <div className="min-w-0"><dt className="text-ink-muted">모델</dt><dd className="mt-1 break-all">{summary.models.length
        ? <ul className="space-y-1">{summary.models.map((model) => <li key={model}>{model}</li>)}</ul>
        : summary.call_count ? '모델명 기록 없음' : partial ? '집계 미완료' : '기록된 모델 호출 없음'}</dd></div>
      <div><dt className="text-ink-muted">소요 시간</dt><dd className="mt-1">{item.latency_seconds === null ? '기록 없음' : `${item.latency_seconds.toLocaleString('ko-KR', { maximumFractionDigits: 3 })}초`}</dd></div>
      <div><dt className="text-ink-muted">추적 전체 앱 비용 (USD)</dt><dd className="mt-1"><TraceCost traceId={item.trace_id} usage={usage} /></dd></div>
      <div><dt className="text-ink-muted">환경</dt><dd className="mt-1 break-all">{environmentLabel(item.environment)}</dd></div>
    </dl>
    <p className="text-xs text-ink-muted">{partial ? '현재 확인된 모델 호출' : '모델 호출'} {summary.call_count.toLocaleString('ko-KR')}건
      {summary.missing_model_count > 0 && ` · 모델명 미기록 ${summary.missing_model_count.toLocaleString('ko-KR')}건`}
      {summary.missing_cost_count > 0 && ` · Langfuse 비용 미기록 ${summary.missing_cost_count.toLocaleString('ko-KR')}건`}
    </p>
    <details className="text-xs text-ink-muted">
      <summary className="cursor-pointer">실행별 Langfuse 비용 보기</summary>
      <dl>
        <div><dt className="text-ink-muted">이 실행의 Langfuse 비용 (USD)</dt><dd className="mt-1">{summary.recorded_cost === null ? '비용 기록 없음' : `$${summary.recorded_cost.toLocaleString('en-US', { maximumFractionDigits: 8 })}`}</dd></div>
      </dl>
      {(partial || summary.missing_cost_count > 0) && <p className="rounded-lg bg-surface-muted p-3 text-xs text-ink-muted">{partial
        ? `집계가 아직 완전하지 않습니다. ${summary.recorded_cost === null ? '확인된 비용 기록이 없습니다.' : '표시된 비용은 현재 확인된 금액입니다.'} 진행 중이거나 아직 조회되지 않은 호출은 반영 후 달라질 수 있습니다.`
        : '비용이 기록된 호출만 합산한 금액입니다. 비용 미기록 호출은 0원으로 포함하지 않습니다.'}</p>}
    </details>
  </>
}

export function TraceListPage({ onExpired }: { onExpired: () => void }) {
  const [search, setSearch] = useSearchParams()
  const query = listQuery(search).toString()
  const [data, setData] = useState<TracePage | null>(null)
  const usage = useTraceUsage(onExpired, data)
  const [error, setError] = useState('')
  const [completedAt, setCompletedAt] = useState<number | null>(null)
  const [reload, setReload] = useState(0)
  const [name, setName] = useState(search.get('name') ?? '')
  const [period, setPeriod] = useState(() => periodFromTimes(search.get('from_time'), search.get('to_time')) ?? defaultPeriod())
  const [periodError, setPeriodError] = useState('')
  const periodTouched = useRef(false)
  const expiry = useRef(onExpired); expiry.current = onExpired
  useEffect(() => {
    const params = new URLSearchParams(query)
    setName(params.get('name') ?? '')
    periodTouched.current = false
    setPeriod(periodFromTimes(params.get('from_time'), params.get('to_time')) ?? defaultPeriod())
    setPeriodError('')
  }, [query])
  useEffect(() => {
    const controller = new AbortController()
    const params = new URLSearchParams(query)
    setData(null); setError(''); setCompletedAt(null)
    listTraces(Object.fromEntries(params), controller.signal).then((value) => {
      if (!controller.signal.aborted) {
        if (!params.has('from_time') && !params.has('to_time') && !periodTouched.current) {
          const applied = periodFromTimes(value.from_time, value.to_time)
          if (applied) setPeriod(applied)
        }
        setData(value); setCompletedAt(Date.now())
      }
    }).catch((reason) => {
      if (controller.signal.aborted) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else setError(message(reason))
    })
    return () => controller.abort()
  }, [query, reload])
  const currentQuery = listQuery(search)
  if (data) { currentQuery.set('from_time', data.from_time); currentQuery.set('to_time', data.to_time) }
  const changePage = (cursor: string | null) => {
    if (cursor) currentQuery.set('cursor', cursor); else currentQuery.delete('cursor')
    setSearch(currentQuery)
  }
  return <>
    <WorkspacePageHeader title="AI 실행 추적" titleAccessory={<MonitoringHelp label="AI 실행 추적" title={null} compact>
      <p className="m-0">수집된 개별 실행을 선택하면 모델 호출과 처리 단계, 기록된 오류를 확인할 수 있습니다. 새 AI 호출은 발생하지 않습니다.</p>
      <p className="mt-3 mb-0">전체 요청·비용과 기능별 추세는 실사용 모니터링에서 확인하세요. 이 목록은 수집된 실행만 보여줍니다. 선택 업무의 서비스별 시작 단계를 최신순으로 조회하며 같은 추적이 여러 행에 나타날 수 있습니다. 페이지를 이동해도 조회 기간은 유지됩니다.</p>
    </MonitoringHelp>} actions={<Link to="/ops/usage" className={styles.secondaryButton}>전체 현황 보기</Link>} />
    <div className={styles.content}>
      <div className={styles.card}>
      <h2 className={styles.cardTitle}>조회 조건</h2>
      <form className="flex flex-wrap items-end gap-3" aria-label="실행 추적 필터" onSubmit={(event) => {
        event.preventDefault()
        const start = parseUtcDay(period.from)
        const end = parseUtcDay(period.to)
        if (!Number.isFinite(start) || !Number.isFinite(end) || end < start || end - start >= 30 * dayMs) {
          setPeriodError('시작일과 종료일을 확인해 주세요. 최대 30일을 조회할 수 있습니다.')
          return
        }
        setPeriodError('')
        const next = new URLSearchParams({ from_time: new Date(start).toISOString(), to_time: new Date(end + dayMs).toISOString() })
        if (name) next.set('name', name)
        if (listQuery(next).toString() === query) setReload((value) => value + 1)
        else setSearch(next)
      }}>
        <label className="grid gap-1 text-xs font-semibold text-ink-muted">시작일 (UTC)<input className={field} type="date" value={period.from} onChange={(event) => { periodTouched.current = true; setPeriod((value) => ({ ...value, from: event.target.value })) }} /></label>
        <label className="grid gap-1 text-xs font-semibold text-ink-muted">종료일 (UTC)<input className={field} type="date" value={period.to} onChange={(event) => { periodTouched.current = true; setPeriod((value) => ({ ...value, to: event.target.value })) }} /></label>
        <label className="grid gap-1 text-xs font-semibold text-ink-muted">실행 이름<select className={field} value={name} onChange={(event) => setName(event.target.value)}>
          <option value="">전체 실행</option>{names.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          {name && !names.some(([value]) => value === name) && <option value={name}>{name}</option>}
        </select></label>
        <button className={styles.secondaryButton} type="submit">기간 적용</button>
      </form>
      {periodError && <p role="alert" className="m-0 text-sm text-danger">{periodError}</p>}
      {completedAt !== null && <p className="m-0 text-xs text-ink-muted">조회 완료 {seoulTime(completedAt)} (한국 시간)</p>}
      </div>
      {error ? <ErrorNotice error={error} onRetry={() => setReload((value) => value + 1)} /> : !data ? <p role="status">실행 추적을 불러오고 있습니다.</p> : <>
        <section aria-label="AI 실행 목록" className={styles.card}>
          <h2 className={styles.cardTitle}>실행 목록 · <span className="sr-only">이 페이지 </span><span className="tabular-nums">{data.results.length.toLocaleString('ko-KR')}건</span></h2>
          {data.results.length > 0 && <p className="text-sm text-ink-muted">앱 비용은 요청 전체의 추정액입니다. 같은 추적 ID를 공유하는 실행에는 동일한 금액이 표시됩니다.</p>}
          {!data.results.length ? <div><h3 className={styles.cardTitle}>이 기간에 기록된 실행이 없습니다.</h3><p className="text-sm text-ink-muted">기간이나 실행 이름을 바꿔 조회하세요. 최근 실행은 기록 반영까지 잠시 걸릴 수 있습니다.</p></div> : <ul className="divide-y divide-line">
            {data.results.map((item) => <li key={item.id} className="py-4"><article className="min-w-0">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0"><h3 className="m-0 text-sm font-semibold text-ink"><Link className="break-words text-brand-primary underline underline-offset-4" to={`${path}/${encodeURIComponent(item.trace_id)}?${currentQuery}`}>{nameLabel(item.name)} · {item.id.slice(0, 8)}</Link></h3><p className="mt-1 text-xs text-ink-muted">{date(item.started_at)} · {item.type}{item.name && ` · ${item.name}`}</p></div>
                <div className="flex flex-wrap items-center gap-3">{item.level.trim().toUpperCase() !== 'DEFAULT' && <Level value={item.level} />}<Link className={styles.secondaryButton} to={`${path}/${encodeURIComponent(item.trace_id)}?${currentQuery}`}>호출 상세 보기 →</Link></div>
              </div>
              <div className="mt-3"><ListMetrics item={item} usage={usage} /></div>
              {item.status_message && <p className="rounded-lg bg-surface-muted p-3 text-sm whitespace-pre-wrap break-words">실행 메시지: {item.status_message}</p>}
            </article></li>)}
          </ul>}
          <nav aria-label="실행 추적 페이지" className={styles.pagination}>
            <button className={styles.secondaryButton} disabled={!search.get('cursor')} onClick={() => changePage(null)}>첫 페이지</button>
            <button className={styles.secondaryButton} disabled={!data.next_cursor} onClick={() => changePage(data.next_cursor)}>다음 페이지</button>
          </nav>
        </section>
      </>}
    </div>
  </>
}

function Payload({ label, value }: { label: string; value: unknown }) {
  const text = value === null || value === undefined ? '기록 없음' : typeof value === 'string' ? value : JSON.stringify(value, null, 2)
  return <div className="min-w-0"><h3 className="mb-2 text-sm font-bold">{label}</h3><pre className="max-h-96 overflow-auto rounded-xl bg-surface-muted p-3 text-xs whitespace-pre-wrap break-words">{text || '(빈 값)'}</pre></div>
}

export function TraceDetailPage({ onExpired }: { onExpired: () => void }) {
  const { traceId = '' } = useParams()
  const [search, setSearch] = useSearchParams()
  const cursor = search.get('detail_cursor') ?? undefined
  const [data, setData] = useState<TraceDetail | null>(null)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const expiry = useRef(onExpired); expiry.current = onExpired
  useEffect(() => {
    const controller = new AbortController()
    setData(null); setError('')
    getTrace(traceId, cursor, controller.signal).then((value) => {
      if (!controller.signal.aborted) setData(value)
    }).catch((reason) => {
      if (controller.signal.aborted) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else setError(message(reason))
    })
    return () => controller.abort()
  }, [traceId, cursor, reload])
  const query = listQuery(search).toString()
  const sample = search.get('sample') ?? ''
  const samplePage = search.get('page') ?? ''
  const sampleScope = search.get('scope') ?? ''
  const sampleFrom = search.get('from') ?? ''
  const sampleTo = search.get('to') ?? ''
  const sampleQuery = new URLSearchParams()
  if (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(sample)) {
    sampleQuery.set('sample', sample)
    if (/^[1-9][0-9]{0,5}$/.test(samplePage)) sampleQuery.set('page', samplePage)
    if (productionScopes.some((scope) => scope === sampleScope)) sampleQuery.set('scope', sampleScope)
    const start = parseUtcDay(sampleFrom); const end = parseUtcDay(sampleTo)
    if (Number.isFinite(start) && Number.isFinite(end) && end >= start && end - start < 31 * dayMs) { sampleQuery.set('from', sampleFrom); sampleQuery.set('to', sampleTo) }
  }
  const sampleBack = sampleQuery.size ? `/ops/production-quality?${sampleQuery}` : null
  const back = sampleBack ?? (query ? `${path}?${query}` : path)
  const observations = new Map(data?.observations.map((item) => [item.id, item]))
  const depth = (id: string) => {
    const visited = new Set([id]); let parent = observations.get(id)?.parent_observation_id; let level = 0
    while (parent && observations.has(parent) && !visited.has(parent) && level < 4) {
      visited.add(parent); level += 1; parent = observations.get(parent)?.parent_observation_id
    }
    return level
  }
  const changePage = (next: string | null) => {
    const query = new URLSearchParams(search)
    if (next) query.set('detail_cursor', next); else query.delete('detail_cursor')
    setSearch(query)
  }
  return <>
    <WorkspacePageHeader title="실행 추적 상세" parent={{ to: back, label: sampleBack ? '운영 표본 품질' : 'AI 실행 추적' }} actions={<button className={styles.secondaryButton} onClick={() => setReload((value) => value + 1)}>다시 조회</button>} />
    <div className={styles.content}>
      <Link to={back} className={styles.quietLink}>{sampleBack ? '← 운영 표본 다시 열기' : '← 조회하던 실행 목록으로'}</Link>
      {sampleBack && <p className="m-0 text-sm text-ink-muted">작성 중인 검토 내용은 원래 탭에 유지됩니다. 이 링크는 표본을 다시 불러옵니다.</p>}
      <p className="text-xs break-all text-ink-muted">추적 ID: {traceId}</p>
      <p className="m-0 text-sm leading-6 text-ink-muted">이 실행에 연결된 앱 사용량과 아래 처리 단계의 오류를 함께 확인하세요. 전체 사용량·비용은 실사용 모니터링에서 볼 수 있습니다.</p>
      <TraceUsagePanel key={traceId} traceId={traceId} onExpired={onExpired} />
      {error ? <ErrorNotice error={error} onRetry={() => setReload((value) => value + 1)} /> : !data ? <p role="status">실행 단계를 불러오고 있습니다.</p> : <>
        <p className="text-sm text-ink-muted">이 페이지 {data.observations.length}개 단계입니다. 모델 호출 단계(GENERATION·EMBEDDING)는 펼쳐 표시하며 모델·기록된 비용·토큰 사용량을 확인할 수 있습니다. 단계별 Langfuse 비용은 중첩될 수 있어 앱 비용에 더하지 않습니다.</p>
        <section aria-label="실행 단계" className="flex min-w-0 flex-col gap-3">
          {!data.observations.length && <p>이 페이지에 기록된 단계가 없습니다.</p>}
          {data.observations.map((item, index) => <details key={`${cursor ?? 'first'}:${item.id}`} open={index === 0 || isModelCall(item)} className={`${styles.card} min-w-0`}>
            <summary className="cursor-pointer text-sm font-bold [overflow-wrap:anywhere]" style={{ paddingInlineStart: `${depth(item.id) * 12}px` }}><span>{nameLabel(item.name)}</span> {isModelCall(item) && <span className={workspaceTagClassName('muted')}>모델 호출 단계</span>} <span className="ml-2 text-xs font-normal text-ink-muted">{nameLabel(item.name) !== item.name && item.name && `${item.name} · `}{item.type} · {date(item.started_at)}</span> <Level value={item.level} /></summary>
            <div className="mt-4 flex min-w-0 flex-col gap-4">
              <p className="text-xs break-all text-ink-muted">단계 ID: {item.id}{item.parent_observation_id && ` · 상위 단계: ${nameLabel(observations.get(item.parent_observation_id)?.name ?? '')} (${item.parent_observation_id})`}</p>
              <p className="text-xs text-ink-muted">시작: {date(item.started_at)} · 종료: {date(item.ended_at)}</p>
              <Metrics item={item} />
              <Payload label="토큰 사용량" value={item.usage_details} />
              {item.status_message && <Payload label="실행 메시지" value={item.status_message} />}
              <div className="grid min-w-0 gap-4 xl:grid-cols-2"><Payload label="입력" value={item.input} /><Payload label="출력" value={item.output} /></div>
              <Payload label="추가 기록" value={item.metadata} />
            </div>
          </details>)}
        </section>
        <nav aria-label="실행 단계 페이지" className={styles.pagination}><button className={styles.secondaryButton} disabled={!cursor} onClick={() => changePage(null)}>첫 단계 페이지</button><button className={styles.secondaryButton} disabled={!data.next_cursor} onClick={() => changePage(data.next_cursor)}>다음 단계</button></nav>
      </>}
    </div>
  </>
}
