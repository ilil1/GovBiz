import { useEffect, useId, useRef, useState, type MouseEvent } from 'react'
import { Link, useNavigate } from 'react-router'
import { browseSupportProgramsApi, getSupportProgramSourceDocumentApi, SupportProgramSourceDocumentError } from '../../../data/api/supportProgramCatalogApi'
import { isOfficialSupportProgramSourceUrl } from '../../../data/models/SupportProgramDto'
import { defaultProgramSelectionFilters } from '../../shared/support-program/catalogSearchParams'
import { archiveManagedDataset, createManagedDataset, getDatasetRegressionCandidates, getManagedDataset, getManagedDatasets, importDatasetRegressionCandidate, OpsApiError, publishManagedDataset, saveManagedDataset, type DatasetRegressionCandidate, type ManagedDataset, type ManagedDatasetContent } from '../../../data/ops/opsApi'
import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'
import { documentLabel, useDocumentTitles } from './useDocumentTitles'
import { createRequestId } from './requestId'

const field = 'min-h-11 w-full min-w-0 rounded-xl border border-line bg-white px-3 py-2 text-sm font-normal focus:outline-2 focus:outline-brand-primary'
const requiredBadge = 'inline-flex rounded-md bg-brand-soft px-2 py-0.5 text-xs font-bold text-brand-primary'
const disabledRequiredBadge = 'inline-flex rounded-md bg-surface-muted px-2 py-0.5 text-xs font-semibold text-ink-muted'
const inputLabel = 'grid gap-2 text-sm font-bold text-ink sm:text-base'
const freshCase = (id: string, documentId: string): ManagedDatasetContent['cases'][number] => ({ id, document_id: documentId, question: '', expected_status: 'ANSWERED', expected_citation_orders: [], reference_facts: [], forbidden_claims: [], answer: null })
const emptyContent = (): ManagedDatasetContent => ({ title: '', description: '', documents: [{ id: 'doc-1', title: '', source_url: '', chunks: [''] }], cases: [freshCase('Q01', 'doc-1')] })
const lines = (value: string) => value.split('\n')
const changed = (a: ManagedDatasetContent, b: ManagedDatasetContent) => JSON.stringify(a) !== JSON.stringify(b)
const toggle = (values: number[], order: number, checked: boolean) => checked ? [...new Set([...values, order])].sort((a, b) => a - b) : values.filter((value) => value !== order)
const nextId = (prefix: string, ids: string[], padded = false) => { let n = 1; while (ids.includes(`${prefix}${padded ? String(n).padStart(2, '0') : n}`)) n += 1; return `${prefix}${padded ? String(n).padStart(2, '0') : n}` }
const date = (value: string) => new Date(value).toLocaleString('ko-KR')
const textAction = 'inline-flex min-h-11 items-center text-sm font-medium text-ink-muted underline underline-offset-4 hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary disabled:cursor-not-allowed disabled:opacity-50'
type Operation = { kind: 'save' | 'publish' | 'archive'; request_id: string; expected_version: number; content: ManagedDatasetContent; archived: boolean }
type Step = 0 | 1 | 2

function RegressionCandidates({ owner, onExpired, onImported, onCreate, createDisabled, onBlockedChange }: { owner: string; onExpired: () => void; onImported: (dataset: ManagedDataset, alreadyImported: boolean) => void; onCreate: () => void; createDisabled: boolean; onBlockedChange: (blocked: boolean) => void }) {
  const panelId = useId()
  const [opened, setOpened] = useState(false)
  const [page, setPage] = useState(1)
  const [retry, setRetry] = useState(0)
  const [result, setResult] = useState<{ results: DatasetRegressionCandidate[]; page: number; has_next: boolean } | null>(null)
  const documentTitles = useDocumentTitles(opened ? result?.results : undefined)
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [pendingId, setPendingId] = useState<string | null>(null)
  const [editedAnswers, setEditedAnswers] = useState<Record<string, string>>({})
  const pending = useRef<{ id: string; requestId: string; referenceAnswer?: string } | null>(null)
  const active = useRef(false)
  const mounted = useRef(true)
  const expiry = useRef(onExpired); expiry.current = onExpired
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => { onBlockedChange(busy || !!pendingId) }, [busy, pendingId, onBlockedChange])
  useEffect(() => {
    if (!opened) return
    const controller = new AbortController()
    setLoading(true); setResult(null); setError('')
    getDatasetRegressionCandidates(page, controller.signal).then((value) => {
      if (!controller.signal.aborted) setResult(value)
    }).catch((reason) => {
      if (controller.signal.aborted) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else setError(reason instanceof Error ? reason.message : '회귀 후보를 불러오지 못했습니다.')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [opened, page, retry])
  const openDraft = async (candidate: DatasetRegressionCandidate) => {
    if (active.current || (pending.current && pending.current.id !== candidate.id)) return
    let requestId = pending.current?.requestId
    let referenceAnswer = pending.current?.referenceAnswer
    if (!candidate.imported_dataset_id && Array.from(candidate.reference_answer).length > 1200 && !pending.current) {
      referenceAnswer = editedAnswers[candidate.id] ?? candidate.reference_answer
      if (!referenceAnswer.trim() || Array.from(referenceAnswer).length > 1200) { setError('비교 답변을 1,200자 이내로 수정해 주세요.'); return }
    }
    if (!candidate.imported_dataset_id && !requestId) {
      try { requestId = createRequestId() } catch (reason) { setError(reason instanceof Error ? reason.message : '요청 ID를 만들지 못했습니다.'); return }
      pending.current = { id: candidate.id, requestId, referenceAnswer }; setPendingId(candidate.id)
    }
    active.current = true; setBusy(true); setError('')
    try {
      const dataset = candidate.imported_dataset_id
        ? await getManagedDataset(candidate.imported_dataset_id)
        : await importDatasetRegressionCandidate(candidate.id, requestId!, owner, referenceAnswer)
      pending.current = null
      if (mounted.current) { setPendingId(null); onImported(dataset, !!candidate.imported_dataset_id) }
    } catch (reason) {
      if (!mounted.current) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else {
        if (reason instanceof OpsApiError && [400, 404, 409].includes(reason.status)) { pending.current = null; setPendingId(null) }
        setError(reason instanceof Error ? reason.message : '후보를 가져오지 못했습니다. 다시 시도해 주세요.')
      }
    } finally { active.current = false; if (mounted.current) setBusy(false) }
  }
  return <div className="grid gap-4">
    <div className="flex flex-wrap items-center gap-3">
      <button type="button" className={styles.primaryButton} disabled={createDisabled || busy || !!pendingId} onClick={onCreate}>새 평가 자료 만들기</button>
      <button type="button" className={styles.secondaryButton} aria-expanded={opened} aria-controls={panelId} disabled={busy || !!pendingId} onClick={() => setOpened((value) => !value)}>운영 회귀 후보에서 가져오기</button>
    </div>
    {busy && <p role="status" className="text-sm text-ink-muted">가져오기가 끝날 때까지 다른 작업을 선택할 수 없습니다.</p>}
    {pendingId && !busy && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">가져오기 결과가 확인되지 않았습니다. 가져오기 결과를 확인할 때까지 다른 작업을 선택할 수 없습니다. 같은 후보의 ‘가져오기 다시 확인’을 눌러 주세요.</p>}
    <div id={panelId} hidden={!opened} className="grid gap-3 border-t border-line pt-4 text-sm">
        <p className="leading-6 text-ink-muted">운영 질문과 답변을 검토하고 평가 자료 초안으로 가져옵니다. 등록하기 전에 개인정보가 남아 있는지 확인해 주세요.</p>
        {loading && <p role="status">회귀 후보를 불러오고 있습니다.</p>}
        {error && <div role="alert" className="grid gap-2 rounded-lg bg-red-50 p-3 text-red-700"><p>{error}</p>{!pendingId && <button type="button" className={`${styles.secondaryButton} justify-self-start`} disabled={busy} onClick={() => setRetry((value) => value + 1)}>목록 다시 불러오기</button>}</div>}
        {result && !result.results.length && <p className="text-ink-muted">저장된 회귀 후보가 없습니다.</p>}
        {result && result.results.length > 0 && <ul aria-label="운영 회귀 후보 목록" className="grid min-w-0 gap-2">{result.results.map((candidate) => {
          const source = candidate.source_document_id
          const title = source && documentTitles[source]
          return <li key={candidate.id} className="min-w-0 rounded-xl border border-line p-3">
            <details className="group" open={pendingId === candidate.id ? true : undefined}>
              <summary aria-disabled={busy || !!pendingId} onClick={(event) => { if (busy || pendingId) event.preventDefault() }}
                className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2 rounded-md focus-visible:outline-2 focus-visible:outline-brand-primary aria-disabled:cursor-not-allowed [&::-webkit-details-marker]:hidden">
                <span className="grid min-w-0 flex-1 basis-64 gap-1 [overflow-wrap:anywhere]">
                  <span className="text-base font-semibold text-brand-primary underline underline-offset-2">{title || (source && documentLabel(source)) || '공고 정보 없음'}</span>
                  <span className="whitespace-pre-wrap font-medium">{candidate.question || '질문 내용 없음'}</span>
                  <span className="text-xs leading-5 text-ink-muted">
                    {title && source && <>{documentLabel(source)} · </>}{candidate.expected_status === 'ANSWERED' ? '답변 가능' : '근거 부족'} · 공고 내용 {candidate.chunks.length}개 · 선택한 출처 {candidate.expected_citation_ids.length}개
                  </span>
                  <span className="text-xs leading-5 text-ink-muted">수집 {date(candidate.captured_at)} · 보존 기한 {date(candidate.expires_at)}</span>
                </span>
                <span className="flex items-center gap-3">
                  <span className={workspaceTagClassName(candidate.imported_dataset_id ? 'ok' : 'info')}>{candidate.imported_dataset_id ? '가져옴' : pendingId === candidate.id ? (busy ? '가져오는 중' : '결과 확인 필요') : '가져오기 전'}</span>
                  <svg aria-hidden="true" viewBox="0 0 20 20" className="size-5 text-ink-muted group-open:rotate-180" fill="none" stroke="currentColor" strokeWidth="1.6"><path d="m5 8 5 5 5-5" /></svg>
                </span>
              </summary>
              <div className="mt-3 grid min-w-0 gap-3 border-t border-line pt-3">
                <div><h3 className="font-semibold">검토한 비교 답변</h3><p className="mt-1 whitespace-pre-wrap break-words">{candidate.reference_answer}</p></div>
                {!candidate.imported_dataset_id && Array.from(candidate.reference_answer).length > 1200 && <label className="grid gap-2 font-semibold">평가 자료에 사용할 비교 답변 · 1,200자 이내<textarea className={field} rows={5} disabled={busy || !!pendingId} value={editedAnswers[candidate.id] ?? candidate.reference_answer} onChange={(event) => setEditedAnswers((values) => ({ ...values, [candidate.id]: event.target.value }))} /><span className="text-xs font-normal text-ink-muted">원래 답변이 길어 평가 자료에 맞게 직접 수정해 주세요. {Array.from(editedAnswers[candidate.id] ?? candidate.reference_answer).length} / 1,200자</span></label>}
                <div><h3 className="font-semibold">공고 내용과 선택한 출처</h3><ul className="mt-2 grid gap-2">{candidate.chunks.map((chunk, index) => <li key={chunk.id} className="rounded-lg bg-surface-muted p-3"><p className="font-semibold">공고 내용 {index + 1}{candidate.expected_citation_ids.includes(chunk.id) ? ' · 선택한 출처' : ''}</p><p className="mt-1 whitespace-pre-wrap break-words">{chunk.text}</p></li>)}</ul></div>
                <button type="button" className={`${styles.secondaryButton} justify-self-start`} disabled={busy || (!!pendingId && pendingId !== candidate.id)} onClick={() => void openDraft(candidate)}>{candidate.imported_dataset_id ? '가져온 평가 자료 열기' : pendingId === candidate.id ? '가져오기 다시 확인' : '평가 자료 초안으로 가져오기'}</button>
              </div>
            </details>
          </li>
        })}</ul>}
        {result && <div className="flex flex-wrap items-center gap-2"><button type="button" className={styles.secondaryButton} disabled={busy || !!pendingId || page <= 1} onClick={() => setPage((value) => value - 1)}>이전 후보</button><span>{page} 페이지</span><button type="button" className={styles.secondaryButton} disabled={busy || !!pendingId || !result.has_next} onClick={() => setPage((value) => value + 1)}>다음 후보</button></div>}
    </div>
  </div>
}


type CatalogProgram = Awaited<ReturnType<typeof browseSupportProgramsApi>>['programs'][number]
type CatalogResult = Awaited<ReturnType<typeof browseSupportProgramsApi>>

/** 공식 본문을 가져오고 기존 공고의 교체 여부를 확인합니다. */
function CatalogPicker({ index, editable, requiresConfirmation, targetSnapshot, onPick }: {
  index: number
  editable: boolean
  requiresConfirmation: boolean
  targetSnapshot: string
  onPick: (program: CatalogProgram, chunks: string[], snapshot: string) => void
}) {
  const [opened, setOpened] = useState(false)
  const [keyword, setKeyword] = useState('')
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(1)
  const [retry, setRetry] = useState(0)
  const [result, setResult] = useState<CatalogResult | null>(null)
  const [state, setState] = useState<'idle' | 'loading' | 'retrying' | 'ready' | 'error'>('idle')
  const [message, setMessage] = useState('')
  const [selectedUrl, setSelectedUrl] = useState('')
  const [importing, setImporting] = useState(false)
  const [importError, setImportError] = useState('')
  const [retryProgram, setRetryProgram] = useState<CatalogProgram | null>(null)
  const [pendingProgram, setPendingProgram] = useState<CatalogProgram | null>(null)
  const importRequest = useRef<AbortController | null>(null)
  const importSnapshot = useRef('')
  const targetSnapshotRef = useRef(targetSnapshot)
  targetSnapshotRef.current = targetSnapshot
  const editableRef = useRef(editable)
  editableRef.current = editable
  const summaryRef = useRef<HTMLElement>(null)

  useEffect(() => () => { importRequest.current?.abort() }, [])
  useEffect(() => {
    if ((!editable || targetSnapshot !== importSnapshot.current) && importRequest.current) {
      importRequest.current.abort(); importRequest.current = null; setImporting(false)
      setImportError('입력 내용이 변경되어 공고를 가져오지 않았습니다.')
    }
  }, [editable, targetSnapshot])

  useEffect(() => {
    if (!opened) return
    const controller = new AbortController()
    setState('loading')
    setResult(null)
    let timer: ReturnType<typeof setTimeout> | undefined
    const load = (attempt: number) => {
      browseSupportProgramsApi({ ...defaultProgramSelectionFilters, keyword: query, page }, controller.signal)
        .then((data) => { if (!controller.signal.aborted) { setResult(data); setState('ready') } })
        .catch(() => {
          if (controller.signal.aborted) return
          if (attempt < 2) {
            setState('retrying')
            timer = setTimeout(() => load(attempt + 1), attempt === 0 ? 2000 : 8000)
          }
          else setState('error')
        })
    }
    load(0)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [opened, query, page, retry])

  const search = () => { setPage(1); setQuery(keyword.trim()); setRetry((value) => value + 1); setMessage('') }
  const importProgram = async (program: CatalogProgram) => {
    if (!editableRef.current || importRequest.current) return
    setPendingProgram(null)
    setImportError(''); setRetryProgram(program)
    if (!['BIZINFO', 'KSTARTUP'].includes(program.sourceCode)) { setImportError('이 제공처는 공고 본문을 자동으로 가져올 수 없습니다. 공식 공고를 확인하고 직접 입력해 주세요.'); return }
    if (program.title.length > 300 || program.sourceUrl.length > 2000 || !isOfficialSupportProgramSourceUrl(program.sourceCode, program.sourceUrl)) { setImportError('공고 제목이나 주소를 확인할 수 없습니다. 공식 공고를 확인하고 직접 입력해 주세요.'); return }
    const controller = new AbortController()
    const snapshot = targetSnapshotRef.current
    importSnapshot.current = snapshot
    importRequest.current = controller; setImporting(true)
    try {
      const content = await getSupportProgramSourceDocumentApi(program.sourceCode, program.id, controller.signal)
      if (controller.signal.aborted) return
      if (!editableRef.current || targetSnapshotRef.current !== snapshot) { setImportError('입력 내용이 변경되어 공고를 가져오지 않았습니다.'); return }
      const period = program.applicationPeriod.trim()
      const periodText = period && !/^(미정|정보 없음|확인 불가|공고 원문 확인)$/.test(period) && !content.includes(period) ? `신청 기간: ${period}\n\n` : ''
      const chunks = splitImportedContent(`${periodText}${content}`)
      if (!chunks) { setImportError('공고 내용이 너무 길어 가져올 수 없습니다. 공식 공고를 확인하고 필요한 내용을 직접 나눠 입력해 주세요.'); return }
      importRequest.current = null
      onPick(program, chunks, snapshot)
      setMessage(requiresConfirmation ? '공고를 교체했습니다. 질문·비교 답변과 사람이 확인할 내용, 잘못된 답변 기준을 새 공고에 맞게 직접 검토하고 출처를 다시 선택해 주세요. 첨부파일은 포함되지 않습니다.' : '공식 공고 본문을 가져왔습니다. 첨부파일은 포함되지 않으니 필요한 내용을 확인해 주세요.')
      setSelectedUrl(program.sourceUrl)
      summaryRef.current?.focus(); setOpened(false)
    } catch (cause) {
      if (!controller.signal.aborted) setImportError(cause instanceof SupportProgramSourceDocumentError ? cause.message : '공고 본문을 가져오지 못했습니다. 다시 시도하거나 공식 공고를 확인하고 직접 입력해 주세요.')
    } finally {
      if (importRequest.current === controller) importRequest.current = null
      if (!controller.signal.aborted) setImporting(false)
    }
  }
  return <div className="grid gap-2"><details open={opened} className="rounded-xl bg-surface-muted p-4" onToggle={(event) => { const open = event.currentTarget.open; setOpened(open); if (!open) { setPendingProgram(null); if (importRequest.current) { importRequest.current.abort(); importRequest.current = null; setImporting(false) } } }}>
    <summary ref={summaryRef} className="cursor-pointer text-sm font-bold text-brand-primary focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand-primary">기존 공고에서 찾기</summary>
    <div className="mt-3 grid gap-3 text-sm">
      <p>선택한 공고의 공식 본문을 가져옵니다. 첨부파일은 포함되지 않으니 필요한 내용을 확인해 주세요.</p>
      {pendingProgram && <section aria-label="공고 교체 확인" className="grid gap-2 rounded-lg bg-amber-50 p-3 text-amber-950"><p className="font-semibold">입력한 공고를 {pendingProgram.title}(으)로 바꿀까요?</p><p>기존 공고 제목·주소·내용이 바뀌고, 연결된 질문의 출처 선택이 초기화됩니다. 질문·비교 답변과 사람이 확인할 내용, 잘못된 답변 기준은 유지되므로 새 공고에 맞게 직접 검토하고 출처를 다시 선택해 주세요.</p><div className="flex flex-wrap gap-2"><button type="button" className={styles.secondaryButton} disabled={!editable || importing} onClick={() => void importProgram(pendingProgram)}>공고 교체</button><button type="button" className={styles.secondaryButton} onClick={() => setPendingProgram(null)}>취소</button></div></section>}
      {importing && <div className="grid justify-items-start gap-2"><p role="status">공고 본문을 가져오고 있습니다.</p><button type="button" className={styles.secondaryButton} onClick={() => { importRequest.current?.abort(); importRequest.current = null; setImporting(false); setRetryProgram(null) }}>가져오기 취소</button></div>}
      {importError && <div role="alert" className="grid gap-2"><p>{importError}</p>{retryProgram && editable && ['BIZINFO', 'KSTARTUP'].includes(retryProgram.sourceCode) && <button type="button" className={`${styles.secondaryButton} justify-self-start`} disabled={importing} onClick={() => requiresConfirmation ? setPendingProgram(retryProgram) : void importProgram(retryProgram)}>공고 본문 다시 가져오기</button>}</div>}
      <div className="flex flex-col items-stretch gap-2 sm:flex-row sm:items-end"><label className="grid min-w-0 flex-1 gap-1 font-semibold">공고 검색어<input aria-label={`공고 ${index} 검색어`} className={field} maxLength={100} value={keyword} onChange={(event) => setKeyword(event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); search() } }} placeholder="예: 창업 지원" /></label>
      <button type="button" className={`${styles.secondaryButton} min-h-11 sm:shrink-0`} onClick={search} disabled={state === 'loading' || state === 'retrying'}>공고 검색</button></div>
      {state === 'loading' && <p role="status">공고를 불러오고 있습니다.</p>}
      {state === 'retrying' && <p role="status">연결을 다시 확인하고 있습니다.</p>}
      {state === 'error' && <div role="alert" className="grid gap-2"><p>공고를 불러오지 못했습니다. 다시 시도해 주세요.</p><button type="button" className={`${styles.secondaryButton} justify-self-start`} onClick={() => setRetry((value) => value + 1)}>다시 시도</button></div>}
      {state === 'ready' && result && (result.programs.length === 0 ? <p>검색 결과가 없습니다. 다른 검색어를 입력해 주세요.</p> : <><ul className="grid gap-2">{result.programs.map((program) => <li key={JSON.stringify([program.sourceCode, program.id])} className="flex flex-col gap-3 rounded-xl border border-line bg-white p-4 sm:flex-row sm:items-center sm:justify-between"><div className="grid min-w-0 gap-1"><p className="font-semibold leading-6 text-ink">{program.title}</p><p className="text-xs text-ink-muted">{program.sourceName} · {program.organization}</p>{isOfficialSupportProgramSourceUrl(program.sourceCode, program.sourceUrl) && <a className="w-fit text-sm text-brand-primary underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary" href={program.sourceUrl} target="_blank" rel="noopener noreferrer">공식 공고 보기</a>}</div><button type="button" aria-label={`공고 선택: ${program.title}`} className={`${styles.secondaryButton} self-start sm:shrink-0 sm:self-center`} disabled={!editable || importing} onClick={() => requiresConfirmation ? setPendingProgram(program) : void importProgram(program)}>이 공고 선택</button></li>)}</ul><div className="flex flex-wrap items-center gap-2"><button type="button" className={styles.secondaryButton} disabled={page <= 1} onClick={() => setPage((value) => value - 1)}>이전 결과</button><span>{result.page} / {result.totalPages} 페이지 · 총 {result.total}개</span><button type="button" className={styles.secondaryButton} disabled={page >= result.totalPages} onClick={() => setPage((value) => value + 1)}>다음 결과</button></div></>)}
    </div>
  </details>{message && <div className="grid gap-1 text-sm"><p role="status">{message}</p>{selectedUrl && <a className="w-fit text-brand-primary underline" href={selectedUrl} target="_blank" rel="noopener noreferrer">선택한 공고의 공식 원문 보기</a>}</div>}</div>
}

function hasQuestionWork(content: ManagedDatasetContent, id: string): boolean {
  return content.cases.some((item) => item.document_id === id && (
    Boolean(item.question.trim()) || item.expected_status !== 'ANSWERED'
    || item.expected_citation_orders.length > 0 || item.reference_facts.some((value) => value.trim())
    || item.forbidden_claims.some((value) => value.trim()) || Boolean(item.answer?.text.trim())
    || (item.answer?.citation_orders.length ?? 0) > 0
  ))
}

function canImportCatalogDocument(content: ManagedDatasetContent, id: string): boolean {
  const doc = content.documents.find((value) => value.id === id)
  return Boolean(doc && !doc.title.trim() && !doc.source_url.trim() && doc.chunks.length <= 1
    && doc.chunks.every((chunk) => !chunk.trim()) && !hasQuestionWork(content, id))
}

function catalogTargetSnapshot(content: ManagedDatasetContent, id: string): string {
  return JSON.stringify([content.documents.find((doc) => doc.id === id), content.cases.filter((item) => item.document_id === id)])
}

function splitImportedContent(value: string): string[] | null {
  const chunks: string[] = []
  let start = 0
  while (start < value.length) {
    let end = Math.min(start + 12000, value.length)
    if (end < value.length) {
      const minimum = Math.max(start + 6000, value.length - (4 - chunks.length) * 12000)
      const boundary = Math.max(value.lastIndexOf('\n', end - 1), value.lastIndexOf(' ', end - 1), value.lastIndexOf('\t', end - 1))
      if (boundary >= minimum) end = boundary + 1
    }
    if (end < value.length && /[\uD800-\uDBFF]/.test(value[end - 1]) && /[\uDC00-\uDFFF]/.test(value[end])) end--
    const chunk = value.slice(start, end)
    if (!chunk.trim()) return null
    chunks.push(chunk)
    if (chunks.length > 5) return null
    start = end
  }
  return chunks.length ? chunks : null
}

type PublicationCheck = { label: string; missingLabel: string; step: Step; caseId?: string; targetStep?: Step; complete: boolean }

function checksForPublish(content: ManagedDatasetContent): PublicationCheck[] {
  const checks: PublicationCheck[] = []
  const add = (label: string, missingLabel: string, step: Step, complete: boolean, caseId?: string, targetStep?: Step) => {
    checks.push({ label, missingLabel, step, complete, caseId, targetStep })
  }
  add('자료 이름', '자료 이름을 입력하세요.', 0, Boolean(content.title.trim()))
  if (!content.documents.length) add('공고', '공고를 하나 이상 추가하세요.', 0, false)
  content.documents.forEach((doc, index) => {
    add(`공고 ${index + 1} 제목`, `공고 ${index + 1}의 제목을 입력하세요.`, 0, Boolean(doc.title.trim()))
    add(`공고 ${index + 1} 내용`, `공고 ${index + 1}의 내용을 입력하세요.`, 0, doc.chunks.length > 0 && doc.chunks.every((chunk) => Boolean(chunk.trim())))
  })
  if (!content.cases.length) add('질문', '질문을 하나 이상 추가하세요.', 1, false)
  content.cases.forEach((item, index) => {
    const prefix = `질문 ${index + 1}`
    const addCase = (label: string, missingLabel: string, complete: boolean) => add(`${prefix} ${label}`, `${prefix} ${missingLabel}`, 1, complete, item.id)
    addCase('내용', '내용을 입력하세요.', Boolean(item.question.trim()))
    const linkedDoc = content.documents.find((doc) => doc.id === item.document_id)
    add(`${prefix} 공고 선택`, `${prefix} 공고를 입력하거나 선택하세요.`, 1, Boolean(linkedDoc?.title.trim()), item.id, content.documents.length > 1 && content.documents.some((doc) => doc.title.trim()) ? 1 : 0)
    addCase('직접 작성한 비교용 답변', '직접 작성한 비교용 답변을 입력하세요.', Boolean(item.answer?.text.trim()))
    const needsExpectedSource = item.expected_status === 'ANSWERED'
    const needsAnswerSource = Boolean(item.answer?.text.trim() && item.answer.status === 'ANSWERED')
    if (needsExpectedSource || needsAnswerSource) addCase('답변 출처', '답변의 출처로 사용할 공고 내용을 선택하세요.', (!needsExpectedSource || item.expected_citation_orders.length > 0) && (!needsAnswerSource || (item.answer?.citation_orders.length ?? 0) > 0))
  })
  return checks
}

export function DatasetManagementPage({ owner, onExpired }: { owner: string; onExpired: () => void }) {
  const [datasets, setDatasets] = useState<ManagedDataset[]>([])
  const [selected, setSelected] = useState<ManagedDataset | null>(null)
  const [draft, setDraft] = useState(emptyContent)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [candidateBlocked, setCandidateBlocked] = useState(false)
  const [conflict, setConflict] = useState(false)
  const [pending, setPending] = useState<Operation | null>(null)
  const [confirmPublish, setConfirmPublish] = useState(false)
  const [confirmClearDoc, setConfirmClearDoc] = useState<string | null>(null)
  const [pickerResets, setPickerResets] = useState<Record<string, number>>({})
  const [replacedDocs, setReplacedDocs] = useState<string[]>([])
  const clearButtons = useRef<Record<string, HTMLButtonElement | null>>({})
  const documentHeadings = useRef<Record<string, HTMLHeadingElement | null>>({})
  const [navigation, setNavigation] = useState<ManagedDataset | 'new' | 'reload' | 'evaluation' | 'list' | null>(null)
  const [reloadKey, setReloadKey] = useState(0)
  const [step, setStep] = useState<Step>(0)
  const [activeCase, setActiveCase] = useState('Q01')
  const [editorOpen, setEditorOpen] = useState(false)
  const goToPage = useNavigate()
  const expiry = useRef(onExpired); expiry.current = onExpired
  const selectedId = useRef<string | null>(null)
  const submitting = useRef(false)
  const listHeading = useRef<HTMLHeadingElement>(null)
  const editorHeading = useRef<HTMLHeadingElement>(null)
  const focusTarget = useRef<'list' | 'editor' | null>(null)
  const stepHeading = useRef<HTMLHeadingElement>(null)
  const focusNextStep = useRef(false)
  useEffect(() => {
    const target = focusTarget.current === 'editor' ? editorHeading.current : focusTarget.current === 'list' ? listHeading.current : null
    if (target) { target.focus(); focusTarget.current = null }
  }, [editorOpen])
  useEffect(() => {
    if (editorOpen && focusNextStep.current) { focusNextStep.current = false; stepHeading.current?.focus() }
  }, [editorOpen, step])
  const original = selected?.content ?? emptyContent()
  const dirty = changed(draft, original)
  const locked = busy || pending !== null || conflict || loading
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    getManagedDatasets(controller.signal).then((data) => {
      if (controller.signal.aborted) return
      const available = data.datasets
      setDatasets(available)
      if (selectedId.current) {
        const current = available.find((item) => item.id === selectedId.current) ?? null
        setSelected(current); setDraft(current?.content ?? emptyContent())
      }
      setConflict(false); setError(''); setPending(null)
    }).catch((reason) => {
      if (controller.signal.aborted) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else setError(reason instanceof Error ? reason.message : '평가 자료를 불러오지 못했습니다.')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [reloadKey])
  const choose = (target: ManagedDataset | 'new' | 'reload' | 'list') => {
    if (busy || candidateBlocked) return
    if (dirty || pending) { setNavigation(target); return }
    navigate(target)
  }
  const navigate = (target: ManagedDataset | 'new' | 'reload' | 'evaluation' | 'list') => {
    setNavigation(null); setError(''); setNotice(''); setPending(null); setConfirmPublish(false); setConfirmClearDoc(null); setPickerResets({}); setReplacedDocs([]); setConflict(false)
    if (target === 'evaluation') { goToPage('/ops/evaluations/new'); return }
    if (target === 'list') { focusTarget.current = 'list'; selectedId.current = null; setSelected(null); setDraft(emptyContent()); setEditorOpen(false); setStep(0); return }
    if (target === 'reload') { if (!selectedId.current) setDraft(emptyContent()); setReloadKey((value) => value + 1); return }
    const value = target === 'new' ? null : target
    focusTarget.current = 'editor'; setStep(0); setActiveCase(value?.content.cases[0]?.id ?? 'Q01'); setEditorOpen(true)
    selectedId.current = value?.id ?? null; setSelected(value); setDraft(value?.content ?? emptyContent())
  }
  const moveToStep = (next: Step) => { if (next !== step) { focusNextStep.current = true; setStep(next) } }
  const update = (value: ManagedDatasetContent) => { setDraft(value); setConfirmPublish(false); setNotice('') }
  const chunkLimit = 5
  const docChange = (id: string, patch: Partial<ManagedDatasetContent['documents'][number]>) => update({ ...draft, documents: draft.documents.map((doc) => doc.id === id ? { ...doc, ...patch } : doc) })
  const caseChange = (id: string, patch: Partial<ManagedDatasetContent['cases'][number]>) => update({ ...draft, cases: draft.cases.map((item) => item.id === id ? { ...item, ...patch } : item) })
  const clearDocument = (id: string) => {
    if (locked || selected?.archived || hasQuestionWork(draft, id)) return
    docChange(id, { title: '', source_url: '', chunks: [''] })
    setConfirmClearDoc(null)
    setPickerResets((values) => ({ ...values, [id]: (values[id] ?? 0) + 1 }))
    documentHeadings.current[id]?.focus()
  }
  const importCatalog = (id: string, program: CatalogProgram, chunks: string[], snapshot: string) => {
    if (catalogTargetSnapshot(draft, id) === snapshot && hasQuestionWork(draft, id)) setReplacedDocs((values) => [...new Set([...values, id])])
    setDraft((current) => {
      if (catalogTargetSnapshot(current, id) !== snapshot) return current
      return { ...current, documents: current.documents.map((doc) => doc.id === id ? {
        ...doc,
        title: program.title,
        source_url: program.sourceUrl,
        chunks,
      } : doc), cases: current.cases.map((item) => item.document_id === id ? {
        ...item, expected_citation_orders: [], answer: item.answer ? { ...item.answer, citation_orders: [] } : null,
      } : item) }
    })
    setConfirmPublish(false)
    setNotice('')
  }
  const save = async (kind: Operation['kind']) => {
    if (submitting.current || conflict || loading) return
    if (kind === 'save' && !pending && !draft.title.trim()) { moveToStep(0); setError('초안을 저장하려면 자료 이름을 입력하세요.'); return }
    const content = structuredClone(draft)
    content.cases.forEach((item) => {
      item.reference_facts = item.reference_facts.filter((fact) => fact.trim())
      item.forbidden_claims = item.forbidden_claims.filter((claim) => claim.trim())
    })
    let operation: Operation
    try {
      operation = pending ?? { kind, request_id: createRequestId(), expected_version: selected?.version ?? 0, content, archived: !selected?.archived }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '요청 ID를 만들지 못했습니다.')
      return
    }
    submitting.current = true; setBusy(true); setError(''); setNotice(''); setPending(operation)
    try {
      const input = { request_id: operation.request_id, expected_version: operation.expected_version }
      const result = operation.kind === 'save'
        ? selected ? await saveManagedDataset(selected.id, { ...input, content: operation.content }, owner) : await createManagedDataset({ ...input, content: operation.content }, owner)
        : operation.kind === 'publish' ? await publishManagedDataset(selected!.id, input, owner)
          : await archiveManagedDataset(selected!.id, { ...input, archived: operation.archived }, owner)
      selectedId.current = result.id; setSelected(result); setDraft(result.content); setDatasets((values) => [result, ...values.filter((item) => item.id !== result.id)])
      setPending(null); setConfirmPublish(false)
      setNotice(operation.kind === 'save' ? '초안을 저장했습니다. 평가에 사용하려면 내용을 확인한 뒤 버전을 게시하세요.' : operation.kind === 'publish' ? '새 평가에서 선택할 자료 버전을 게시했습니다. 평가 실행이나 검토 승인은 하지 않았습니다.' : result.archived ? '자료를 보관했습니다. 기존 평가 이력은 유지됩니다.' : '자료를 복원했습니다. 게시된 버전을 새 평가에서 다시 선택할 수 있습니다.')
    } catch (reason) {
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else {
        setError(reason instanceof Error ? reason.message : '자료를 저장하지 못했습니다.')
        if (reason instanceof OpsApiError && [400, 404, 409].includes(reason.status)) { setPending(null); setConflict(reason.status !== 400) }
      }
    } finally { submitting.current = false; setBusy(false) }
  }
  const checks = checksForPublish(draft)
  const missing = checks.filter((item) => !item.complete)
  const guardEvaluationNavigation = (event: MouseEvent<HTMLAnchorElement>) => {
    if (busy) { event.preventDefault(); return }
    if (dirty || pending) { event.preventDefault(); setNavigation('evaluation') }
  }
  return <><WorkspacePageHeader title="평가 자료 관리" actions={editorOpen ? <button type="button" className={styles.secondaryButton} disabled={busy} onClick={() => choose('list')}>자료 목록으로</button> : <details className="relative text-sm leading-6">
      <summary aria-label="평가 자료 관리 도움말" className="flex h-11 w-11 cursor-pointer list-none items-center justify-center rounded-full focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary [&::-webkit-details-marker]:hidden"><span aria-hidden="true" className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-brand-primary font-semibold text-brand-primary">?</span></summary>
      <div className="absolute right-0 top-full z-10 w-[min(88vw,24rem)] max-w-[calc(100vw-3rem)] rounded-xl border border-line bg-white p-4 text-ink shadow-lg"><p>공고에 대한 AI 답변을 확인할 자료를 관리합니다.</p></div>
    </details>} />
    <div className={styles.content}>
      {error && <p role="alert" className="rounded-xl bg-red-50 p-4 text-sm text-red-700">{error}</p>}
      {notice && <p role="status" className="rounded-xl bg-green-50 p-4 text-sm text-brand-primary">{notice}</p>}
      {conflict && <div className="flex flex-wrap items-center gap-3 text-sm text-amber-800"><p>다른 관리자가 자료를 변경했거나 자료 상태가 바뀌었습니다. 입력은 보존했습니다. 목록 새로고침으로 최신 버전을 확인하세요.</p><button type="button" className={styles.secondaryButton} disabled={busy || loading} onClick={() => choose('reload')}>목록 새로고침</button></div>}
      {pending && !busy && <section className="grid gap-3 rounded-xl bg-amber-50 p-4" aria-label="자료 저장 결과 확인"><p className="text-sm">저장이 반영되었을 수 있습니다. 같은 요청으로 재확인하거나 목록을 새로고침하세요. 중복 등록을 피하도록 입력을 잠시 잠갔습니다.</p><button className={styles.secondaryButton} onClick={() => void save(pending.kind)}>같은 저장 요청으로 재확인</button></section>}
      {navigation && <section aria-label="작성 내용 이동 확인" className="grid gap-3 rounded-xl bg-amber-50 p-4 text-sm"><p>저장하지 않은 입력과 확인 중인 요청을 이 화면에서 지우고 이동할까요? 서버에 저장된 자료는 유지됩니다.</p><div className="flex flex-wrap gap-2"><button className={styles.secondaryButton} onClick={() => setNavigation(null)}>계속 작성</button><button className={styles.secondaryButton} onClick={() => navigate(navigation)}>입력 버리고 이동</button></div></section>}
      {!editorOpen && <>
      <section className={styles.card} aria-label="평가 자료 시작">
        <h2 ref={listHeading} tabIndex={-1} className={`${styles.cardTitle} focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand-primary`}>평가 자료 만들기</h2>
        <RegressionCandidates owner={owner} onExpired={onExpired} onCreate={() => choose('new')} createDisabled={busy || loading} onBlockedChange={setCandidateBlocked} onImported={(value, alreadyImported) => { setCandidateBlocked(false); setDatasets((values) => [value, ...values.filter((item) => item.id !== value.id)]); navigate(value); setNotice(alreadyImported ? '기존 평가 자료를 열었습니다.' : '회귀 후보를 평가 자료 초안으로 가져왔습니다. 내용을 확인한 뒤 등록해 주세요.') }} />
      </section>
      <section className={styles.card} aria-label="자료 리스트">
        <div className="flex flex-wrap items-center justify-between gap-3"><h2 className={styles.cardTitle}>자료 리스트{!loading && !error ? ` · ${datasets.length}개` : ''}</h2><button type="button" className={styles.secondaryButton} disabled={busy || loading || candidateBlocked} onClick={() => choose('reload')}>목록 새로고침</button></div>
        {loading ? <p role="status">자료 목록을 불러오고 있습니다.</p> : error ? <p className="text-sm text-ink-muted">자료를 불러오지 못했습니다. 목록 새로고침을 눌러 다시 시도해 주세요.</p> : !datasets.length ? <p className="text-sm text-ink-muted">아직 직접 만든 자료가 없습니다.</p> : <ul className="grid gap-2">{datasets.map((item) => <li key={item.id} className="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded-xl border border-line p-3"><div className="min-w-0"><button className="break-words text-left font-semibold text-brand-primary underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary" disabled={busy || candidateBlocked} onClick={() => choose(item)}>{item.content.title || '이름 없는 초안'}</button><p className="mt-1 text-xs leading-5 text-ink-muted">초안 버전 {item.version} · 질문 {item.content.cases.length}개 · 게시 {item.revisions.length}개 · 수정 {date(item.updated_at)}</p></div><span className={workspaceTagClassName(item.archived ? 'info' : item.revisions.length ? 'ok' : 'info')}>{item.archived ? '보관됨' : item.revisions.length ? '게시 버전 있음' : '초안'}</span></li>)}</ul>}
      </section>
      </>}
      {editorOpen && <section className={styles.card} aria-label="평가 자료 작성">
        <h2 ref={editorHeading} tabIndex={-1} className="m-0 text-2xl font-bold tracking-[-0.025em] text-ink sm:text-3xl focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand-primary">{selected ? `${selected.content.title || '이름 없는 초안'} 수정` : '새 자료 작성'}</h2>
        <nav aria-label="자료 작성 단계" className="grid grid-cols-1 gap-2 pb-3 sm:grid-cols-3">
          {(['1. 공고 입력', '2. 질문·비교 답변', '3. 평가 준비 확인'] as const).map((label, index) => <button key={label} type="button" aria-label={label} aria-current={step === index ? 'step' : undefined} disabled={busy} onClick={() => setStep(index as Step)} className={`flex min-h-12 min-w-0 items-center gap-2 rounded-xl px-3 py-2 text-left text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary disabled:cursor-not-allowed disabled:opacity-50 ${step === index ? 'bg-brand-soft text-brand-primary' : 'bg-surface-muted text-ink-muted hover:text-ink'}`}><span aria-hidden="true" className={`flex size-7 shrink-0 items-center justify-center rounded-full text-xs font-bold ${step === index ? 'bg-brand-primary text-white' : 'bg-white text-ink-muted'}`}>{index + 1}</span><span aria-hidden="true">{label.slice(3)}</span></button>)}
        </nav>
        {selected?.archived && <p className="rounded-lg bg-amber-50 p-3 text-sm">보관한 자료입니다. 복원한 뒤 초안 수정과 게시를 할 수 있습니다.</p>}
        <form id="dataset-draft-form" noValidate onSubmit={(event) => { event.preventDefault(); void save('save') }}>
          <fieldset disabled={locked || selected?.archived} className="grid min-w-0 gap-5 border-0 p-0">
            {step === 0 && <>
            <div className="grid gap-3"><div className="relative flex items-center gap-1"><h3 ref={stepHeading} tabIndex={-1} className="text-xl font-bold leading-snug text-ink sm:text-2xl focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand-primary">1. 공고 내용을 알려주세요</h3><details className="text-sm leading-6"><summary aria-label="공고 입력 도움말" className="flex h-11 w-11 cursor-pointer list-none items-center justify-center rounded-full focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary [&::-webkit-details-marker]:hidden"><span aria-hidden="true" className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-brand-primary font-semibold text-brand-primary">?</span></summary><div className="absolute left-0 top-full z-10 grid w-[min(88vw,32rem)] max-w-[calc(100vw-3rem)] gap-3 rounded-xl border border-line bg-white p-4 shadow-lg">
                <p className="font-semibold">공고를 고르고 질문을 만들어 보세요</p>
                <ol className="list-decimal space-y-2 pl-5">
                  <li>자료 이름을 적고, 아래에서 공고를 검색해 선택하거나 제목과 내용을 직접 입력하세요.</li>
                  <li>공고 내용에 질문에 답할 때 필요한 부분이 있는지 확인하세요. 첨부파일은 가져오지 않으므로 필요한 내용은 직접 추가해 주세요.</li>
                  <li>다음 단계에서 질문과 직접 작성한 비교 답변을 입력하세요.</li>
                </ol>
                <div className="rounded-lg bg-surface-muted p-3"><p className="font-semibold">예시</p><p>공고 내용: 창업 3년 이내 기업이 신청할 수 있습니다.</p><p>질문: 누가 신청할 수 있나요?</p><p>비교 답변: 창업 3년 이내 기업입니다.</p></div>
                <p>공고 하나로 시작해도 됩니다. 여러 공고를 넣으면 질문마다 사용할 공고 하나를 고릅니다.</p>
              </div></details></div><label className={inputLabel}><span>자료 이름 · <span className={requiredBadge}>필수</span></span><input className={field} required maxLength={150} value={draft.title} onChange={(event) => update({ ...draft, title: event.target.value })} placeholder="예: 우리 지역 창업 지원사업 신청 조건" /></label><details className="rounded-lg bg-surface-muted p-3"><summary className="cursor-pointer text-sm font-semibold">자료 설명 추가 · 선택</summary><label className="mt-3 grid gap-1 text-sm">자료 설명<textarea className={field} rows={2} maxLength={2000} value={draft.description} onChange={(event) => update({ ...draft, description: event.target.value })} placeholder="어떤 답변을 확인하려는지 적어 주세요." /></label></details></div>
            <section className="grid gap-3" aria-label="원문 근거 입력">
              {draft.documents.map((doc, docIndex) => <article key={doc.id} className="grid min-w-0 gap-4 rounded-2xl border border-line bg-white p-4 sm:p-5" aria-label={`공고 ${docIndex + 1} 입력`}><h4 ref={(element) => { documentHeadings.current[doc.id] = element }} tabIndex={-1} className="text-lg font-bold leading-snug text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary">공고 {docIndex + 1}</h4><CatalogPicker key={`${doc.id}-${pickerResets[doc.id] ?? 0}`} index={docIndex + 1} editable={!locked && !selected?.archived} requiresConfirmation={!canImportCatalogDocument(draft, doc.id)} targetSnapshot={catalogTargetSnapshot(draft, doc.id)} onPick={(program, chunks, snapshot) => importCatalog(doc.id, program, chunks, snapshot)} /><label className={inputLabel}><span>공고 제목 · <span className={requiredBadge}>필수</span></span><input aria-label={`공고 ${docIndex + 1} 제목 · 필수`} className={field} value={doc.title} maxLength={300} onChange={(event) => docChange(doc.id, { title: event.target.value })} /></label>
                {doc.chunks.map((chunk, chunkIndex) => <div key={chunkIndex} className="grid gap-2"><label className={inputLabel}><span>공고 내용 {chunkIndex + 1} · <span className={requiredBadge}>필수</span></span><textarea aria-label={`공고 ${docIndex + 1} 내용 ${chunkIndex + 1} · 필수`} className={field} rows={4} maxLength={12000} value={chunk} onChange={(event) => docChange(doc.id, { chunks: doc.chunks.map((text, index) => index === chunkIndex ? event.target.value : text) })} placeholder="예: 창업 3년 이내 기업을 지원합니다." /></label></div>)}
                <details className="rounded-lg bg-surface-muted p-3"><summary className="cursor-pointer text-sm font-semibold">공고 주소 추가 · 선택</summary><p className="mt-2 text-xs text-ink-muted">주소만으로 공고 내용이나 첨부파일을 가져오지 않습니다.</p><label className="mt-2 grid gap-1 text-sm">주소<input aria-label={`공고 ${docIndex + 1} 주소`} className={field} type="url" value={doc.source_url} maxLength={2000} onChange={(event) => docChange(doc.id, { source_url: event.target.value })} placeholder="https://공식-공고-주소" /></label></details>
                {(doc.title !== '' || doc.source_url !== '' || doc.chunks.length > 1 || doc.chunks.some((chunk) => chunk !== '')) && <div className="grid gap-2">
                  <button ref={(element) => { clearButtons.current[doc.id] = element }} type="button" className={`${textAction} justify-self-start`} disabled={hasQuestionWork(draft, doc.id)} onClick={() => setConfirmClearDoc(doc.id)}>공고 {docIndex + 1} 비우고 다시 선택</button>
                  {hasQuestionWork(draft, doc.id) && <p className="text-xs text-ink-muted">연결된 질문에서 작성한 내용을 먼저 정리해 주세요.</p>}
                  {confirmClearDoc === doc.id && <section aria-label={`공고 ${docIndex + 1} 내용 비우기 확인`} className="grid gap-3 rounded-xl bg-amber-50 p-4 text-sm"><p>제목·내용·주소가 지워집니다. 임시 저장 전에는 저장된 자료에 반영되지 않습니다.</p><div className="flex flex-wrap gap-2"><button type="button" className={styles.secondaryButton} disabled={hasQuestionWork(draft, doc.id)} onClick={() => clearDocument(doc.id)}>비우기</button><button type="button" className={styles.secondaryButton} onClick={() => { setConfirmClearDoc(null); clearButtons.current[doc.id]?.focus() }}>계속 작성</button></div></section>}
                </div>}
                {(doc.chunks.length > 1 || draft.documents.length > 1) && <div className="flex flex-wrap gap-2">{doc.chunks.length > 1 && <button type="button" className={textAction} disabled={draft.cases.some((item) => item.document_id === doc.id && (item.expected_citation_orders.includes(doc.chunks.length - 1) || item.answer?.citation_orders.includes(doc.chunks.length - 1)))} onClick={() => docChange(doc.id, { chunks: doc.chunks.slice(0, -1) })}>마지막 내용 삭제</button>}{draft.documents.length > 1 && <button type="button" className={textAction} disabled={draft.cases.some((item) => item.document_id === doc.id)} onClick={() => update({ ...draft, documents: draft.documents.filter((item) => item.id !== doc.id) })}>공고 {docIndex + 1} 삭제</button>}</div>}
                {doc.chunks.length > 1 && draft.cases.some((item) => item.document_id === doc.id && (item.expected_citation_orders.includes(doc.chunks.length - 1) || item.answer?.citation_orders.includes(doc.chunks.length - 1))) && <p className="text-xs text-ink-muted">질문이나 비교 답변에서 마지막 내용을 출처로 사용 중입니다. 먼저 출처 선택을 해제해 주세요.</p>}
                {draft.documents.length > 1 && draft.cases.some((item) => item.document_id === doc.id) && <p className="text-xs text-ink-muted">질문에서 이 공고를 사용 중입니다. 질문의 공고 선택을 바꾼 뒤 삭제해 주세요.</p>}
              </article>)}
              {draft.documents.length ? <details className="rounded-lg bg-surface-muted p-3"><summary className="cursor-pointer text-sm font-semibold">공고나 내용을 더 넣기 · 선택</summary><div className="mt-3 grid gap-3 text-sm"><div className="grid gap-2"><p>다른 지원사업을 평가하려면 공고를 추가하세요.</p><button type="button" className={`${styles.secondaryButton} justify-self-start`} disabled={draft.documents.length >= 3} onClick={() => update({ ...draft, documents: [...draft.documents, { id: nextId('doc-', draft.documents.map((doc) => doc.id)), title: '', source_url: '', chunks: [''] }] })}>다른 공고 추가</button>{draft.documents.length >= 3 && <p className="text-xs text-ink-muted">공고는 최대 3개까지 추가할 수 있습니다.</p>}</div><div className="grid gap-2"><p>같은 공고의 내용을 지원 대상, 신청 기간처럼 나눌 수 있습니다.</p><div className="flex flex-wrap gap-2">{draft.documents.map((doc, docIndex) => <button key={doc.id} type="button" className={styles.secondaryButton} disabled={doc.chunks.length >= chunkLimit} onClick={() => docChange(doc.id, { chunks: [...doc.chunks, ''] })}>공고 {docIndex + 1}에 내용 나눠 추가</button>)}</div>{draft.documents.map((doc, docIndex) => doc.chunks.length >= chunkLimit && <p key={doc.id} className="text-xs text-ink-muted">공고 {docIndex + 1}의 내용은 최대 {chunkLimit}개까지 추가할 수 있습니다.</p>)}</div></div></details> : <button type="button" className={`${styles.secondaryButton} justify-self-start`} onClick={() => update({ ...draft, documents: [{ id: nextId('doc-', []), title: '', source_url: '', chunks: [''] }] })}>첫 공고 추가</button>}
            </section>
            </>}
            {step === 1 && <>
            <section className="grid gap-3" aria-label="질문과 채점 조건 입력"><div className="relative flex items-center gap-1"><h3 ref={stepHeading} tabIndex={-1} className="text-xl font-bold leading-snug text-ink sm:text-2xl focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand-primary">2. 질문과 비교 답변을 적어주세요</h3><details className="text-sm leading-6"><summary aria-label="질문 작성 도움말" className="flex h-11 w-11 cursor-pointer list-none items-center justify-center rounded-full focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary [&::-webkit-details-marker]:hidden"><span aria-hidden="true" className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-brand-primary font-semibold text-brand-primary">?</span></summary><div className="absolute left-0 top-full z-10 grid max-h-[min(65vh,36rem)] w-[min(88vw,32rem)] max-w-[calc(100vw-3rem)] gap-3 overflow-y-auto rounded-xl border border-line bg-white p-4 shadow-lg">
                <p className="font-semibold">AI에게 낼 질문과 비교할 답변을 준비합니다</p>
                <div className="rounded-lg bg-surface-muted p-3"><p className="font-semibold">공고에 ‘창업 3년 이내 기업이 신청할 수 있습니다’라고 적혀 있다면</p><p>질문: 누가 신청할 수 있나요?</p><p>직접 쓴 비교 답변: 창업 3년 이내 기업이 신청할 수 있습니다.</p></div>
                <p>비교 답변은 AI 답변과 견주기 위해 직접 작성합니다. 사람이 따로 확인할 내용이 있다면 선택 항목에 적을 수 있습니다.</p>
                <p><strong>답변의 출처를 한 번 선택합니다.</strong> 선택한 공고 내용은 AI가 표시해야 할 출처와 직접 쓴 비교 답변의 출처로 함께 사용합니다.</p>
                <p>출처 선택은 비교 기준이며 AI에게 전달할 내용을 고르는 기능은 아닙니다. 선택한 공고의 입력 내용은 모두 AI에게 전달됩니다. 공고를 바꾸면 출처를 다시 선택해야 합니다.</p>
                <details className="rounded-lg bg-surface-muted p-3"><summary className="cursor-pointer font-semibold">공고에 답이 없다면?</summary><p className="mt-2">‘공고 내용으로 답할 수 있어요’의 체크를 해제하세요. 비교 답변에도 ‘공고에서 확인할 수 없습니다’처럼 적어 주세요. 이 경우 출처는 선택하지 않습니다.</p></details>
              </div></details></div>
              {draft.cases.map((item, index) => { const doc = draft.documents.find((value) => value.id === item.document_id); const expectedAnswered = item.expected_status === 'ANSWERED'; const comparisonAnswered = item.answer?.status === 'ANSWERED'; const statusMismatch = !!item.answer && item.answer.status !== item.expected_status; const sourceOrders = expectedAnswered ? item.expected_citation_orders : comparisonAnswered ? item.answer!.citation_orders : []; const sourceMismatch = (expectedAnswered && comparisonAnswered && (item.expected_citation_orders.length !== item.answer!.citation_orders.length || item.expected_citation_orders.some((order) => !item.answer!.citation_orders.includes(order)))) || (!expectedAnswered && item.expected_citation_orders.length > 0) || (!!item.answer && !comparisonAnswered && item.answer.citation_orders.length > 0); return <details key={item.id} open={item.id === activeCase || index === 0 || undefined} className="min-w-0 rounded-xl border border-line p-4"><summary className="cursor-pointer text-lg font-bold leading-snug text-ink">질문 {index + 1} · {item.question || '새 질문'}</summary><div className="mt-4 grid gap-3">
                {replacedDocs.includes(item.document_id) && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-950">공고가 교체되었습니다. 이 질문과 비교 답변, 사람이 확인할 내용과 잘못된 답변 기준을 새 공고에 맞게 검토하고 출처를 다시 선택해 주세요.</p>}
                <label className={inputLabel}><span>질문 내용 · <span className={requiredBadge}>필수</span></span><textarea aria-label={`질문 ${index + 1} 내용 · 필수`} className={field} rows={2} maxLength={500} value={item.question} onChange={(event) => caseChange(item.id, { question: event.target.value })} placeholder="예: 누가 신청할 수 있나요?" /></label>
                {draft.documents.length === 1 && doc ? <p className="text-sm">{doc.title.trim() ? <>제공할 공고: {doc.title} <span className="text-ink-muted">· 자동 선택됨</span></> : '공고를 먼저 입력하거나 선택해 주세요.'}</p> : <label className={inputLabel}><span>제공할 공고 · <span className={requiredBadge}>필수</span></span><select aria-label={`질문 ${index + 1} 제공할 공고`} className={field} value={item.document_id} onChange={(event) => caseChange(item.id, { document_id: event.target.value, expected_citation_orders: [], answer: item.answer ? { ...item.answer, citation_orders: [], } : null })}>{draft.documents.map((value, docIndex) => <option key={value.id} value={value.id}>공고 {docIndex + 1} · {value.title || '제목 미입력'}</option>)}</select></label>}
                <div className="rounded-lg bg-surface-muted p-3 text-sm"><label className="flex min-h-11 cursor-pointer items-center gap-2 font-semibold"><input type="checkbox" className="h-4 w-4 shrink-0 accent-brand-primary" aria-label={`질문 ${index + 1} 공고 내용으로 답할 수 있어요`} checked={expectedAnswered} onChange={(event) => {
                  const answered = event.target.checked
                  const expectedOrders = answered ? item.expected_citation_orders.length ? item.expected_citation_orders : comparisonAnswered ? [...item.answer!.citation_orders] : [] : []
                  const answerOrders = answered ? item.answer?.citation_orders.length ? item.answer.citation_orders : [...expectedOrders] : []
                  caseChange(item.id, { expected_status: answered ? 'ANSWERED' : 'INSUFFICIENT_EVIDENCE', expected_citation_orders: expectedOrders, answer: item.answer ? { ...item.answer, status: answered ? 'ANSWERED' : 'INSUFFICIENT_EVIDENCE', citation_orders: answerOrders } : null })
                }} />공고 내용으로 답할 수 있어요</label><p className="text-xs text-ink-muted">공고만으로 답할 수 없는 질문이라면 체크를 해제하세요.</p></div>
                {statusMismatch && <div className="grid gap-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-900"><p className="font-semibold">기존에 저장된 답변 가능 여부가 서로 다릅니다.</p><p>AI 답변: {expectedAnswered ? '답변 가능' : '답변 보류'} · 비교 답변: {comparisonAnswered ? '답변 가능' : '답변 보류'}</p><p>기존 상태는 유지됩니다. 두 답변을 현재 답변 가능 여부에 맞추려면 아래 버튼을 눌러 주세요.</p><button type="button" className={`${styles.secondaryButton} justify-self-start`} onClick={() => caseChange(item.id, { expected_citation_orders: expectedAnswered ? item.expected_citation_orders : [], answer: item.answer ? { ...item.answer, status: item.expected_status, citation_orders: expectedAnswered ? item.answer.citation_orders.length ? item.answer.citation_orders : [...item.expected_citation_orders] : [] } : null })}>답변 가능 여부에 맞추기</button></div>}
                <fieldset aria-label={`질문 ${index + 1} 답변의 출처로 사용할 공고 내용`} className="rounded-lg border border-line p-3" disabled={!expectedAnswered && !comparisonAnswered}><legend className="px-1 text-sm font-bold text-ink sm:text-base"><span className="sr-only">질문 {index + 1} </span>답변의 출처로 사용할 공고 내용 · <span className={expectedAnswered || comparisonAnswered ? requiredBadge : disabledRequiredBadge}>필수</span></legend><p className="mt-1 text-xs text-ink-muted">선택한 내용은 AI 답변과 비교용 답변의 출처로 사용합니다. 답변을 보류한 쪽에는 출처가 적용되지 않습니다.</p>{doc?.chunks.map((chunk, order) => <label key={order} className="mt-2 flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={sourceOrders.includes(order)} onChange={(event) => { const orders = toggle(sourceOrders, order, event.target.checked); caseChange(item.id, { expected_citation_orders: expectedAnswered ? orders : [], answer: item.answer ? { ...item.answer, citation_orders: comparisonAnswered ? orders : [] } : null }) }} /><span>공고 내용 {order + 1} · {chunk.slice(0, 80) || '아직 입력하지 않음'}</span></label>)}</fieldset>
                {sourceMismatch && <div className="grid gap-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-900"><p className="font-semibold">기존에 저장된 출처가 서로 다릅니다.</p><p>AI 답변 출처: {item.expected_citation_orders.map((order) => `공고 내용 ${order + 1}`).join(', ') || '선택 없음'}{!expectedAnswered && ' · 답변 보류'}</p><p>비교 답변 출처: {item.answer?.citation_orders.map((order) => `공고 내용 ${order + 1}`).join(', ') || '선택 없음'}{item.answer && !comparisonAnswered ? ' · 답변 보류' : ''}</p><p>출처를 바꾸거나 아래 버튼을 누르면 선택한 출처가 답변 가능한 쪽에 적용되고, 보류한 쪽의 출처는 비워집니다.</p><button type="button" className={`${styles.secondaryButton} justify-self-start`} disabled={(expectedAnswered || comparisonAnswered) && !sourceOrders.length} onClick={() => caseChange(item.id, { expected_citation_orders: expectedAnswered ? [...sourceOrders] : [], answer: item.answer ? { ...item.answer, citation_orders: comparisonAnswered ? [...sourceOrders] : [] } : null })}>{expectedAnswered && comparisonAnswered ? 'AI 답변 출처를 함께 적용' : '선택한 출처를 함께 적용'}</button></div>}
                <div className="rounded-lg bg-surface-muted p-3"><label className={inputLabel}><span>직접 작성한 비교용 답변 · <span className={requiredBadge}>필수</span></span><textarea aria-label={`질문 ${index + 1} 직접 작성한 비교용 답변 · 필수`} className={field} rows={4} maxLength={1200} value={item.answer?.text ?? ''} onChange={(event) => caseChange(item.id, { answer: event.target.value ? { ...item.answer, text: event.target.value, status: item.answer?.status ?? item.expected_status, citation_orders: item.answer?.citation_orders ?? (expectedAnswered ? [...item.expected_citation_orders] : []) } : null })} placeholder="예: 창업 3년 이내 기업이 신청할 수 있습니다." /></label></div>
                <details className="rounded-lg bg-surface-muted p-3"><summary className="cursor-pointer text-sm font-semibold">사람이 확인할 내용 추가 · 선택{item.reference_facts.some((fact) => fact.trim()) ? ' · 입력됨' : ''}</summary><label className="mt-3 grid gap-1 text-sm">답변을 확인할 때 살펴볼 내용 · 한 줄에 하나<textarea aria-label={`질문 ${index + 1} 답변을 확인할 때 살펴볼 내용 · 선택 · 한 줄에 하나`} className={field} rows={3} maxLength={36029} value={item.reference_facts.join('\n')} onChange={(event) => caseChange(item.id, { reference_facts: lines(event.target.value) })} placeholder="예: 지원 대상은 창업 3년 이내 기업" /><span className="text-xs text-ink-muted">사람이 답변을 검토할 때 참고하는 메모입니다. 입력하지 않아도 되며, AI가 사실 여부를 자동으로 판정하지 않습니다.</span></label></details>
                <details className="rounded-lg bg-surface-muted p-3"><summary className="cursor-pointer text-sm font-semibold">잘못된 답변 예시 추가 · 선택</summary><label className="mt-3 grid gap-1 text-sm">답변에 들어가면 안 되는 내용 · 한 줄에 하나<textarea aria-label={`질문 ${index + 1} 답변에 들어가면 안 되는 내용 · 한 줄에 하나`} className={field} rows={2} maxLength={36029} value={item.forbidden_claims.join('\n')} onChange={(event) => caseChange(item.id, { forbidden_claims: lines(event.target.value) })} placeholder="예: 모든 기업이 조건 없이 신청할 수 있다" /><span className="text-xs text-ink-muted">적지 않으면 이 기준은 확인하지 않은 것으로 표시됩니다.</span></label></details>
                {draft.cases.length > 1 && <button type="button" className={`${textAction} justify-self-start`} onClick={() => update({ ...draft, cases: draft.cases.filter((value) => value.id !== item.id) })}>질문 {index + 1} 삭제</button>}
              </div></details> })}
              <button type="button" className={`${styles.secondaryButton} justify-self-start`} disabled={draft.cases.length >= 12 || !draft.documents.length} onClick={() => { const id = nextId('Q', draft.cases.map((item) => item.id), true); setActiveCase(id); update({ ...draft, cases: [...draft.cases, freshCase(id, draft.documents[0].id)] }) }}>질문 추가</button>
            </section>
            </>}
            {step === 2 && <section aria-label="게시 전 입력 확인" className="grid gap-3"><div className="relative flex items-center gap-1"><h3 ref={stepHeading} tabIndex={-1} className="text-xl font-bold leading-snug text-ink sm:text-2xl focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand-primary">3. 입력 내용 확인</h3><details className="text-sm leading-6"><summary aria-label="평가 준비 도움말" className="flex h-11 w-11 cursor-pointer list-none items-center justify-center rounded-full focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary [&::-webkit-details-marker]:hidden"><span aria-hidden="true" className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-brand-primary font-semibold text-brand-primary">?</span></summary><div className="absolute left-0 top-full z-10 grid max-h-[min(65vh,36rem)] w-[min(88vw,32rem)] max-w-[calc(100vw-3rem)] gap-3 overflow-y-auto rounded-xl border border-line bg-white p-4 shadow-lg">
                <p className="font-semibold">저장하고 평가에 사용하기까지</p>
                <ol className="grid gap-3">
                  <li><p className="font-semibold">1. 임시 저장</p><p>지금까지 입력한 내용을 저장합니다. 자료 이름을 적으면 나중에 이어서 작성할 수 있습니다.</p></li>
                  <li><p className="font-semibold">2. 평가 자료 등록</p><p>필수 항목을 채우고 임시 저장한 다음 등록을 확인하세요. 등록한 자료는 새 평가에서 선택할 수 있습니다.</p></li>
                  <li><p className="font-semibold">3. 등록 후 수정</p><p>고친 내용을 다시 등록해야 변경된 내용이 새 평가에 반영됩니다. 이전 버전과 평가 결과는 그대로 남습니다.</p></li>
                </ol>
                <p>저장이나 등록만으로 AI가 실행되지 않습니다. 새 AI 답변은 새 평가에서 새 응답 생성을 실행해야 합니다.</p>
              </div></details></div>
              {missing.length ? <div className="grid gap-1 text-sm text-amber-800"><p className="font-semibold">필수 항목 {missing.length}개가 빠져 있어 현재 내용을 등록할 수 없습니다.</p><p>{selected?.archived ? '자료를 복원한 뒤 빠진 항목을 채워 주세요.' : locked ? '위 안내를 확인한 뒤 빠진 항목을 채워 주세요.' : '‘입력하러 가기’를 눌러 빠진 항목을 채워 주세요. 임시 저장에도 자료 이름이 필요합니다.'}</p></div> : <p className="text-sm text-brand-primary">{selected?.archived || locked ? '필수 입력을 확인했습니다.' : dirty ? '입력을 마쳤습니다. 아래에서 임시 저장해 주세요.' : selected && !confirmPublish ? '입력을 마쳤습니다. 아래에서 평가 자료 등록 내용을 확인해 주세요.' : selected && confirmPublish ? '아래에서 등록할 내용을 확인해 주세요.' : '필수 입력을 확인했습니다.'}</p>}
              <div className="grid gap-3">{([{ step: 0, label: '공고 입력 확인' }, { step: 1, label: '질문·비교 답변 확인' }] as const).map((group) => {
                const items = checks.filter((item) => item.step === group.step)
                return <section key={group.step} aria-label={group.label} className="rounded-lg bg-surface-muted p-3">
                  <h4 className="text-lg font-bold leading-snug text-ink">{group.label}</h4>
                  <ul className="mt-2 grid gap-1">{items.map((item) => <li key={item.missingLabel} className="grid min-h-11 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 py-1 text-sm max-[360px]:grid-cols-1">
                    <span className="inline-flex min-w-0 max-w-full flex-wrap items-baseline gap-x-2 gap-y-1">
                      <span aria-hidden="true" className={item.complete ? 'font-bold text-brand-primary' : 'font-bold text-amber-800'}>{item.complete ? '✓' : '✕'}</span>
                      <span>{item.complete ? item.label : item.missingLabel}</span>
                      <span className={item.complete ? 'text-xs text-brand-primary' : 'text-xs text-amber-800'}>{item.complete ? '입력 완료' : '입력 필요'}</span>
                    </span>
                    <button type="button" className="inline-flex min-h-10 justify-self-end whitespace-nowrap items-center justify-center rounded-lg px-3 text-sm font-semibold text-brand-primary underline underline-offset-4 hover:bg-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary" aria-label={item.complete ? `${item.label} 수정하러 가기` : `${item.missingLabel} 입력하러 가기`} onClick={() => { if (item.caseId) setActiveCase(item.caseId); moveToStep(item.targetStep ?? item.step) }}>{item.complete ? '수정하러 가기' : '입력하러 가기'}</button>
                  </li>)}</ul>
                </section>
              })}</div>
            </section>}
            <div className="grid gap-3 pt-4"><div className="flex flex-wrap items-center gap-2">
              {step > 0 && <button type="button" className={styles.secondaryButton} onClick={() => moveToStep(step === 1 ? 0 : 1)}>{step === 1 ? '이전: 자료·공고' : '이전: 질문·비교 답변'}</button>}
              {step < 2 && <button type="button" className={styles.primaryButton} onClick={() => moveToStep(step === 0 ? 1 : 2)}>{step === 0 ? '다음: 질문 작성' : '다음: 평가 준비 확인'}</button>}
              {step < 2 && <button className={styles.secondaryButton} disabled={!dirty}>{busy ? '저장 중…' : '임시 저장'}</button>}
            </div></div>
          </fieldset>
        </form>
        {step === 2 && <section className="mt-5 grid gap-4 rounded-2xl border border-line bg-white p-4 sm:p-5" aria-label="자료 버전 게시와 보관">
          <div className="grid gap-1">
            <h3 className="text-xl font-bold text-ink">평가에 사용할 준비</h3>
            <p className="text-sm leading-6 text-ink-muted">입력한 자료를 등록하면 새 평가에서 선택할 수 있습니다.</p>
          </div>
          <ol aria-label="평가 자료 준비 상태" className="grid gap-2 sm:grid-cols-3">
            <li className="rounded-xl bg-surface-muted p-3"><p className="text-sm font-bold text-ink">1. 입력 확인</p><p className="mt-1 text-sm text-ink-muted">{missing.length ? `입력 필요 ${missing.length}개` : '입력 완료'}</p></li>
            <li className="rounded-xl bg-surface-muted p-3"><p className="text-sm font-bold text-ink">2. 임시 저장</p><p className="mt-1 text-sm text-ink-muted">{!selected ? '저장 전' : dirty ? '수정 내용 미저장' : '저장됨'}</p></li>
            <li className="rounded-xl bg-surface-muted p-3"><p className="text-sm font-bold text-ink">3. 평가용 등록</p><p className="mt-1 text-sm text-ink-muted">{selected?.revisions.length ? `등록된 버전 ${selected.revisions.length}개` : '등록된 버전 없음'}</p></li>
          </ol>
          <div className="grid gap-4 rounded-xl bg-brand-soft p-4 sm:p-5">
            {selected && confirmPublish ? <section className="grid gap-4 rounded-xl bg-white p-4 text-sm" aria-label="게시 최종 확인">
              <p><strong>{selected.content.title}</strong> · 공고 {draft.documents.length}개 · 질문 {draft.cases.length}개를 새 평가에서 선택할 수 있도록 등록합니다. 등록만으로 AI 답변이 생성되거나 평가 결과가 승인되지는 않습니다.</p>
              <div className="flex flex-col gap-2 md:flex-row-reverse md:justify-start"><button type="button" className={`${styles.primaryButton} w-full md:w-auto`} disabled={locked} onClick={() => void save('publish')}>확인하고 평가 자료로 등록</button><button type="button" className={`${styles.secondaryButton} w-full md:w-auto`} disabled={busy} onClick={() => setConfirmPublish(false)}>계속 수정</button></div>
            </section> : <div className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
              <div className="grid min-w-0 gap-2">
                {selected?.archived ? <p className="text-sm font-semibold text-ink">보관된 자료입니다. 복원하면 다시 사용할 수 있습니다.</p>
                  : locked ? <p className="text-sm font-semibold text-ink">위의 안내를 확인한 뒤 다시 시도해 주세요.</p>
                    : missing.length ? <p className="text-sm font-semibold text-ink">빠진 항목을 입력하면 평가용으로 등록할 수 있습니다.</p>
                      : !selected || dirty ? <p className="text-sm font-semibold text-ink">입력한 내용을 임시 저장해 주세요.</p>
                        : <p className="text-sm font-semibold text-ink">저장한 내용을 확인하고 평가용으로 등록해 주세요.</p>}
                {(!selected || dirty) && !draft.title.trim() && <p className="text-sm text-ink-muted">임시 저장하려면 자료 이름이 필요합니다.</p>}
                {selected && selected.revisions.length > 0 && <p className="text-sm text-ink-muted">새로 수정한 내용을 평가에 반영하려면 다시 등록해 주세요.</p>}
              </div>
              <div className="flex w-full shrink-0 flex-col gap-2 md:w-auto md:flex-row-reverse md:items-center">
                {selected?.archived && <button type="button" className={`${styles.primaryButton} w-full md:w-auto`} disabled={locked || dirty} onClick={() => void save('archive')}>자료 복원</button>}
                {!selected?.archived && !locked && missing.length > 0 && <button type="button" className={`${styles.primaryButton} w-full md:w-auto`} onClick={() => { const item = missing[0]; if (item.caseId) setActiveCase(item.caseId); moveToStep(item.targetStep ?? item.step) }}>빠진 항목 입력하기</button>}
                {!selected?.archived && (!selected || dirty) && <button type="submit" form="dataset-draft-form" className={`${missing.length ? styles.secondaryButton : styles.primaryButton} w-full md:w-auto`} disabled={locked || !dirty || !draft.title.trim()}>{busy ? '저장 중…' : '임시 저장'}</button>}
                {selected && !selected.archived && !dirty && !missing.length && <button type="button" className={`${styles.primaryButton} w-full md:w-auto`} disabled={locked || selected.archived} onClick={() => setConfirmPublish(true)}>평가 자료 등록 내용 확인</button>}
              </div>
            </div>}
            <p className="text-xs text-ink-muted">저장하거나 등록해도 AI 평가는 실행되지 않습니다.</p>
          </div>
          {selected && selected.revisions.length > 0 && !selected.archived && <div className="flex flex-col gap-3 text-sm md:flex-row md:items-center md:justify-between"><p className="text-ink-muted">이전에 등록한 자료로 평가를 시작할 수 있습니다.</p><Link className={`${styles.secondaryButton} w-full md:w-auto md:shrink-0`} to="/ops/evaluations/new" onClick={guardEvaluationNavigation}>게시한 자료로 평가하기</Link></div>}
          {selected && !selected.archived && <details className="text-sm"><summary className="min-h-11 cursor-pointer py-3 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary">자료 보관하기</summary><div className="grid justify-items-start gap-2 pb-2"><p className="leading-6 text-ink-muted">보관하면 새 평가에서 이 자료를 선택할 수 없습니다. 기존 평가 기록은 유지되며 나중에 복원할 수 있습니다.</p>{dirty && <p className="text-amber-800">변경한 내용을 먼저 임시 저장해 주세요.</p>}<button type="button" className={`${textAction} justify-self-start`} disabled={locked || dirty} onClick={() => void save('archive')}>자료 보관</button></div></details>}
          {selected && <details className="text-sm"><summary className="min-h-11 cursor-pointer py-3 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary">이전 등록 버전 · {selected.revisions.length}개</summary><div className="grid gap-2 pb-2">{selected.revisions.length ? <ul className="grid gap-2">{selected.revisions.map((revision) => <li key={revision.id} className="rounded-lg bg-white p-3">{revision.label} · 버전 {revision.number} · {date(revision.created_at)}</li>)}</ul> : <p className="text-ink-muted">아직 등록한 버전이 없습니다.</p>}</div></details>}
        </section>}
      </section>}
    </div>
  </>
}
