import { createRequestId } from './requestId'
import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { getProductionQuality, getProductionSample, OpsApiError, productionScopes, saveProductionRegressionCandidate, saveProductionReview } from '../../../data/ops/opsApi'
import type { ProductionQuality, ProductionReviewInput, ProductionSample, ProductionScope } from '../../../data/ops/opsApi'
import { resolveLangfuseUrl } from '../../../data/ops/langfuseUrl'
import { createSupportProgramClient } from '@govbiz/shared/data/api/supportProgramClient'
import { getCoreApiBaseUrl } from '../../../data/api/coreApiConfig'
import { catalogSourceLabels } from '../../../domain/entities/SupportProgramCatalog'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'
import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { MonitoringHelp } from './MonitoringHelp'

const field = 'min-h-11 w-full rounded-xl border border-line bg-white px-3 py-2 text-sm focus:outline-2 focus:outline-brand-primary'
// 공개 공고 조회 실패가 운영자 세션을 변경하지 않도록 기존 검증 계약과 별도의 fetch를 사용한다.
const publicProgramClient = createSupportProgramClient({ baseUrl: getCoreApiBaseUrl, credentials: 'include', fetch: (...args) => globalThis.fetch(...args) })
const date = (value: string) => new Date(value).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul' })
const dayMs = 86_400_000
const utcDay = (time: number) => new Date(time).toISOString().slice(0, 10)
const defaultPeriod = () => { const today = Date.parse(`${utcDay(Date.now())}T00:00:00Z`); return { from: utcDay(today - 13 * dayMs), to: utcDay(today) } }
const parseUtcDay = (value: string) => {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return NaN
  const time = Date.parse(`${value}T00:00:00Z`)
  return Number.isFinite(time) && utcDay(time) === value ? time : NaN
}
const validPeriod = (from: string, to: string) => {
  const start = parseUtcDay(from); const end = parseUtcDay(to)
  return Number.isFinite(start) && Number.isFinite(end) && end >= start && end - start < 31 * dayMs
}
const completedTime = (time: number) => new Intl.DateTimeFormat('ko-KR', {
  timeZone: 'Asia/Seoul', year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
}).format(time)
const verdict = (value: ProductionSample['review']) => value ? ({ acceptable: '적합', issue: '문제 있음', unassessable: '판단 보류' })[value.verdict] : '미검토'
const checkStatus = { pending: '구조 검사 대기', checked: '구조 검사 완료', error: '구조 검사 오류' }
const checkNotice = (sample: Pick<ProductionSample, 'checks_status' | 'check_codes'>) => sample.checks_status === 'checked'
  ? sample.check_codes.length ? '구조 검사 확인 필요' : null
  : checkStatus[sample.checks_status]
const checkLabels: Record<string, string> = {
  CONTEXT_NOT_CAPTURED: '검토할 입력·근거가 저장되지 않음',
  CONTEXT_TRUNCATED: '저장 용량 제한으로 입력·근거 일부 생략',
  OUTPUT_TRUNCATED: '저장 용량 제한으로 결과 일부 생략',
  CITATION_NOT_IN_CONTEXT: '저장된 근거에 없는 인용 포함',
  ANSWER_WITHOUT_CITATION: '답변에 근거 인용 없음',
  INSUFFICIENT_WITH_CITATION: '근거 부족 상태에 인용이 함께 저장됨',
}
const scopeLabels: Record<ProductionScope, string> = { 'support-program-evidence-answer': '상세 공고 근거 답변', 'assistant-agent': '통합 도우미', 'support-program-search': '공고 검색', 'application-document-generation': '신청 문서 생성', 'combination-review': '중복 검토' }
const scopeDescriptions: Record<ProductionScope, string> = {
  'support-program-evidence-answer': '답변에 전달된 근거를 보관합니다. 전체 공고·검색 후보를 모두 보관한 자료가 아니므로 검색 재현율을 판단할 수 없습니다.',
  'assistant-agent': '이 실행에 저장된 도우미 입력과 결과를 검토합니다. 전체 대화나 연결된 업무의 모든 상태를 재현한 자료가 아닙니다.',
  'support-program-search': '저장된 검색 조건과 반환 결과를 대조합니다. 전체 검색 대상과 정답 목록이 없으므로 검색 재현율을 판단할 수 없습니다.',
  'application-document-generation': '저장된 작성 요청·참조 자료와 생성 결과를 대조합니다. 저장되지 않은 첨부 원문이나 실제 제출 결과까지 확인할 수 없습니다.',
  'combination-review': '저장된 공고·신청 상황과 검토 결과를 대조합니다. 실제 중복 수혜 가능 여부에 대한 기관의 최종 판단을 대신하지 않습니다.',
}
const reviewDraft = (review: ProductionSample['review']) => ({ grounded: review?.grounded ?? 'unknown', relevant: review?.relevant ?? 'unknown', complete: review?.complete ?? 'unknown', note: review?.note ?? '', reference_answer: review?.reference_answer ?? '', expected_status: review?.expected_status ?? '', expected_citation_ids: review?.expected_citation_ids ?? [] })
type CandidateDraft = { reference_answer: string; expected_status: '' | 'ANSWERED' | 'INSUFFICIENT_EVIDENCE'; expected_citation_ids: string[] }
function candidateDraftFrom(sample: ProductionSample): CandidateDraft | null {
  const review = sample.review
  if (!sample.regression_supported || !review || review.verdict !== 'acceptable' || !('chunks' in sample.material)) return null
  if (review.reference_answer.trim() || review.expected_status || review.expected_citation_ids.length) {
    return { reference_answer: review.reference_answer, expected_status: review.expected_status ?? '', expected_citation_ids: [...review.expected_citation_ids] }
  }
  return { reference_answer: sample.material.answer, expected_status: sample.material.answer_status, expected_citation_ids: [...sample.material.citation_chunk_ids] }
}
const documentIdentity = (value: string) => {
  const match = /^([A-Z][A-Z0-9_]{0,63}):(.{1,255})$/u.exec(value)
  if (!match || match[2].trim() !== match[2] || /\p{C}/u.test(match[2])) return null
  return { sourceCode: match[1], sourceProgramId: match[2] }
}
const documentLabel = (value: string) => {
  if (!value) return ''
  const identity = documentIdentity(value)
  if (!identity) return `공고 식별자 ${value}`
  const source = (catalogSourceLabels as Record<string, string>)[identity.sourceCode] ?? `출처 ${identity.sourceCode}`
  return `${source} · 공고 번호 ${identity.sourceProgramId}`
}

export function ProductionQualityPage({ owner, onExpired }: { owner: string; onExpired: () => void }) {
  const [params, setParams] = useSearchParams()
  const rawPage = Number(params.get('page') ?? 1)
  const page = Number.isInteger(rawPage) && rawPage > 0 ? rawPage : 1
  const selected = params.get('sample') ?? ''
  const rawScope = params.get('scope') ?? ''
  const scope: ProductionScope | '' = productionScopes.find((value) => value === rawScope) ?? ''
  const [initialPeriod] = useState(defaultPeriod)
  const fromParam = params.get('from') ?? ''
  const toParam = params.get('to') ?? ''
  const appliedPeriod = validPeriod(fromParam, toParam) ? { from: fromParam, to: toParam } : initialPeriod
  const { from: appliedFrom, to: appliedTo } = appliedPeriod
  const [period, setPeriod] = useState(appliedPeriod)
  const [periodError, setPeriodError] = useState('')
  const [completedAt, setCompletedAt] = useState<number | null>(null)
  const updatePage = (nextPage: number, sample?: string) => setParams({ page: String(nextPage), ...(scope ? { scope } : {}), ...appliedPeriod, ...(sample ? { sample } : {}) })
  const [data, setData] = useState<ProductionQuality | null>(null)
  const [documentTitles, setDocumentTitles] = useState<Record<string, string>>({})
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const expiry = useRef(onExpired); expiry.current = onExpired
  useEffect(() => {
    const controller = new AbortController()
    setData(null); setError(''); setCompletedAt(null)
    getProductionQuality(page, controller.signal, scope, { from: appliedFrom, to: appliedTo }).then((value) => { if (!controller.signal.aborted) { setData(value); setCompletedAt(Date.now()) } }).catch((reason) => {
      if (controller.signal.aborted) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else setError(reason instanceof Error ? reason.message : '운영 표본을 불러오지 못했습니다.')
    })
    return () => controller.abort()
  }, [page, revision, scope, appliedFrom, appliedTo])
  useEffect(() => { setPeriod({ from: appliedFrom, to: appliedTo }); setPeriodError('') }, [appliedFrom, appliedTo])
  useEffect(() => {
    const controller = new AbortController()
    setDocumentTitles({})
    const ids = [...new Set((data?.results ?? []).map((sample) => sample.source_document_id))].filter((id) => {
      const identity = documentIdentity(id)
      return identity && Object.prototype.hasOwnProperty.call(catalogSourceLabels, identity.sourceCode)
    })
    let cursor = 0
    const load = async () => {
      while (!controller.signal.aborted && cursor < ids.length) {
        const id = ids[cursor++]
        const identity = documentIdentity(id)!
        try {
          const detail = await publicProgramClient.getDetail(identity, controller.signal)
          const title = detail?.title.trim()
          if (!controller.signal.aborted && title) setDocumentTitles((current) => ({ ...current, [id]: title }))
        } catch {
          // 현재 공고를 조회할 수 없어도 저장된 표본과 식별자는 그대로 보여준다.
        }
      }
    }
    void Promise.all(Array.from({ length: Math.min(4, ids.length) }, () => load()))
    return () => controller.abort()
  }, [data])
  return <>
    <WorkspacePageHeader title="운영 표본 품질" actions={<button className={styles.secondaryButton} onClick={() => setRevision((value) => value + 1)}>표본 목록 새로고침</button>} />
    <div className={styles.content}>
      <section className={styles.card} aria-label="운영 표본 수집 범위">
        <MonitoringHelp compact label="저장·검토 범위" title={<h2 className={styles.cardTitle}>저장·검토 범위 · {scope ? scopeLabels[scope] : '전체 기능'}</h2>}>
          <p>접수 상태는 Ops 서버 기준이며 서비스의 표본 수집 설정은 별도입니다. 조회 기간은 UTC 저장일 기준입니다. 현재 보존 중인 기록만 집계합니다. 수집에서 제외되거나 저장에 실패한 요청은 포함하지 않으므로 전체 요청 대비 수집률은 계산하지 않습니다. 이 화면의 조회·검토·후보 저장은 모델을 호출하지 않습니다.</p>
        </MonitoringHelp>
        <label htmlFor="production-quality-scope" className="sr-only">검토할 기능</label>
        <select id="production-quality-scope" className="min-h-11 max-w-full self-start rounded-xl border border-line bg-white px-3 text-sm text-ink focus-visible:outline-2 focus-visible:outline-brand-primary" value={scope} onChange={(event) => setParams({ page: '1', ...(event.target.value ? { scope: event.target.value } : {}), ...appliedPeriod })}><option value="">전체 기능</option>{productionScopes.map((value) => <option key={value} value={value}>{scopeLabels[value]}</option>)}</select>
        <form aria-label="운영 표본 조회 기간" className="flex flex-wrap items-end gap-3" onSubmit={(event) => {
          event.preventDefault()
          if (!validPeriod(period.from, period.to)) { setPeriodError('시작일과 종료일을 확인해 주세요. 최대 31일을 조회할 수 있습니다.'); return }
          setPeriodError('')
          if (period.from === appliedFrom && period.to === appliedTo && page === 1) setRevision((value) => value + 1)
          if (fromParam !== period.from || toParam !== period.to || page !== 1 || selected) setParams({ page: '1', ...(scope ? { scope } : {}), ...period })
        }}>
          <label className="grid gap-1 text-xs font-semibold text-ink-muted">시작일 (UTC)<input type="date" value={period.from} onChange={(event) => setPeriod((value) => ({ ...value, from: event.target.value }))} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink" /></label>
          <label className="grid gap-1 text-xs font-semibold text-ink-muted">종료일 (UTC)<input type="date" value={period.to} onChange={(event) => setPeriod((value) => ({ ...value, to: event.target.value }))} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink" /></label>
          <button type="submit" className={styles.secondaryButton}>기간 적용</button>
        </form>
        {completedAt !== null && <p className="m-0 text-xs text-ink-muted">조회 완료 {completedTime(completedAt)} (한국 시간)</p>}
        {periodError && <p role="alert" className="m-0 text-sm text-danger">{periodError}</p>}
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        {!data && !error && <p role="status">운영 표본을 불러오고 있습니다.</p>}
        {data && <>
          <p className="text-sm">Ops 표본 접수 {data.enabled ? '활성' : '비활성'} · 일별 저장 한도 {data.daily_limit.toLocaleString('ko-KR')}건 · 보존 기간 {data.retention_days}일</p>
          <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">{([['저장 표본', data.summary.stored], ['사람 검토', data.summary.reviewed], ['문제 있음', data.summary.issues], ['판단 보류', data.summary.unassessable]] as const).map(([label, count]) => <div key={label} className="rounded-lg bg-surface-muted p-3"><dt className="text-xs text-ink-muted">{label}</dt><dd className="mt-2 text-xl font-semibold">{count.toLocaleString('ko-KR')}건</dd></div>)}</dl>
        </>}
      </section>
      {data && <>
        <section className={styles.card} aria-label="일별 표본 검토">
          <MonitoringHelp compact label="일별 표본 검토 결과" title={<h2 className={styles.cardTitle}>일별 표본 검토 결과</h2>}>
            <p>각 날짜에 저장된 표본의 현재 검토 결과입니다. 검토 건수에는 판단 보류도 포함합니다. 질문·근거·검토 대상이 달라질 수 있어 날짜별 차이를 모델 변경 효과로 단정하지 않습니다.</p>
          </MonitoringHelp>
          {!data.days.length ? <p className="text-sm">아직 저장된 운영 표본이 없습니다.</p> : <div className="overflow-x-auto"><table className="w-full min-w-[550px] text-left text-sm"><thead><tr>{['저장일', '표본', '검토', '적합 / 검토', '문제 / 검토', '보류 / 검토'].map((label) => <th className="p-2" key={label} scope="col">{label}</th>)}</tr></thead><tbody>{data.days.map((day) => <tr key={day.date} className="border-t border-line"><th scope="row" className="p-2 font-normal">{day.date}</th><td className="p-2">{day.samples}건</td><td className="p-2">{day.reviewed}건</td>{[day.acceptable, day.issues, day.unassessable].map((count, index) => <td key={index} className="p-2">{day.reviewed ? `${count} / ${day.reviewed}건 (${Math.round(count / day.reviewed * 100)}%)` : '미검토'}</td>)}</tr>)}</tbody></table></div>}
        </section>
        <section className={styles.card} aria-label="운영 표본 목록">
          <h2 className={styles.cardTitle}>검토할 표본 · {data.count}건</h2>
          {!data.results.length ? <p className="text-sm">이 페이지에 표본이 없습니다.</p> : <ul className="divide-y divide-line">{data.results.map((sample) => <li key={sample.id} className="flex flex-wrap items-center justify-between gap-3 py-3"><div className="min-w-0 text-sm"><p className="font-semibold">{scopeLabels[sample.scope]}</p><p className="mt-1">{date(sample.captured_at)}</p>{documentTitles[sample.source_document_id] && <p className="mt-1 break-words"><span className="text-xs text-ink-muted">현재 공고명 </span><span className="font-semibold">{documentTitles[sample.source_document_id]}</span></p>}{sample.source_document_id && <p className="mt-1 break-all text-xs text-ink-muted">{documentLabel(sample.source_document_id)}</p>}<p className="mt-1 text-xs">{[checkNotice(sample), verdict(sample.review), sample.regression_candidate_id && '회귀 후보 저장됨'].filter(Boolean).join(' · ')}</p></div><button className={styles.secondaryButton} aria-label={`${sample.source_document_id} 표본 검토`} aria-pressed={selected === sample.id} onClick={() => updatePage(page, sample.id)}>표본 검토</button></li>)}</ul>}
          <nav aria-label="운영 표본 페이지" className="flex items-center justify-end gap-3 text-sm"><button className={styles.secondaryButton} disabled={page === 1} onClick={() => updatePage(page - 1)}>이전</button><span>{page}페이지</span><button className={styles.secondaryButton} disabled={!data.next} onClick={() => updatePage(page + 1)}>다음</button></nav>
        </section>
      </>}
      {selected && <SampleReview key={selected} id={selected} page={page} scope={scope} period={appliedPeriod} owner={owner} onExpired={onExpired} onChanged={() => setRevision((value) => value + 1)} />}
    </div>
  </>
}

function SampleReview({ id, page, scope, period, owner, onExpired, onChanged }: { id: string; page: number; scope: ProductionScope | ''; period: { from: string; to: string }; owner: string; onExpired: () => void; onChanged: () => void }) {
  const [data, setData] = useState<ProductionSample | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [revision, setRevision] = useState(0)
  const [busy, setBusy] = useState(false)
  const [conflict, setConflict] = useState(false)
  const [draft, setDraft] = useState({ grounded: 'unknown', relevant: 'unknown', complete: 'unknown', note: '', reference_answer: '', expected_status: '', expected_citation_ids: [] as string[] })
  const [candidateDraft, setCandidateDraft] = useState<CandidateDraft | null>(null)
  const candidateEdited = useRef(false)
  const pending = useRef<{ key: string; requestId: string } | null>(null)
  const inFlight = useRef(false)
  const mounted = useRef(false)
  const expiry = useRef(onExpired); expiry.current = onExpired
  const changed = useRef(onChanged); changed.current = onChanged
  useEffect(() => {
    mounted.current = true
    const controller = new AbortController()
    setData(null); setError(''); setNotice(''); setConflict(false); setCandidateDraft(null); candidateEdited.current = false; pending.current = null
    getProductionSample(id, controller.signal).then((value) => {
      if (controller.signal.aborted) return
      setData(value)
      setDraft(reviewDraft(value.review))
      setCandidateDraft(candidateDraftFrom(value))
    }).catch((reason) => {
      if (controller.signal.aborted) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else setError(reason instanceof Error ? reason.message : '표본 상세를 불러오지 못했습니다.')
    })
    return () => { mounted.current = false; controller.abort() }
  }, [id, revision])
  const perform = async (operation: 'review' | 'candidate') => {
    if (!data || inFlight.current || conflict || (operation !== 'review' && !data.regression_supported)) return
    if (operation === 'candidate' && data.review?.verdict === 'acceptable' && (!candidateDraft || !candidateDraft.expected_status)) return
    inFlight.current = true; setBusy(true); setError(''); setNotice('')
    try {
        const candidateReference = operation === 'candidate' && data.review?.verdict === 'acceptable' && candidateDraft && candidateDraft.expected_status
          ? { ...candidateDraft, reference_answer: candidateDraft.reference_answer.trim(), expected_status: candidateDraft.expected_status }
          : {}
        const payload = { version: data.review_version, material_sha256: data.material_sha256, ...(operation === 'review' ? { ...draft, note: draft.note.trim(), expected_status: draft.expected_status || null } : candidateReference) }
        const key = JSON.stringify({ operation, ...payload })
        if (pending.current?.key !== key) pending.current = { key, requestId: createRequestId() }
        const input = { ...payload, request_id: pending.current.requestId }
        const value = operation === 'review'
          ? await saveProductionReview(id, input as ProductionReviewInput, owner)
          : await saveProductionRegressionCandidate(id, { version: data.review_version, material_sha256: data.material_sha256, ...candidateReference, request_id: pending.current.requestId }, owner)
        if (!mounted.current) return
        setData(value); pending.current = null
        if (operation === 'review') {
          setDraft(reviewDraft(value.review))
          if (value.review?.verdict !== 'acceptable') { setCandidateDraft(null); candidateEdited.current = false }
          else if (!candidateEdited.current) setCandidateDraft(candidateDraftFrom(value))
        }
        setNotice(operation === 'review' ? '사람 검토를 저장했습니다.' : '회귀 후보 저장 완료')
        changed.current()
    } catch (reason) {
      if (!mounted.current) return
      if (reason instanceof OpsApiError && reason.status === 409) setConflict(true)
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) { setData(null); expiry.current() }
      else setError(reason instanceof Error ? reason.message : '표본 작업을 처리하지 못했습니다.')
    } finally { inFlight.current = false; if (mounted.current) setBusy(false) }
  }
  const allAccepted = [draft.grounded, draft.relevant, draft.complete].every((value) => value === 'yes')
  const noteRequired = !allAccepted
  const noteValid = !noteRequired || !!draft.note.trim()
  const acceptanceBlocked = !!data?.check_codes.length && allAccepted
  const traceUrl = data?.trace_url ? resolveLangfuseUrl(data.trace_url, window.location.hostname) : null
  const traceQuery = new URLSearchParams({ sample: id, page: String(page), ...(scope ? { scope } : {}), ...period })
  const review = data?.review
  const evidenceMaterial = data && 'chunks' in data.material ? data.material : null
  const unsaved = !!data && JSON.stringify(draft) !== JSON.stringify(reviewDraft(data.review))
  const candidateValues = review?.verdict === 'acceptable' ? candidateDraft : review
  const candidateChecksBlocked = review?.verdict === 'acceptable' && (data?.checks_status !== 'checked' || !!data.check_codes.length)
  const candidateReady = !candidateChecksBlocked && !!review && review.verdict !== 'unassessable' && !!candidateValues?.reference_answer.trim() && !!candidateValues.expected_status
    && (candidateValues.expected_status === 'ANSWERED' ? candidateValues.expected_citation_ids.length > 0 : candidateValues.expected_citation_ids.length === 0)
  return <section className={styles.card} aria-label="운영 표본 상세 검토">
    <div className="flex flex-wrap items-center justify-between gap-3"><div className="flex min-w-0 flex-wrap items-center gap-2"><h2 className={styles.cardTitle}>입력·결과 검토</h2>{notice === '사람 검토를 저장했습니다.' && !unsaved && <span role="status" className={workspaceTagClassName('ok')}>저장 완료</span>}{notice === '회귀 후보 저장 완료' && <span role="status" className={workspaceTagClassName('ok')}>회귀 후보 저장 완료</span>}</div><button className={styles.secondaryButton} disabled={busy} onClick={() => setRevision((value) => value + 1)}>입력 초기화하고 상세 새로고침</button></div>
    {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
    {conflict && <p className="text-sm text-amber-800">검토 기록이 변경되었습니다. 상세 새로고침 후 다시 검토하세요.</p>}
    {!data && !error && <p role="status">표본 상세를 불러오고 있습니다.</p>}
    {data && <>
      <p className="font-semibold text-brand-primary">{scopeLabels[data.scope]}</p>
      <p className="text-xs text-ink-muted">{date(data.captured_at)} · 수집 당시 설정 비율 {data.sample_rate_bps / 100}% · 배포 버전 {data.release ?? '미확인'}</p>
      {data.redacted && <p className="rounded-lg bg-amber-50 p-3 text-sm">개인정보·민감정보가 마스킹된 표본입니다.{data.checks_status === 'checked' && ' 문맥이 부족해 판단하기 어렵다면 ‘판단 불가’를 선택하세요.'}</p>}
      {data.checks_status === 'pending' && <p className="text-sm">{checkStatus.pending}</p>}
      {data.checks_status === 'error' && <div role="alert" className="rounded-lg bg-amber-50 p-3 text-sm"><p className="font-semibold">구조 검사 오류</p><p className="mt-2">구조 검사를 완료하지 못해 사람 검토를 저장할 수 없습니다.</p></div>}
      {data.checks_status === 'checked' && data.check_codes.length > 0 && <div className="rounded-lg bg-amber-50 p-3 text-sm"><p className="font-semibold">검토 시 확인할 제한</p><ul className="mt-2 list-disc space-y-1 pl-5">{data.check_codes.map((code) => <li key={code}>{checkLabels[code] ?? '확인되지 않은 검사 항목이 있습니다.'}</li>)}</ul><p className="mt-2">구조 오류나 저장 자료의 누락·잘림이 있어 적합으로 저장할 수 없습니다. 확인할 수 없는 기준은 ‘판단 불가’로 검토하세요.</p></div>}
      <section aria-label="연결된 AI 실행 추적" className="rounded-xl border border-line p-4">
        <h3 className="font-semibold">AI 실행 추적</h3>
        {data.trace_id ? <>
          <p className="mt-2 text-sm text-ink-muted">이 표본이 수집된 실행의 처리 단계와 오류를 확인합니다. 새 탭에서 열리므로 작성 중인 검토 내용이 유지됩니다.</p>
          <Link to={`/ops/traces/${encodeURIComponent(data.trace_id)}?${traceQuery}`} className={`${styles.secondaryButton} mt-3`} target="_blank" rel="noopener noreferrer">AI 실행 추적 확인 ↗</Link>
        </> : <p className="mt-2 text-sm text-ink-muted">이 표본에 연결된 실행 추적 ID가 없습니다. 추적이 수집되지 않았을 수 있습니다.</p>}
        {traceUrl && <p className="mt-3"><a href={traceUrl} className={styles.mutedLink} target="_blank" rel="noopener noreferrer">Langfuse 실행 추적 열기 ↗</a></p>}
      </section>
      <SampleMaterial sample={data} />
      {review && <p className="rounded-lg bg-brand-soft p-3 text-sm">최근 사람 검토: {verdict(review)} · {review.reviewer} · {date(review.created_at)}</p>}
      {data.review_history.length > 0 && <details className="rounded-xl border border-line p-4"><summary className="cursor-pointer text-sm font-semibold">사람 검토 이력 · {data.review_history.length}건</summary><ul className="divide-y divide-line">{data.review_history.map((entry) => <li key={entry.id} className="py-3 text-sm"><p className="font-semibold">{verdict(entry)} · {entry.reviewer} · {date(entry.created_at)}</p>{entry.note && <p className="mt-2 whitespace-pre-wrap break-words">{entry.note}</p>}<p className="mt-2 text-xs text-ink-muted">{data.review_criteria.map(({ key, label }) => `${label}: ${{ yes: '예', no: '아니오', unknown: '판단 불가' }[entry[key]]}`).join(' · ')}</p></li>)}</ul></details>}
      <form aria-label="운영 표본 사람 검토" onSubmit={(event) => { event.preventDefault(); if (noteValid && !acceptanceBlocked) void perform('review') }}>
        <fieldset disabled={busy || conflict || data.checks_status !== 'checked'} className="space-y-4 disabled:opacity-60"><legend className="mb-3 font-semibold">사람 검토</legend>
          <div className="grid gap-4 lg:grid-cols-3">{data.review_criteria.map((criterion) => <label key={criterion.key} className="text-sm">{criterion.label}<span className="mt-1 block text-xs text-ink-muted">{criterion.description}</span><select className={`${field} mt-2`} value={draft[criterion.key]} onChange={(event) => setDraft({ ...draft, [criterion.key]: event.target.value })}><option value="unknown">판단 불가</option><option value="yes">예</option><option value="no">아니오</option></select></label>)}</div>
          <label className="block text-sm">검토 근거 · {noteRequired ? '필수' : '선택'}<textarea className={`${field} mt-2`} required={noteRequired} maxLength={1000} rows={3} value={draft.note} onChange={(event) => setDraft({ ...draft, note: event.target.value })} /></label>
          {data.regression_supported && evidenceMaterial && review?.verdict !== 'acceptable' && <details className="rounded-xl border border-line p-4"><summary className="cursor-pointer text-sm font-semibold">회귀 후보용 정답 작성 · 선택</summary><p className="mt-2 text-xs leading-6 text-ink-muted">검토한 참조 답변과 기대 상태·인용을 직접 입력할 수 있습니다.</p><label className="mt-3 block text-sm">검토한 참조 답변<textarea className={`${field} mt-2`} rows={3} maxLength={2000} value={draft.reference_answer} onChange={(event) => setDraft({ ...draft, reference_answer: event.target.value })} /></label><label className="mt-3 block text-sm">기대 답변 상태<select className={`${field} mt-2`} value={draft.expected_status} onChange={(event) => setDraft({ ...draft, expected_status: event.target.value, expected_citation_ids: event.target.value === 'INSUFFICIENT_EVIDENCE' ? [] : draft.expected_citation_ids })}><option value="">선택하지 않음</option><option value="ANSWERED">답변 가능</option><option value="INSUFFICIENT_EVIDENCE">근거 부족</option></select></label><fieldset className="mt-3" disabled={draft.expected_status !== 'ANSWERED'}><legend className="text-sm">기대 인용 청크</legend>{evidenceMaterial.chunks.map((chunk) => <label key={chunk.id} className="mt-2 flex items-start gap-2 break-all text-xs"><input type="checkbox" checked={draft.expected_citation_ids.includes(chunk.id)} onChange={(event) => setDraft({ ...draft, expected_citation_ids: event.target.checked ? [...draft.expected_citation_ids, chunk.id] : draft.expected_citation_ids.filter((value) => value !== chunk.id) })} />{chunk.id}</label>)}</fieldset></details>}
          <button className={styles.primaryButton} type="submit" disabled={!noteValid || acceptanceBlocked}>{busy ? '처리 중…' : '사람 검토 저장'}</button>
        </fieldset>
      </form>
      {data.checks_status === 'pending' && <p className="text-sm text-amber-800">구조 검사가 완료된 뒤 사람 검토를 저장할 수 있습니다.</p>}
      {data.regression_supported ? <section aria-label="회귀 평가 후보" className="rounded-xl border border-line p-4">
        <h3 className="font-semibold">회귀 평가 후보</h3>
        <p className="mt-2 text-sm text-ink-muted">검토한 답변을 이후 평가에 활용할 후보로 보관합니다.</p>
        {review?.verdict === 'acceptable' && candidateDraft && evidenceMaterial && !data.regression_candidate_id && <fieldset disabled={busy || conflict} className="mt-3 grid gap-3 rounded-lg bg-surface-muted p-3 disabled:opacity-60">
          <legend className="px-1 text-sm font-semibold">회귀 기준 확인</legend>
          <label className="block text-sm">회귀 후보 참조 답변<textarea className={`${field} mt-2`} rows={3} maxLength={2000} value={candidateDraft.reference_answer} onChange={(event) => { candidateEdited.current = true; setCandidateDraft({ ...candidateDraft, reference_answer: event.target.value }) }} /></label>
          <label className="block text-sm">회귀 후보 기대 답변 상태<select className={`${field} mt-2`} value={candidateDraft.expected_status} onChange={(event) => { candidateEdited.current = true; setCandidateDraft({ ...candidateDraft, expected_status: event.target.value as CandidateDraft['expected_status'], expected_citation_ids: event.target.value === 'INSUFFICIENT_EVIDENCE' ? [] : candidateDraft.expected_citation_ids }) }}><option value="">선택하지 않음</option><option value="ANSWERED">답변 가능</option><option value="INSUFFICIENT_EVIDENCE">근거 부족</option></select></label>
          <fieldset disabled={candidateDraft.expected_status !== 'ANSWERED'}><legend className="text-sm">회귀 평가에 필요한 출처</legend>{evidenceMaterial.chunks.map((chunk) => <label key={chunk.id} className="mt-2 flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1 shrink-0" checked={candidateDraft.expected_citation_ids.includes(chunk.id)} onChange={(event) => { candidateEdited.current = true; setCandidateDraft({ ...candidateDraft, expected_citation_ids: event.target.checked ? [...candidateDraft.expected_citation_ids, chunk.id] : candidateDraft.expected_citation_ids.filter((value) => value !== chunk.id) }) }} /><span>공고 내용 {chunk.order + 1} · {chunk.text.slice(0, 100)}</span></label>)}</fieldset>
          {candidateEdited.current && <p className="text-xs text-ink-muted">수정한 회귀 기준은 후보를 저장하면 반영됩니다.</p>}
        </fieldset>}
        <div className="mt-3 rounded-lg bg-surface-muted p-3 text-sm leading-6">
          <h4 className="font-semibold">보관 안내</h4>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-ink-muted"><li>보존 기간이 지나면 후보가 삭제될 수 있어요.</li><li>저장 시점의 내용이며 이후 검토 변경은 반영되지 않아요.</li><li>평가 자료에 자동으로 추가되지 않아요.</li></ul>
        </div>
        {!data.regression_candidate_id && !review && <p className="mt-3 text-xs text-amber-800">사람 검토를 저장하면 회귀 후보를 준비할 수 있어요.</p>}
        {!data.regression_candidate_id && review?.verdict === 'unassessable' && <p className="mt-3 text-xs text-amber-800">판단 보류가 아닌 검토를 저장해야 해요.</p>}
        {!data.regression_candidate_id && review && review.verdict !== 'unassessable' && !candidateReady && !candidateChecksBlocked && !unsaved && <p className="mt-3 text-xs text-amber-800">참조 답변과 답변 상태, 필요한 출처를 확인해 주세요.</p>}
        {unsaved && <p className="mt-3 text-xs text-amber-800">변경한 검토 입력을 먼저 저장해야 회귀 후보를 만들 수 있습니다.</p>}
        {candidateChecksBlocked && !data.regression_candidate_id && <p className="mt-3 text-xs text-amber-800">구조 검사가 완료되고 확인할 문제가 없어야 적합 검토를 회귀 후보로 저장할 수 있습니다.</p>}
        <div className="mt-4 flex flex-wrap gap-3"><button className={styles.secondaryButton} disabled={busy || conflict || unsaved || !candidateReady || !!data.regression_candidate_id} onClick={() => void perform('candidate')}>회귀 후보 저장</button></div>
      </section> : <p className="rounded-xl bg-surface-muted p-4 text-sm">이 기능은 검토 결과를 저장할 수 있지만 회귀 평가 후보는 아직 지원하지 않습니다.</p>}
    </>}
  </section>
}

function SampleMaterial({ sample }: { sample: ProductionSample }) {
  const material = sample.material
  const evidence = 'chunks' in material
  const contextTruncated = !evidence && material.context_truncated
  const outputTruncated = !evidence && material.output_truncated
  const contexts = evidence ? material.chunks.map((chunk) => ({ id: chunk.id, label: `${chunk.order} · ${chunk.id}`, text: chunk.text })) : material.contexts
  const output = evidence ? material.answer : material.output
  const status = evidence ? material.answer_status === 'ANSWERED' ? '답변 완료' : '근거 부족' : ({ COMPLETED: '처리 완료', NO_RESULTS: '결과 없음', INSUFFICIENT_EVIDENCE: '근거 부족' })[material.output_status]
  return <>
    {(contextTruncated || outputTruncated) && <p className="rounded-lg bg-amber-50 p-3 text-sm" role="note">저장 용량 제한으로 {contextTruncated && outputTruncated ? '입력·근거와 결과의' : contextTruncated ? '입력·근거의' : '결과의'} 일부가 생략된 표본입니다. 생략된 내용은 누락 오류로 단정하지 마세요.{sample.checks_status === 'checked' && ' 저장 자료만으로 확인할 수 없다면 ‘판단 불가’를 선택하세요.'}</p>}
    <div className="grid gap-4 xl:grid-cols-2">
      <section aria-label="표본 입력과 결과" className="min-w-0 rounded-xl bg-surface-muted p-4">
        <h3 className="font-semibold">{evidence ? '질문' : '사용자 요청'}</h3><p className="mt-2 whitespace-pre-wrap break-words text-sm">{material.question}</p>
        <h3 className="mt-5 font-semibold">저장 {evidence ? '답변' : '결과'} · {status}</h3><p className="mt-2 whitespace-pre-wrap break-words text-sm">{output || '저장된 결과 텍스트 없음'}</p>
        {evidence && <p className="mt-3 break-all text-xs text-ink-muted">인용 청크: {material.citation_chunk_ids.join(', ') || '없음'}</p>}
      </section>
      <section aria-label="표본 입력 근거" className="min-w-0 rounded-xl border border-line p-4">
        <h3 className="font-semibold">{evidence ? '답변에 전달된 근거' : '검토에 사용할 입력·근거'}</h3><p className="mt-2 text-xs leading-6 text-ink-muted">{scopeDescriptions[sample.scope]}</p>
        {!contexts.length && <p className="mt-4 text-sm text-ink-muted">저장된 입력·근거가 없습니다. 결과의 정확성을 확인할 자료가 부족하면 ‘판단 불가’를 선택하세요.</p>}
        {contexts.map((context) => <div key={context.id} className="mt-4 border-t border-line pt-3"><p className="break-words text-sm font-semibold">{context.label}</p><p className="mt-2 whitespace-pre-wrap break-words text-sm">{context.text}</p></div>)}
      </section>
    </div>
  </>
}
