import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { getPerformanceDashboard, OpsApiError } from '../../../data/ops/opsApi'
import type { PerformanceDashboard as Dashboard, PerformancePoint, PerformanceSeries } from '../../../data/ops/opsApi'
import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { DashboardReviewStatus } from './DashboardReviewStatus'
import { MonitoringHelp } from './MonitoringHelp'

const metrics = [
  { key: 'status', label: '답변 상태 일치율', color: '#13795b', description: '답변 가능·근거 부족 상태가 참조 조건과 일치한 비율', help: '질문에 답해야 하는지, 근거가 부족해 답변을 보류해야 하는지 평가 자료의 기준과 AI의 판단이 일치한 비율입니다. 답변 내용이 사실에 맞는지까지 평가하지는 않습니다.' },
  { key: 'citation', label: '근거 인용 재현율', color: '#2563eb', description: '참조 근거 중 답변이 인용한 근거의 비율', help: '평가 자료에서 답변에 필요하다고 지정한 근거 중 AI가 답변에 인용한 비율입니다. 100%는 필요한 근거를 모두 인용했다는 뜻이며, 답변이 사실에 맞는지까지 보장하지는 않습니다.' },
  { key: 'faithfulness', label: '답변의 근거 충실도', color: '#a16207', description: 'AI 평가자가 제공된 근거와 답변의 일치 정도를 판단한 점수', help: 'AI 평가자가 답변과 제공된 공고 내용의 일치 정도를 판단합니다. 자동 판정은 사실 정확성을 보장하지 않으며 사람이 답변과 근거를 검토해야 합니다.' },
  { key: 'relevancy', label: '질문 관련성', color: '#7c3aed', description: 'AI 평가자가 답변 내용이 질문과 관련 있는지 판단한 점수', help: 'AI 평가자가 답변의 각 내용이 질문과 관련 있는지 판단합니다. 점수가 높아도 필요한 내용을 빠짐없이 답했거나 사실에 맞는다는 보장은 없습니다.' },
] as const
type Metric = typeof metrics[number]['key']
type MetricDefinition = typeof metrics[number]
const field = 'min-h-11 w-full rounded-lg border border-line bg-white px-3 text-sm focus-visible:outline-2 focus-visible:outline-brand-primary'
const percent = (value: number | null) => value === null ? '미측정' : `${(value * 100).toLocaleString('ko-KR', { maximumFractionDigits: 1 })}%`
const date = (value: string) => new Date(value).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul', year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })
const chartDate = (value: string) => new Date(value).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false })
const runPath = (point: PerformancePoint) => `/ops/evaluations/${point.run_id}`

function change(current: PerformancePoint, previous: PerformancePoint | undefined, key: Metric) {
  const now = current.values[key], before = previous?.values[key]
  if (now === null || before == null || !current.coverage[key] || current.coverage[key] !== previous?.coverage[key]) return '비교 가능한 이전 측정 없음'
  const delta = (now - before) * 100
  return delta === 0 ? '이전 측정과 동일' : `이전 대비 ${delta > 0 ? '+' : '−'}${Math.abs(delta).toLocaleString('ko-KR', { maximumFractionDigits: 1 })}%p`
}

function differentEvaluationConditions(left: PerformanceSeries, right: PerformanceSeries) {
  const differences: string[] = []
  if (left.evaluator_version !== right.evaluator_version) differences.push('채점 버전')
  if (JSON.stringify([...left.case_ids].sort()) !== JSON.stringify([...right.case_ids].sort())) differences.push('평가 사례')

  return differences
}

function modelDifference(current: PerformancePoint, reference: PerformancePoint, key: Metric) {
  const value = current.values[key], baseline = reference.values[key]
  if (value === null || baseline === null) return '비교할 측정값 없음'
  if (!current.prompt_sha256 || !reference.prompt_sha256) return '프롬프트 확인 불가'
  if (current.prompt_sha256 !== reference.prompt_sha256) return '프롬프트 다름'
  if (!current.generation_config_sha256 || !reference.generation_config_sha256) return '생성 설정 확인 불가'
  if (current.generation_config_sha256 !== reference.generation_config_sha256) return '생성 설정 다름'
  if (!current.coverage[key] || !reference.coverage[key]) return '측정 사례 확인 불가'
  if (current.coverage[key] !== reference.coverage[key]) return key === 'faithfulness' || key === 'relevancy' ? '측정 사례 또는 AI 판정 설정 다름' : '측정 사례 다름'
  const delta = (value - baseline) * 100
  return delta === 0 ? '기준 대비 동일' : `기준 대비 ${delta > 0 ? '+' : '−'}${Math.abs(delta).toLocaleString('ko-KR', { maximumFractionDigits: 1 })}%p`
}

export function PerformanceDashboard({ onExpired }: { onExpired: () => void }) {
  const [data, setData] = useState<Dashboard | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [revision, setRevision] = useState(0)
  const expiry = useRef(onExpired); expiry.current = onExpired
  const [params, setParams] = useSearchParams()
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError('')
    getPerformanceDashboard(controller.signal).then((result) => {
      if (!controller.signal.aborted) setData(result)
    }).catch((reason) => {
      if (controller.signal.aborted) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else setError(reason instanceof OpsApiError && reason.status === 404 ? '성능 조회 API를 찾을 수 없습니다. Ops 서버에 최신 변경을 적용한 뒤 다시 확인하세요.' : reason instanceof Error ? reason.message : '대시보드를 불러오지 못했습니다.')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [revision])
  const model = params.get('model') || data?.configured_model || ''
  const days = ['30', '90', 'all'].includes(params.get('days') ?? '') ? params.get('days')! : 'all'
  const groups = data?.series.filter((series) => series.model === model) ?? []
  const selected = groups.find((series) => series.id === params.get('series')) ?? groups[0]
  const cutoff = days === 'all' ? -Infinity : Date.parse(data?.as_of ?? '') - Number(days) * 86_400_000
  const points = selected?.points.filter((point) => Date.parse(point.measured_at) >= cutoff) ?? []
  const latest = points.at(-1)
  const measuredModels = new Set(data?.series.map((series) => series.model) ?? [])
  const models = [...new Set([data?.configured_model ?? '', ...data?.allowed_models ?? [], ...measuredModels, model])].filter(Boolean)
  const displayedMetrics = metrics.filter((item) => item.key !== 'faithfulness' || data?.series.some((series) => series.points.some((point) => point.values.faithfulness !== null)))
  const filter = (key: string, value: string) => {
    const next = new URLSearchParams(params); next.set(key, value)
    if (key === 'model') next.delete('series')
    setParams(next)
  }
  return <>
    <WorkspacePageHeader title="성능 대시보드" actions={<button className={styles.secondaryButton} disabled={loading} onClick={() => setRevision((value) => value + 1)}>{loading ? '불러오는 중…' : '지표 새로고침'}</button>} />
    <div className={styles.content}>
      {error && <p role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800">{error}{data && ' 마지막 조회 결과를 표시하고 있습니다.'}</p>}
      {loading && !data && <p role="status">저장된 평가 지표를 불러오고 있습니다.</p>}
      {data && <>
        <section className="rounded-xl border border-line bg-white p-5" aria-label="집계 기준">
          <MonitoringHelp compact label="등록한 평가 자료의 저장 이력" title={<h2 className="font-semibold text-ink">등록한 평가 자료의 저장 이력</h2>}><p>등록한 평가 자료의 모든 게시 버전과 보관된 자료의 이력을 포함합니다. ‘처리 완료’는 저장 기록의 처리 상태이며, 이 PC에서 새로 모델을 호출한 횟수를 뜻하지 않습니다.</p></MonitoringHelp>
          {data.window.truncated && <p className="mt-2 text-sm leading-6 text-ink-muted">최근 {data.window.limit}건까지만 조회하므로 전체 기간 통계가 아닙니다.</p>}
          <dl className="mt-4 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">{([['처리 완료', data.states.completed], ['실패·결과 오류', data.states.failed], ['진행 중', data.states.active], ['취소', data.states.cancelled]] as const).map(([label, count]) => <div key={label} className="rounded-lg bg-surface-muted p-3"><dt className="text-ink-muted">{label}</dt><dd className="mt-1 text-xl font-semibold tabular-nums">{count}<span className="ml-1 text-xs font-normal">건</span></dd></div>)}</dl>
          <details className="mt-4 text-sm">
            <summary className="cursor-pointer py-2 font-medium text-ink focus-visible:outline-2 focus-visible:outline-brand-primary">통계에 포함하는 기준</summary>
            <div className="mt-2 space-y-2 text-xs leading-6 text-ink-muted">
              <p>새 모델 실행의 완료 결과와 그 실행의 판정 재개·후처리 복구 결과를 사용합니다. 서로 다른 실행은 답변이 같아도 각각 집계합니다. 같은 실행을 같은 조건으로 여러 번 정리한 경우에는 한 번만 집계하며 복구는 원본 실행 시각을 사용합니다.</p>
              <p className="font-semibold text-ink">실측에서 제외한 기록</p>
              <ul className="list-disc space-y-2 pl-5">
                <li><strong>저장 응답 재평가 {data.excluded.replay}건</strong>: 이전에 저장한 답변을 다시 평가하려는 기록은 새 AI 실행이 아니므로 제외합니다.{data.excluded.replay === 0 && ' 현재 해당 기록은 없습니다.'}</li>
                <li><strong>미완료 {data.excluded.incomplete}건</strong>: 재평가를 제외한 평가 중 완료 상태가 아니어서 성능 지표에 넣지 않은 기록입니다. 진행 중인 평가뿐 아니라 실패하거나 취소된 평가도 여기에 포함될 수 있습니다.{data.excluded.incomplete === 0 && ' 현재 해당 기록은 없습니다.'}</li>
                <li><strong>실측 근거 확인 불가 {data.excluded.unverifiable}건</strong>: 새로 실행한 평가인지 또는 비교에 필요한 정보가 충분한지 확인할 수 없는 기록입니다.{data.excluded.unverifiable === 0 && ' 현재 해당 기록은 없습니다.'}</li>
                <li><strong>같은 실행 중복 {data.excluded.duplicate}건</strong>: 같은 실행의 결과를 같은 조건으로 다시 정리하거나 복구해 중복 집계에서 제외한 기록입니다.{data.excluded.duplicate === 0 && ' 현재 해당 기록은 없습니다.'}</li>
              </ul>
              <p className="font-semibold text-ink">성능 변화 비교 기준</p>
              <p>질문이나 채점 기준이 달라지면 점수가 달라진 이유를 구분하기 어려워, 다음 조건이 같은 평가끼리 추이를 보여줍니다.</p>
              <ul className="list-disc space-y-1 pl-5">
                <li><strong>자료·사례</strong>: 평가에 사용한 자료와 그 내용, 질문</li>
                <li><strong>모델</strong>: 평가한 AI 모델</li>
                <li><strong>평가 범위</strong>: 같은 방식으로 답변을 평가했는지</li>
                <li><strong>채점 버전</strong>: 결과를 채점하는 기준과 방식</li>
              </ul>
              <p><strong>%p 차이</strong>는 두 비율을 직접 뺀 값입니다. 예를 들어 이전 80%, 이번 90%라면 10%p 상승입니다. 직전 결과에 같은 지표의 값이 있고 실제로 측정된 사례도 같을 때만 표시합니다.</p>
              <p>측정하지 않은 지표는 0점으로 취급하지 않습니다.</p>
              {selected && <p className="break-all">자료 해시: {selected.fixture_sha256}<br />채점 버전: {selected.evaluator_version}</p>}
            </div>
          </details>
        </section>
        <section aria-label="조회 범위" className="rounded-xl border border-line bg-white p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <MonitoringHelp compact label="조회 범위" title={<h2 className="font-semibold text-ink">조회 범위</h2>}>
              <p>저장된 평가 결과를 보여주며 실시간 서비스 전체의 품질을 의미하지 않습니다. 실측 결과가 없는 모델은 ‘미측정’으로 표시하고, 선택만으로 평가가 실행되지는 않습니다.</p>
            </MonitoringHelp>
            {latest && selected && <Link className={`${styles.secondaryButton} ml-auto`} to={runPath(latest)}>최근 답변·검토 확인 →</Link>}
          </div>
          <div className="mt-4 grid gap-4 xl:grid-cols-[1fr_2fr_1fr]">
            <label className="min-w-0 text-sm font-medium">측정 모델<select className={`${field} mt-2`} value={model} onChange={(event) => filter('model', event.target.value)}>{models.map((name) => <option key={name} value={name}>{name}{name === data.configured_model ? ' · 현재 평가 설정' : ''}{!measuredModels.has(name) ? ' · 미측정' : ''}</option>)}</select></label>
            <label className="min-w-0 text-sm font-medium">평가 자료 · 채점 버전<select className={`${field} mt-2`} value={selected?.id ?? ''} onChange={(event) => filter('series', event.target.value)} disabled={!groups.length}>{!groups.length && <option value="">비교할 실측 없음</option>}{groups.map((series) => <option key={series.id} value={series.id}>{series.dataset_label} · {series.evaluator_version.slice(0, 7)} · {series.points.length}회</option>)}</select></label>
            <label className="text-sm font-medium">측정 기간<select className={`${field} mt-2`} value={days} onChange={(event) => filter('days', event.target.value)}><option value="all">조회 범위 전체</option><option value="30">최근 30일</option><option value="90">최근 90일</option></select></label>
          </div>
        </section>
        {latest && selected ? <>
          <section aria-label="최근 성능 지표" className={`grid grid-cols-2 gap-3 ${displayedMetrics.length === 4 ? 'lg:grid-cols-5' : 'lg:grid-cols-4'}`}>
            {displayedMetrics.map((metric) => <article key={metric.key} className="rounded-xl border border-line bg-white p-4 sm:p-5"><MonitoringHelp compact label={metric.label} title={<h3 className="text-sm font-medium text-ink-muted">{metric.label}</h3>}><p>{metric.help}</p></MonitoringHelp><p className="mt-3 text-2xl font-bold tabular-nums sm:text-3xl text-ink">{percent(latest.values[metric.key])}</p><p className="mt-2 text-xs font-medium text-ink">{change(latest, points.at(-2), metric.key)}</p><p className="mt-3 text-xs leading-5 text-ink-muted">{latest.values[metric.key] !== null ? `${latest.samples[metric.key] ?? '미확인'}개 사례 측정 / 전체 ${selected.case_ids.length}개` : '저장된 측정값이 없습니다.'}</p></article>)}
            <article className="rounded-xl border border-line bg-white p-4 sm:p-5">
              <MonitoringHelp compact label="평균 답변 지연" title={<h3 className="text-sm font-medium text-ink-muted">평균 답변 지연</h3>}><p>전체 API 응답 시간과 다릅니다.</p></MonitoringHelp>
              <p className="mt-3 text-2xl font-bold tabular-nums sm:text-3xl text-ink">{latest.values.latency === null ? '미측정' : <>{(latest.values.latency / 1000).toLocaleString('ko-KR', { maximumFractionDigits: 2 })}<span className="ml-1 text-base font-medium">초</span></>}</p>
              <p className="mt-2 text-xs text-ink">{latest.values.latency === null ? '이 평가에는 답변 생성 시간이 저장되지 않았습니다.' : latest.samples.latency !== null ? `${latest.samples.latency}개 답변 측정 / 전체 ${selected.case_ids.length}개` : '저장된 답변 생성 시간'}</p>
            </article>
          </section>
          <ModelComparison series={data.series} selected={selected} reference={latest} cutoff={cutoff} displayedMetrics={displayedMetrics} />
          <DashboardReviewStatus key={`${latest.run_id}:${revision}`} runId={latest.run_id} onExpired={onExpired} />
          <TrendChart points={points} displayedMetrics={displayedMetrics} />
          <section className={styles.card} aria-label="실측 이력">
            <div className="flex flex-wrap items-center justify-between gap-2"><h2 className={styles.cardTitle}>실측 이력</h2><span className="text-xs text-ink-muted">같은 자료·사례·채점 버전 · 최근 순</span></div>
            <div className="mt-4 overflow-x-auto"><table className="w-full min-w-[640px] text-left text-sm"><caption className="sr-only">선택한 조건의 실측별 지표와 상세 평가 링크</caption><thead className="border-b border-line text-xs text-ink-muted"><tr>{['측정 시각 (서울)', ...displayedMetrics.map((metric) => metric.label), '프롬프트', '결과'].map((label) => <th key={label} scope="col" className="px-2 py-3 font-medium">{label}</th>)}</tr></thead><tbody>{points.slice().reverse().map((point) => <tr key={point.run_id} className="border-b border-line last:border-0"><th scope="row" className="px-2 py-4 font-normal">{date(point.measured_at)}{point.mode !== 'live' && <span className="mt-1 block text-xs text-ink-muted">{point.mode === 'judge' ? '판정 이어가기' : '후처리 복구'}</span>}</th>{displayedMetrics.map((metric) => <td key={metric.key} className="px-2 py-4 tabular-nums">{percent(point.values[metric.key])}</td>)}<td className="px-2 py-4 font-mono text-xs">{point.prompt_sha256?.slice(0, 7) ?? '미확인'}</td><td className="px-2 py-4"><Link className="font-medium text-brand-primary underline underline-offset-4" to={runPath(point)} aria-label={`${date(point.measured_at)} 평가 상세`}>상세 보기</Link></td></tr>)}</tbody></table></div>
          </section>
        </> : <section className={`${styles.card} py-10 text-center`} aria-label="실측 없음"><h2 className={styles.cardTitle}>이 조건의 실측 결과가 없습니다</h2>{!measuredModels.has(model) && <p className="mt-3 font-semibold text-ink">{model} · 미측정</p>}<p className="mx-auto mt-3 max-w-lg text-sm leading-6 text-ink-muted">측정 모델·자료·기간을 바꾸거나 평가 이력을 확인하세요. 저장 응답 재평가는 새 모델 측정으로 집계하지 않습니다.</p><Link to="/ops/evaluations" className={`${styles.secondaryButton} mt-5`}>평가 이력 확인</Link></section>}
      </>}
    </div>
  </>
}

function ModelComparison({ series, selected, reference, cutoff, displayedMetrics }: { series: PerformanceSeries[]; selected: PerformanceSeries; reference: PerformancePoint; cutoff: number; displayedMetrics: MetricDefinition[] }) {
  const rows = series.filter((item) => item.dataset_id === selected.dataset_id && item.fixture_sha256 === selected.fixture_sha256)
    .map((item) => ({ model: item.model, series: item, point: item.points.filter((value) => Date.parse(value.measured_at) >= cutoff).at(-1) }))
    .filter((row): row is { model: string; series: PerformanceSeries; point: PerformancePoint } => row.point !== undefined)
    .sort((left, right) => Number(right.series.id === selected.id) - Number(left.series.id === selected.id) || left.model.localeCompare(right.model) || Date.parse(right.point.measured_at) - Date.parse(left.point.measured_at))
  const otherModels = rows.some((row) => row.model !== selected.model)
  return <section className={styles.card} aria-label="모델별 결과 비교">
    <div className="flex flex-wrap items-start justify-between gap-3"><MonitoringHelp compact label="모델별 결과 비교" title={<h2 className={styles.cardTitle}>모델별 결과 비교</h2>}><p>선택한 자료와 원문이 같은 모델의 평가 조건별 기간 내 최신 실측입니다. 평가 조건이 다르면 수치는 표시하지만 직접 차이를 계산하지 않습니다.</p></MonitoringHelp><Link className={styles.secondaryButton} to="/ops/evaluations/new">다른 모델 평가하기</Link></div>
    <p className="mt-4 text-sm text-ink">차이 기준: <strong>{selected.model}</strong> · 위의 측정 모델을 바꾸면 차이 기준도 바뀝니다.</p>
    {!otherModels && <p className="mt-3 rounded-lg bg-surface-muted p-3 text-sm leading-6 text-ink-muted">아직 같은 자료로 측정한 다른 모델이 없습니다. 새 평가에서 같은 자료와 다른 모델을 선택해 실행한 뒤 지표를 새로고침하세요.</p>}
    <div className="mt-4 overflow-x-auto"><table className="w-full min-w-[900px] text-left text-sm">
      <caption className="sr-only">같은 평가 자료의 모델별 최신 지표와 선택 모델 대비 차이</caption>
      <thead className="border-b border-line text-xs text-ink-muted"><tr>{['모델', ...displayedMetrics.map((metric) => metric.label), '평균 답변 지연', '측정 시각 (서울)', '결과'].map((label) => <th key={label} scope="col" className="px-2 py-3 font-medium">{label}</th>)}</tr></thead>
      <tbody>{rows.map(({ model, point, series: measuredSeries }) => {
        const differences = differentEvaluationConditions(measuredSeries, selected)
        const isReference = measuredSeries.id === selected.id
        const duplicateModel = rows.filter((row) => row.model === model).length > 1
        return <tr key={measuredSeries.id} className={`border-b border-line last:border-0 ${isReference ? 'bg-brand-soft/40' : ''}`}>
        <th scope="row" className="px-2 py-4 font-semibold">{model}{isReference && <span className="mt-1 block text-xs font-normal text-brand-primary">차이 기준</span>}{differences.length > 0 && <span className="mt-1 block text-xs font-normal text-amber-800">{differences.join('·')} 다름</span>}</th>
        {displayedMetrics.map((metric) => <td key={metric.key} className="px-2 py-4 tabular-nums"><span className="font-medium">{percent(point.values[metric.key])}</span>{!isReference && <span className="mt-1 block text-xs text-ink-muted">{differences.length ? '평가 조건 달라 직접 비교 불가' : modelDifference(point, reference, metric.key)}</span>}</td>)}
        <td className="px-2 py-4 tabular-nums">{point.values.latency === null ? '미측정' : `${(point.values.latency / 1000).toLocaleString('ko-KR', { maximumFractionDigits: 2 })}초`}</td>
        <td className="px-2 py-4 text-xs">{date(point.measured_at)}{point.mode !== 'live' && <span className="mt-1 block text-ink-muted">{point.mode === 'judge' ? '판정 이어가기' : '후처리 복구'}</span>}</td>
        <td className="px-2 py-4"><Link to={runPath(point)} className="font-medium text-brand-primary underline underline-offset-4" aria-label={duplicateModel ? `${model} ${date(point.measured_at)} 평가 상세` : `${model} 최신 평가 상세`}>상세 보기</Link></td>
      </tr>})}</tbody>
    </table></div>
    <p className="mt-4 text-xs leading-5 text-ink-muted">각 모델의 평가 조건별 기간 내 최신 결과를 표시합니다. %p 차이는 평가 범위·사례·채점 버전과 프롬프트·모델 외 생성 설정·지표별 측정 사례까지 같을 때만 표시합니다. 조건이 다른 값은 직접적인 우열 비교에 사용하지 마세요. 모델별 측정 시각은 다를 수 있으며 자동 지표는 사람의 검토를 대신하지 않습니다.</p>
  </section>
}

function TrendChart({ points, displayedMetrics }: { points: PerformancePoint[]; displayedMetrics: MetricDefinition[] }) {
  const [key, setKey] = useState<Metric>('status')
  const activeKey = displayedMetrics.some((item) => item.key === key) ? key : 'status'
  const metric = metrics.find((item) => item.key === activeKey)!
  const measured = points.filter((point) => point.values[activeKey] !== null)
  const x = (index: number) => points.length === 1 ? 330 : 54 + (index / (points.length - 1)) * 566
  const y = (value: number) => 170 - value * 140
  return <section className={styles.card} aria-label="성능 변화 추이">
    <div className="flex flex-wrap items-start justify-between gap-4"><div><h2 className={styles.cardTitle}>성능 변화 추이</h2><p className={styles.cardDescription}>{metric.description}. 아래 실측 이력에서 개별 결과를 확인할 수 있습니다.</p></div><div role="group" aria-label="추이 지표" className="flex flex-wrap gap-1">{displayedMetrics.map((item) => <button key={item.key} aria-pressed={activeKey === item.key} onClick={() => setKey(item.key)} className={`min-h-10 rounded-lg px-3 text-xs font-medium focus-visible:outline-2 focus-visible:outline-brand-primary ${activeKey === item.key ? 'bg-brand-soft text-brand-primary' : 'bg-surface-muted text-ink-muted hover:text-ink'}`}>{item.label}</button>)}</div></div>
    {!measured.length ? <p className="py-10 text-center text-sm text-ink-muted">이 지표는 측정되지 않았습니다.</p> : <>
      <svg viewBox="0 0 650 215" className="mt-4 w-full" style={{ maxHeight: 280 }} role="img" aria-label={`${metric.label} 추이, ${points.length}회 중 ${measured.length}회 측정. 수치는 아래 실측 이력 표에서 확인할 수 있습니다.`}>
        {[0, .5, 1].map((value) => <g key={value}><line x1="54" x2="620" y1={y(value)} y2={y(value)} stroke="#dce5e0" strokeDasharray={value === 0 ? undefined : '4 4'} /><text x="43" y={y(value) + 4} textAnchor="end" className="text-[22px] sm:text-[11px]" fill="#5c6b63">{value * 100}%</text></g>)}
        {points.map((point, index) => {
          const value = point.values[activeKey], previous = points[index - 1]?.values[activeKey]
          if (value === null) return null
          const compatible = point.coverage[activeKey] !== null && point.coverage[activeKey] === points[index - 1]?.coverage[activeKey]
          return <g key={point.run_id}>{index > 0 && previous != null && compatible && <line x1={x(index - 1)} y1={y(previous)} x2={x(index)} y2={y(value)} stroke={metric.color} strokeWidth="2.5" />}<circle cx={x(index)} cy={y(value)} r="4.5" fill={metric.color} stroke="white" strokeWidth="2"><title>{date(point.measured_at)} · {percent(value)}</title></circle>{points.length <= 8 && <text x={x(index)} y={y(value) - 11} textAnchor="middle" className="text-[22px] sm:text-[11px]" fill={metric.color}>{percent(value)}</text>}</g>
        })}
        <text x={points.length === 1 ? 330 : 54} y="201" textAnchor={points.length === 1 ? 'middle' : 'start'} className="text-[22px] sm:text-[11px]" fill="#5c6b63">{chartDate(points[0].measured_at)}</text>{points.length > 1 && <text x="620" y="201" textAnchor="end" className="text-[22px] sm:text-[11px]" fill="#5c6b63">{chartDate(points.at(-1)!.measured_at)}</text>}
      </svg>
      <p className="text-xs leading-5 text-ink-muted">{measured.length < 2 ? '측정 1회만 있어 변화 추이를 판단할 수 없습니다.' : '가로축은 실행 순서이며 시간 간격은 동일하지 않습니다. 측정 사례가 달라지거나 값이 없는 구간은 연결하지 않습니다.'}</p>
    </>}
  </section>
}
