import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router'
import { getEvaluation, getEvaluationReview, OpsApiError } from '../../../data/ops/opsApi'
import type { EvaluationRun } from '../../../data/ops/opsApi'
import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { MonitoringHelp } from './MonitoringHelp'

type Comparison = Extract<NonNullable<EvaluationRun['comparison']>, { schema_version: 2 }>
type CaseMaterial = { id: string; question: string; document: string; expected: string; candidate: string | null; reference: string | null }
type Metric = { label: string; description: string; candidate: number | null; reference: number | null; comparisonUnavailable?: boolean; unit?: 'ms' | 'tokens' }
const percent = (value: number | null) => value === null ? '미측정' : `${Number((value * 100).toFixed(1))}%`
const statusLabel = (value: string) => ({ ANSWERED: '답변 제공', INSUFFICIENT_EVIDENCE: '근거 부족으로 답변 보류' })[value] ?? value
const fixedDescriptions = {
  statusAccuracy: ['답변 상태 일치율', '답변 제공·근거 부족 판단이 참조 조건과 일치한 비율입니다.'],
  referenceCitationRecall: ['답변 인용 재현율', '참조 조건에서 기대한 근거를 답변이 얼마나 인용했는지 나타냅니다.'],
  failureRate: ['실행 실패율', '평가 사례 중 실행 오류가 기록된 비율입니다. 낮을수록 실행 오류가 적습니다.'],
  missingRate: ['응답 누락률', '평가 사례 중 응답 기록이 없는 비율입니다.'],
  meanLatencyMs: ['평균 응답 시간', '저장된 응답 지연 시간의 평균입니다. 단위는 밀리초(ms)입니다.'],
  meanInputTokens: ['평균 입력 토큰', '기록된 입력 토큰 사용량의 평균입니다. 요금이 아닌 토큰 수입니다.'],
  meanOutputTokens: ['평균 출력 토큰', '기록된 출력 토큰 사용량의 평균입니다. 요금이 아닌 토큰 수입니다.'],
  semanticFaithfulness: ['답변의 근거 충실도', 'AI 평가자가 제공된 공고 내용과 답변의 일치 정도를 판단한 점수입니다. 자동 판정은 사실 정확성을 보장하지 않으며 사람이 답변과 근거를 검토해야 합니다.'],
  semanticAnswerRelevancy: ['질문 관련성', 'AI 평가자가 답변의 각 내용이 질문과 관련 있는지 판단한 점수입니다. 점수가 높아도 필요한 내용을 빠짐없이 답했거나 사실에 맞는다는 보장은 없습니다.'],
} as const

function metrics(comparison: Comparison): Metric[] {
  return comparison.metrics.filter((item) => !['failureRate', 'missingRate'].includes(item.key)
    && (!['semanticFaithfulness', 'semanticAnswerRelevancy'].includes(item.key) || item.candidate !== null || item.reference !== null)).map((item) => ({
    label: fixedDescriptions[item.key][0], description: fixedDescriptions[item.key][1],
    candidate: item.candidate, reference: item.reference,
    comparisonUnavailable: ['semanticFaithfulness', 'semanticAnswerRelevancy'].includes(item.key) && item.candidate !== null && item.reference !== null && item.delta === null,
    unit: item.key === 'meanLatencyMs' ? 'ms' : ['meanInputTokens', 'meanOutputTokens'].includes(item.key) ? 'tokens' : undefined,
  }))
}

type CaseChange = { id: string; index: number; change: 'improved' | 'worse' | 'same' | 'unavailable' }

function caseChanges(comparison: Comparison): Array<{ label: string; cases: CaseChange[] }> {
  const definitions = [
    { label: '답변 인용 재현율', key: 'citation_recall' as const },
    { label: '답변 상태 일치율', key: 'status_match' as const },
  ]
  return definitions.map(({ label, key }) => ({
    label,
    cases: comparison.case_ids.map((id, index) => {
      const item = comparison.cases.find((entry) => entry.case_id === id)
      const candidate = item?.candidate.outcome === 'success' ? item.candidate[key] : null
      const reference = item?.reference.outcome === 'success' ? item.reference[key] : null
      const change = candidate == null || reference == null ? 'unavailable'
        : Number(candidate) > Number(reference) ? 'improved'
          : Number(candidate) < Number(reference) ? 'worse' : 'same'
      return { id, index, change }
    }),
  }))
}

export function EvaluationReport({ onExpired }: { onExpired: () => void }) {
  const { runId = '' } = useParams()
  const [run, setRun] = useState<EvaluationRun | null>(null)
  const [material, setMaterial] = useState<CaseMaterial[] | null>(null)
  const [dataType, setDataType] = useState<string | undefined>()
  const [error, setError] = useState('')
  const [materialError, setMaterialError] = useState('')
  const [reload, setReload] = useState(0)
  const expiry = useRef(onExpired); expiry.current = onExpired
  useEffect(() => {
    const controller = new AbortController()
    setRun(null); setMaterial(null); setDataType(undefined); setError(''); setMaterialError('')
    const read = async () => {
      let loaded = false
      try {
        const result = await getEvaluation(runId, controller.signal)
        if (controller.signal.aborted) return
        setRun(result); loaded = true
        if (result.status !== 'COMPLETED' || result.comparison?.schema_version !== 2) return
        const review = await getEvaluationReview(runId, controller.signal)
        if (controller.signal.aborted) return
        if (!review.material) { setMaterialError(review.material_error || '저장된 질문·답변 자료가 없습니다.'); return }
        setDataType(review.material.data_type)
        setMaterial(review.material.cases.map((item) => ({ id: item.case_id, question: item.question, document: item.document_title,
          expected: item.expected_status, candidate: item.answer, reference: item.reference_answer })))
      } catch (reason) {
        if (controller.signal.aborted) return
        if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) { expiry.current(); return }
        const message = reason instanceof Error ? reason.message : '보고서를 불러오지 못했습니다.'
        if (loaded) setMaterialError(message)
        else setError(message)
      }
    }
    void read()
    return () => controller.abort()
  }, [runId, reload])
  const comparison = run?.status === 'COMPLETED' && run.comparison?.schema_version === 2 ? run.comparison : null
  const changes = comparison ? caseChanges(comparison) : []
  const detailPath = `/ops/evaluations/${runId}`
  return <>
    <WorkspacePageHeader title="평가 보고서" parent={{ to: detailPath, label: '평가 상세' }}
      actions={<button className={styles.secondaryButton} onClick={() => setReload((value) => value + 1)}>보고서 새로고침</button>} />
    <div className={styles.content}>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      {!run && !error && <p role="status">저장된 평가 결과를 불러오고 있습니다.</p>}
      {run && <>
        <section className={styles.card} aria-label="평가 대상">
          <p className="text-xs font-bold text-brand-primary">저장 결과 조회 · 새 모델 호출 없음</p>
          <h2 className="text-xl font-bold break-words">{run.dataset_label}</h2>
          <p className="text-sm leading-6">{comparison ? '고정된 근거를 제공했을 때의 답변 평가입니다. 검색·임베딩 성능은 이 보고서에 포함되지 않습니다.' : '저장된 평가 실행의 보고서입니다.'}</p>
          <p className="text-sm text-ink-muted">평가 사례 {comparison ? `${comparison.case_ids.length}건 · ${comparison.case_ids.join(', ')}` : '확인 불가'} · 실행 상태 {run.status_label}</p>
          <p className="text-xs text-ink-muted">완료 시각 {run.finished_at ? new Date(run.finished_at).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul' }) + ' (서울)' : '기록 없음'} · 원문 자료 {dataType === 'official-html-snapshot' ? '공식 공고 HTML 스냅샷' : dataType === 'synthetic' ? '합성 자료' : dataType === 'official-body' ? '공식 공고 본문 · AI 문항 생성 및 검증' : dataType === 'official-excerpts' ? '공식 공고 본문 발췌' : dataType === 'admin-provided' ? '관리자 입력 자료' : materialError || !comparison ? '확인 불가' : material ? '유형 미기록' : '확인 중'}</p>
          <p className="text-xs break-all text-ink-muted">실행 ID: {run.id}</p>
        </section>
        {comparison ? <>
          <section aria-label="지표 해설" className={styles.card}>
            <h2 className={styles.cardTitle}>지표 한눈에 보기</h2>
            {comparison.comparison === 'self-replay' && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">동일한 저장 기록끼리의 재현 확인입니다. 모델 개선 전후의 비교가 아닙니다.</p>}
            <p className="text-sm text-ink-muted">후보와 비교 대상을 나란히 표시합니다. 사례 변화는 같은 질문에서 양쪽 모두 측정된 점수만 비교하며, 점수가 높아지면 개선·낮아지면 악화로 표시합니다. 미측정은 0점이 아닙니다. 사례 번호를 눌러 질문과 답변을 확인하세요.</p>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {metrics(comparison).map((item) => <MetricCard key={item.label} metric={item} changes={changes.find((value) => value.label === item.label)?.cases} />)}
              {changes.filter((item) => !metrics(comparison).some((metric) => metric.label === item.label)).map((item) => <div key={item.label} className="min-w-0 rounded-xl border border-line p-4"><h3 className="font-bold">{item.label}</h3><CaseChangeCard label={item.label} cases={item.cases} /></div>)}
            </div>
            <p className="text-xs text-ink-muted">이 형식의 기록에는 지표별 측정 건수가 없습니다. 전체 사례 수를 모든 지표의 표본 수로 해석하지 마세요.</p>
            <p className="text-xs text-ink-muted">점수 변화는 답변의 사실성이나 품질 합격을 뜻하지 않습니다. 사람 검토는 평가 상세에서 별도로 확인하세요.</p>
          </section>
          <section aria-label="비교 데이터 안내" className={styles.card}>
            <h2 className={styles.cardTitle}>무엇을 비교하나요?</h2>
            <p className="text-sm">후보(Current)는 이번에 확인할 답변 기록, 비교 대상(Reference)은 함께 선택한 기록입니다. 비교 대상이라는 이유만으로 사람이 승인한 정답이나 운영 기준이 되지는 않습니다.</p>
            <div className="grid gap-3 md:grid-cols-2">
              {(['candidate', 'reference'] as const).map((side) => {
                const fixed = side === 'candidate' ? comparison.candidate_execution : comparison.reference_execution
                return <div key={side} className={`rounded-xl border p-4 ${side === 'candidate' ? 'border-brand-primary/20 bg-brand-soft' : 'border-line bg-surface-muted'}`}>
                  <h3 className="text-sm font-bold">{side === 'candidate' ? '후보 · Current' : '비교 대상 · Reference'}</h3>
                  <p className="mt-2 text-sm break-words">{side === 'candidate' ? run.candidate_label : run.reference_label}</p>
                  <p className="mt-3 text-sm">답변 모델: {fixed.model ?? '기록 없음'}</p>
                  {fixed?.started_at && <p className="text-xs text-ink-muted">응답 생성: {new Date(fixed.started_at).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul' })} (서울)</p>}
                </div>
              })}
            </div>
          </section>
          <section aria-label="평가 질문과 답변" className={styles.card}>
            <h2 className={styles.cardTitle}>어떤 질문으로 평가했나요?</h2>
            <p className="text-sm text-ink-muted">사례를 펼치면 저장된 답변을 볼 수 있습니다. 참조 조건과의 일치가 사실성에 대한 사람의 승인을 뜻하지는 않습니다.</p>
            {materialError && <p role="alert" className="text-sm text-red-700">질문·답변 조회 실패: {materialError} 위 지표는 별도로 조회된 기록입니다. 보고서 새로고침으로 다시 확인할 수 있습니다.</p>}
            {!material && !materialError && <p role="status">질문·답변을 불러오고 있습니다.</p>}
            {comparison.case_ids.map((id, index) => {
              const source = material?.find((item) => item.id === id)
              const fixed = comparison.cases.find((item) => item.case_id === id)
              return <details key={id} id={`evaluation-case-${index}`} className="rounded-xl border border-line p-4">
                <summary className="cursor-pointer text-sm font-semibold leading-6"><span className="mr-2 text-brand-primary">{id}</span>{source?.question ?? '질문 자료 확인 필요'}</summary>
                <div className="mt-3 space-y-3 text-sm leading-6">
                  {source && <p className="text-ink-muted">공고: {source.document} · 예상 판단: {statusLabel(source.expected)}</p>}
                  {fixed && ([['후보', fixed.candidate], ['비교 대상', fixed.reference]] as const).map(([label, item]) => <p key={label}>{label} 실행: {({ success: '응답 기록 있음', error: '실행 오류', missing: '응답 누락' })[item.outcome]} · 상태 일치 {percent(item.status_match)} · 인용 재현율 {percent(item.citation_recall)}</p>)}
                  {fixed && (fixed.candidate.semantic_faithfulness != null || fixed.reference.semantic_faithfulness != null) && <p>답변의 근거 충실도 (AI 판정): 후보 {percent(fixed.candidate.semantic_faithfulness ?? null)} · 비교 대상 {percent(fixed.reference.semantic_faithfulness ?? null)}</p>}
                  {fixed?.candidate.outcome === 'success' && fixed.candidate.semantic_faithfulness != null && !!fixed.candidate.semantic_faithfulness_reasons?.length && <div><h3 className="font-semibold">후보 답변의 AI 판정 이유</h3><ul className="list-disc space-y-1 pl-5">{fixed.candidate.semantic_faithfulness_reasons.map((reason, reasonIndex) => <li key={`${reasonIndex}:${reason}`} className="whitespace-pre-wrap break-words">{reason}</li>)}</ul></div>}
                  {fixed && (fixed.candidate.semantic_answer_relevancy != null || fixed.reference.semantic_answer_relevancy != null) && <p>질문 관련성 (AI 판정): 후보 {percent(fixed.candidate.semantic_answer_relevancy ?? null)} · 비교 대상 {percent(fixed.reference.semantic_answer_relevancy ?? null)}</p>}
                  {fixed?.candidate.outcome === 'success' && fixed.candidate.semantic_answer_relevancy != null && !!fixed.candidate.semantic_answer_relevancy_reasons?.length && <div><h3 className="font-semibold">질문 관련성 판정 이유</h3><ul className="list-disc space-y-1 pl-5">{fixed.candidate.semantic_answer_relevancy_reasons.map((reason, reasonIndex) => <li key={`${reasonIndex}:${reason}`} className="whitespace-pre-wrap break-words">{reason}</li>)}</ul></div>}
                  {source && <div className="grid gap-3 xl:grid-cols-2">{([['후보 답변', source.candidate], ['비교 대상 답변', source.reference]] as const).map(([label, answer]) => <div key={label} className="rounded-lg bg-surface-muted p-3"><h3 className="mb-2 font-bold">{label}</h3><p className="whitespace-pre-wrap break-words">{answer || '저장된 답변 없음'}</p></div>)}</div>}
                </div>
              </details>
            })}
            <Link className={styles.quietLink} to={detailPath}>평가 상세에서 원문·검토 상태 확인 →</Link>
          </section>
        </> : <p role="status">{run.status !== 'COMPLETED' ? '아직 완료된 평가 보고서가 없습니다.' : '이 실행에는 지표 해설에 필요한 비교 기록이 없습니다. 평가 상세에서 결과를 확인해 주세요.'}</p>}
      </>}
    </div>
  </>
}

function MetricCard({ metric, changes }: { metric: Metric; changes?: CaseChange[] }) {
  const format = (value: number | null) => value === null ? '미측정' : metric.unit ? `${value.toLocaleString('ko-KR', { maximumFractionDigits: 1 })} ${metric.unit === 'tokens' ? '토큰' : 'ms'}` : percent(value)
  return <article aria-label={metric.label} className="min-w-0 rounded-xl border border-line p-4">
    <MonitoringHelp label={metric.label} title={<h3 className="font-bold">{metric.label}</h3>}><p>{metric.description}</p></MonitoringHelp>
    <div className="mt-3 grid grid-cols-2 gap-2">
      {([['후보', metric.candidate], ['비교 대상', metric.reference]] as const).map(([label, value]) => <div key={label} className="min-w-0 rounded-lg bg-surface-muted p-2">
        <span className="text-xs font-semibold text-ink-muted">{label}</span><p className="mt-1 break-words text-xl font-bold tabular-nums">{format(value)}</p>
      </div>)}
    </div>
    {metric.comparisonUnavailable && <p className="mt-2 text-xs text-ink-muted">측정 사례 또는 AI 판정 설정이 달라 두 점수를 직접 비교할 수 없습니다.</p>}
    {changes && <CaseChangeCard label={metric.label} cases={changes} />}
  </article>
}

function CaseChangeCard({ label, cases }: { label: string; cases: CaseChange[] }) {
  return <article aria-label={`${label} 사례별 변화`} className="mt-3 border-t border-line pt-2">
    <h4 className="text-xs font-semibold text-ink-muted">같은 질문의 점수 변화</h4>
    <div className="mt-1 grid grid-cols-2 gap-x-3 gap-y-1">
      {([['improved', '개선'], ['worse', '악화'], ['same', '동일'], ['unavailable', '비교 불가']] as const).map(([key, title]) => {
        const items = cases.filter((item) => item.change === key)
        return <div key={key} className="min-w-0 break-words text-xs leading-5"><span className="font-semibold">{title} {items.length}건</span>{items.length > 0 && <> · {items.map((item, index) => <span key={item.id}>{index > 0 && ', '}<a className={styles.quietLink} href={`#evaluation-case-${item.index}`} onClick={() => {
          const details = document.getElementById(`evaluation-case-${item.index}`)
          if (details instanceof HTMLDetailsElement) details.open = true
        }}>{item.id}</a></span>)}</>}</div>
      })}
    </div>
  </article>
}
