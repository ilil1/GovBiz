import { type ReactNode, useEffect, useId, useRef, useState } from 'react'
import { Link } from 'react-router'
import { changeProductionPrompt, getProductionPrompt, OpsApiError, type ProductionPrompt } from '../../../data/ops/opsApi'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'
import { PromptReleaseSummary } from './PromptReleaseSummary'
import { PromptComparison } from './PromptComparison'
import { DirectPromptEditor, type DirectDraft } from './PromptEditor'

type Release = ProductionPrompt['release']
const historyPageSize = 5
type Candidate = Pick<Release, 'name' | 'text' | 'sha256'> & { id: string; version: number; runId: string; reviewId: number }
type Target = Candidate | Release

function label(value: Release) {
  return value.version === 0 ? value.name : `${value.name} · 운영 v${value.version}`
}

function environmentName(environment: string) {
  switch (environment) {
    case 'development': return '개발 환경 (development)'
    case 'staging': return '검증 환경 (staging)'
    case 'production': return '운영 환경 (production)'
    default: return environment
  }
}

function servingVersion(version: number) {
  return version === 0 ? '서비스 기본값' : `운영 v${version}`
}

function PromptId({ id, label = 'ID' }: { id?: string | null; label?: string }) {
  return <span className="inline-flex min-w-0 max-w-full items-baseline gap-1.5 text-sm text-ink-muted">
    <span className="shrink-0">{label}</span>
    {id ? <code className="min-w-0 select-all font-mono text-[0.8125rem] [overflow-wrap:anywhere]">{id}</code> : '확인 불가'}
  </span>
}

function ReleaseInfo({ release, showApprovalLink = false }: { release: Release; showApprovalLink?: boolean }) {
  if (!release.created_at) return null
  const approvalRunId = showApprovalLink && release.run_id
  return <dl className="flex flex-wrap gap-x-6 gap-y-2 text-sm leading-6 [overflow-wrap:anywhere]">
    <div className="flex flex-wrap gap-x-2">
      <dt className="text-ink-muted">적용 일시</dt>
      <dd><time dateTime={release.created_at}>{new Date(release.created_at).toLocaleString('ko-KR')}</time></dd>
    </div>
    {release.actor && <div className="flex min-w-0 gap-2">
      <dt className="shrink-0 text-ink-muted">적용자</dt><dd>{release.actor}</dd>
    </div>}
    {!!release.previous_version && <div className="flex min-w-0 flex-wrap gap-x-2">
      <dt className="text-ink-muted">이전 버전</dt>
      <dd className="flex min-w-0 flex-wrap items-baseline gap-x-2">
        <span>{servingVersion(release.previous_version)}</span>
        <PromptId id={release.previous_prompt_id} />
      </dd>
    </div>}
    {release.restored_version !== null && <div className="flex min-w-0 flex-wrap gap-x-2">
      <dt className="text-ink-muted">복원한 버전</dt>
      <dd className="flex min-w-0 flex-wrap items-baseline gap-x-2">
        <span>{servingVersion(release.restored_version)}</span>
        {!!release.restored_version && <PromptId id={release.restored_prompt_id} />}
      </dd>
    </div>}
    {(release.reason || approvalRunId) && <div className="flex min-w-0 items-baseline gap-2">
      <dt className="shrink-0 text-ink-muted">변경 사유</dt>
      <dd className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
        <span>{release.reason || '기록 없음'}</span>
        {approvalRunId && <Link to={`/ops/evaluations/${approvalRunId}`}
          className="inline-flex items-center gap-1 border-b border-current font-semibold leading-5 text-brand-primary no-underline [word-break:keep-all]">
          현재 운영 버전을 승인한 평가 보기
          <span aria-hidden="true">→</span>
        </Link>}
      </dd>
    </div>}
  </dl>
}

function PromptBody({ value }: { value: Target }) {
  return <pre className="mt-2 max-h-60 overflow-auto whitespace-pre-wrap [overflow-wrap:anywhere] rounded-lg bg-white p-3 font-sans leading-6">{value.text}</pre>
}

function RestoreReview({ active, target, environment }: { active: Release; target: Release; environment: string }) {
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { heading.current?.focus() }, [])
  return <>
    <h3 ref={heading} tabIndex={-1} className="scroll-mt-28 text-base font-bold focus:outline-none">복원할 프롬프트 확인</h3>
    <dl className="grid min-w-0 gap-3 rounded-xl border border-line bg-white p-4 [overflow-wrap:anywhere] @min-[34rem]/restore:grid-cols-2">
      <div>
        <dt className="text-ink-muted">현재 사용 중</dt>
        <dd className="mt-1 font-semibold">{label(active)}</dd>
      </div>
      <div className="border-t border-line pt-3 @min-[34rem]/restore:border-t-0 @min-[34rem]/restore:border-l @min-[34rem]/restore:pt-0 @min-[34rem]/restore:pl-4">
        <dt className="text-brand-hover">복원할 본문</dt>
        <dd className="mt-1 font-semibold">{label(target)}</dd>
      </div>
    </dl>
    <p className="leading-6 [word-break:keep-all]">확정하면 {environment}에서 다음 공고 답변부터 복원한 본문을 사용합니다. 기존 이력은 유지되고 새 운영 버전이 생성됩니다.</p>
    <details className="min-w-0">
      <summary className="cursor-pointer font-semibold text-brand-primary">복원할 본문 보기</summary>
      <PromptBody value={target} />
    </details>
  </>
}

function PromptSection({ detail, badge, children }: {
  detail: boolean; badge?: ReactNode; children: ReactNode
}) {
  const title = '공고 답변 운영 프롬프트'
  return <section aria-label={title} className={detail ? 'grid min-w-0 gap-3 rounded-xl border border-line bg-white p-4' : `${styles.card} min-w-0`}>
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
      {detail ? <h4 className="text-base font-bold">{title}</h4> : <h2 className={styles.cardTitle}>{title}</h2>}
      {badge}
    </div>
    {children}
  </section>
}

function PromptReviewAction({ reasons = [], describedBy, onReview }: { reasons?: string[]; describedBy?: string; onReview?: () => void }) {
  const descriptionId = useId()
  return <>
    {reasons.length > 0 && <ul id={descriptionId} aria-live="polite" className="grid list-disc gap-1 pl-5 text-sm leading-6 text-ink-muted">
      {reasons.map((reason) => <li key={reason}>{reason}</li>)}
    </ul>}
    <button type="button" className={`${styles.primaryButton} min-h-11 justify-self-start !text-sm disabled:bg-surface-muted disabled:text-ink-muted disabled:!opacity-100`}
      aria-describedby={reasons.length ? descriptionId : describedBy} disabled={!onReview || reasons.length > 0} onClick={onReview}>
      운영 적용 검토
    </button>
  </>
}

export function BlockedPromptReview({ reasons }: { reasons: string[] }) {
  return <PromptSection detail><PromptReviewAction reasons={reasons} /></PromptSection>
}

function comparePrompts(active: Release, candidate: Candidate) {
  const sameBody = active.sha256 === candidate.sha256
  const sameSource = sameBody && active.source_prompt_id === candidate.id && active.evaluation_version === candidate.version
  // 다른 승인에서 같은 본문을 적용한 경우에는 이 평가에서 배포한 것으로 표시하지 않는다.
  const fromApproval = sameSource && active.version > 0 && active.run_id === candidate.runId && active.review_id === candidate.reviewId
  const serving = servingVersion(active.version)
  const evaluated = `평가 v${candidate.version}`
  let status = '프롬프트 서로 다름'
  let explanation = `운영 적용 검토에서 변경을 확정하면 ${evaluated}의 프롬프트를 새 운영 버전으로 등록하고 다음 공고 답변부터 사용합니다.`
  if (fromApproval && active.restored_version !== null) {
    status = '복원 후 운영 중'
    explanation = `${servingVersion(active.restored_version)}의 본문을 복원하면서 새 운영 버전(${serving})을 등록했습니다. ${evaluated}에서 사용한 원본 프롬프트와 본문이 같습니다.`
  } else if (fromApproval) {
    status = '운영 적용 완료'
    explanation = `${evaluated}의 본문을 ${serving}에서 그대로 사용 중이므로 다시 적용할 필요가 없습니다. 평가용은 등록할 때, 운영용은 적용하거나 복원할 때 번호와 ID를 따로 부여합니다.`
  } else if (sameBody) {
    status = '본문 동일'
    explanation = active.run_id && active.run_id !== candidate.runId
      ? '다른 평가에서 적용한 프롬프트를 사용 중입니다. 본문이 같아 다시 적용할 필요가 없습니다.'
      : '현재 공고 답변에 같은 본문을 사용하고 있어 다시 적용할 필요가 없습니다.'
  }

  const badge = <span className={`${workspaceTagClassName(fromApproval ? 'ok' : sameBody ? 'muted' : 'info')} gap-1 !text-sm`}>
    {fromApproval && <svg aria-hidden="true" viewBox="0 0 16 16" className="size-4" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m3 8 3 3 7-7" /></svg>}
    {status}
  </span>
  return { active, candidate, sameBody, sameSource, serving, evaluated, explanation, badge }
}

function ApprovedPromptReview({ comparison, onReview }: {
  comparison: ReturnType<typeof comparePrompts>; onReview?: () => void
}) {
  const [expanded, setExpanded] = useState(false)
  const detailsId = useId()
  const statusId = useId()
  const { active, candidate, sameBody, sameSource, serving, evaluated, explanation } = comparison
  return <div className="@container/prompt grid min-w-0 gap-4 text-sm">
    <p id={statusId} className="leading-6 [word-break:keep-all]">{explanation}</p>
    <dl className="grid min-w-0 divide-y divide-line overflow-hidden rounded-xl border border-line @min-[46rem]/prompt:grid-cols-2 @min-[46rem]/prompt:divide-x @min-[46rem]/prompt:divide-y-0">
      <div className="grid min-w-0 content-start gap-1 px-4 py-3">
        <dt className="font-semibold text-ink-muted [word-break:keep-all]">평가 당시 답변 생성에 사용한 프롬프트 버전</dt>
        <dd className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <strong className="text-lg tabular-nums">{evaluated}</strong>
          <PromptId id={candidate.id} />
        </dd>
      </div>
      <div className="grid min-w-0 content-start gap-1 bg-[#f3f7f5] px-4 py-3">
        <dt className="font-semibold text-brand-primary">현재 공고 답변에 사용하는 버전</dt>
        <dd className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <strong className="text-lg tabular-nums text-brand-primary">{serving}</strong>
          {!!active.version && <PromptId id={active.prompt_id} />}
        </dd>
        {active.run_id && <dd className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <PromptId label="원본 프롬프트 ID" id={active.source_prompt_id} />
          {sameSource && <span className={workspaceTagClassName('ok')}>원본 일치</span>}
        </dd>}
      </div>
    </dl>
    {active.created_at && <div className="grid min-w-0 gap-2">
      <h5 className="font-bold">현재 운영 버전의 적용 기록</h5>
      <ReleaseInfo release={active} showApprovalLink={active.run_id !== candidate.runId} />
    </div>}
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
      <button type="button" className={`${styles.cardTextLink} cursor-pointer gap-1 !text-sm`} aria-controls={detailsId}
        aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {sameBody ? '프롬프트 본문' : '두 프롬프트 본문 비교'} {expanded ? '접기' : '펼치기'}
        <svg aria-hidden="true" viewBox="0 0 16 16" className={`size-4 ${expanded ? 'rotate-180' : ''}`} fill="none" stroke="currentColor" strokeWidth="1.5"><path d="m3 6 5 5 5-5" /></svg>
      </button>
      <PromptReviewAction describedBy={statusId} onReview={sameBody ? undefined : onReview} />
    </div>
    <div id={detailsId} hidden={!expanded} className="min-w-0 rounded-xl bg-surface-muted p-4">
      {sameBody ? <PromptBody value={active} /> : <div className="grid gap-4 @min-[46rem]/prompt:grid-cols-2">
        <div className="min-w-0">
          <strong>평가 당시 답변 생성에 사용한 본문 · {evaluated}</strong>
          <PromptBody value={candidate} />
        </div>
        <div className="min-w-0">
          <strong>현재 사용하는 본문 · {serving}</strong>
          <PromptBody value={active} />
        </div>
      </div>}
    </div>
  </div>
}

export function ProductionPromptPanel({ owner, onExpired, candidate, children }: {
  owner: string; onExpired: () => void; candidate?: Candidate
  children?: (releases: Release[]) => ReactNode
}) {
  const [current, setCurrent] = useState<ProductionPrompt>()
  const [history, setHistory] = useState<Release[]>([])
  const [historyLimit, setHistoryLimit] = useState(historyPageSize)
  const [historyError, setHistoryError] = useState(false)
  const [comparing, setComparing] = useState(false)
  const actionTrigger = useRef<HTMLButtonElement>(null)
  const [draft, setDraft] = useState<DirectDraft>()
  const [target, setTarget] = useState<Target>()
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [unavailable, setUnavailable] = useState(false)
  const [notice, setNotice] = useState('')
  const [revision, setRevision] = useState(0)
  const expiry = useRef(onExpired)
  expiry.current = onExpired

  useEffect(() => {
    if (!target && !draft && actionTrigger.current && !busy) {
      actionTrigger.current.focus()
      actionTrigger.current = null
    }
  }, [target, draft, busy])

  function failed(cause: unknown) {
    if (cause instanceof OpsApiError && [401, 403].includes(cause.status)) expiry.current()
    else if (cause instanceof OpsApiError && cause.code === 'PROMPT_RELEASES_DISABLED') setUnavailable(true)
    else setError(cause instanceof OpsApiError ? cause.message : '운영 프롬프트를 확인하지 못했습니다. 현재 버전을 다시 조회해 주세요.')
  }

  useEffect(() => {
    const controller = new AbortController()
    setError(''); setNotice(''); setHistory([]); setComparing(false); setCurrent(undefined); setTarget(undefined); setReason('')
    setHistoryLimit(historyPageSize); setHistoryError(false)
    getProductionPrompt(undefined, controller.signal).then((data) => {
      if (!controller.signal.aborted) setCurrent(data)
    }).catch((cause) => { if (!controller.signal.aborted) failed(cause) })
    return () => controller.abort()
  }, [revision])

  const active = current?.release
  const previous = (history.at(-1) ?? active)?.previous_version
  const loadingHistory = !candidate && !!previous && history.length < historyLimit && !historyError
  // 운영에 쓰이지 않은 중간 버전은 건너뛰고 실제로 적용한 이력만 순서대로 읽는다.
  useEffect(() => {
    if (!current || !loadingHistory || !previous) return
    const controller = new AbortController()
    getProductionPrompt(previous, controller.signal).then(({ environment, release }) => {
      if (controller.signal.aborted) return
      if (environment !== current.environment || release.version !== previous ||
          (release.previous_version !== null && release.previous_version >= previous)) throw new Error()
      setHistory((items) => [...items, release])
    }).catch((cause) => {
      if (controller.signal.aborted) return
      if (cause instanceof OpsApiError && [401, 403].includes(cause.status)) expiry.current()
      else setHistoryError(true)
    })
    return () => controller.abort()
  }, [current, loadingHistory, previous])

  async function reviewDefault() {
    if (!current || busy) return
    setBusy(true); setNotice('')
    try {
      const item = await getProductionPrompt(0)
      if (item.environment !== current.environment || item.release.version !== 0) throw new Error()
      if (item.release.sha256 === current.release.sha256) setNotice('서비스 기본값과 현재 운영 중인 본문이 같습니다.')
      else setTarget(item.release)
    } catch (cause) { failed(cause) }
    finally { setBusy(false) }
  }

  function startDraft(mode: DirectDraft['mode'], trigger: HTMLButtonElement) {
    if (!current) return
    actionTrigger.current = trigger
    setNotice(''); setComparing(false)
    setDraft(mode === 'edit' ? { mode, name: current.release.name, text: current.release.text } : { mode, name: '', text: '' })
  }

  async function save(changeReason: string) {
    const value = draft ?? target
    if (!current || !value || busy || error || !changeReason.trim()) return
    setBusy(true)
    try {
      const action = 'mode' in value
        ? { direct_prompt: { name: value.name.trim(), text: value.text } }
        : 'runId' in value
          ? { run_id: value.runId, review_id: value.reviewId, target_sha256: value.sha256 }
          : { restore_version: value.version, target_sha256: value.sha256 }
      const updated = await changeProductionPrompt({
        expected_version: current.release.version, environment: current.environment,
        reason: changeReason.trim(), ...action,
      }, owner)
      const matches = 'mode' in value
        ? updated.release.source === 'direct' && updated.release.text === value.text && updated.release.name === value.name.trim()
        : updated.release.sha256 === value.sha256
      if (!matches || updated.environment !== current.environment || updated.release.version <= current.release.version ||
          updated.release.previous_version !== current.release.version) throw new Error()
      if (!candidate && current.release.version) setHistory([current.release, ...history].slice(0, historyLimit))
      setCurrent(updated); setDraft(undefined); setTarget(undefined); setReason(''); setComparing(false)
      setNotice(`운영 v${updated.release.version} · ‘${value.name.trim()}’ 프롬프트를 ${'restore_version' in action ? '복원' : '적용'}했습니다.`)
    } catch (cause) { failed(cause) }
    finally { setBusy(false) }
  }

  const disabled = busy || !!error || !!target || !!draft
  if (unavailable) {
    const message = '이 환경에서는 운영 프롬프트 관리가 꺼져 있습니다. AI와 Ops 서비스의 운영 프롬프트 설정을 확인해 주세요.'
    return candidate ? <BlockedPromptReview reasons={[message]} /> : <>
      <p role="status" className={`${styles.card} text-sm text-ink-muted`}>{message}</p>
      {children?.([])}
    </>
  }
  const comparison = active && candidate ? comparePrompts(active, candidate) : undefined
  const canRestoreDefault = active?.run_id || active?.source === 'direct'
  const toolbar = !candidate && active && <>
    {!previous && <span className={workspaceTagClassName('muted')}>{1 + history.length}개</span>}
    <div className="ml-auto flex flex-wrap items-center gap-2 max-[520px]:w-full max-[520px]:[&>button]:grow max-[520px]:[&>button]:px-2">
      <button type="button" className={styles.secondaryButton} disabled={disabled} aria-label="운영 목록 새로고침" onClick={() => setRevision((v) => v + 1)}>목록 새로고침</button>
      <button type="button" className={styles.secondaryButton} disabled={disabled || !active.version} aria-expanded={comparing}
        aria-label={comparing ? '운영 버전 비교 닫기' : '운영 버전 비교'} onClick={() => setComparing(!comparing)}>
        {comparing ? '버전 비교 닫기' : '버전 비교'}
      </button>
      <button type="button" className={styles.primaryButton} disabled={disabled} onClick={(event) => startDraft('new', event.currentTarget)}>새 운영 버전 등록</button>
    </div>
  </>
  const editButton = <button type="button" className={`${styles.secondaryButton} ml-auto`} disabled={disabled} onClick={(event) => startDraft('edit', event.currentTarget)}>
    <svg aria-hidden="true" className="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M15 5l4 4M4 20l5-1L21 7a2.8 2.8 0 0 0-4-4L5 15z" /></svg>
    현재 버전 수정
  </button>
  const section = <PromptSection detail={!!candidate} badge={comparison?.badge ?? toolbar}>
    {error && <div className="flex flex-wrap items-center gap-3">
      <p role="alert" className="text-sm text-red-700">{error}</p>
      <button type="button" disabled={busy} className={styles.secondaryButton} onClick={() => setRevision((v) => v + 1)}>운영 버전 다시 조회</button>
    </div>}
    {notice && <p role="status" className={candidate ? 'sr-only' : 'text-sm font-semibold text-brand-primary'}>{notice}</p>}
    {!current && !error && <p role="status">공고 답변에 사용하는 프롬프트를 확인하고 있습니다.</p>}
    {candidate && !active && <PromptReviewAction />}
    {current && active && <>
      {comparison ? <ApprovedPromptReview key={active.version} comparison={comparison}
        onReview={disabled ? undefined : () => setTarget(comparison.candidate)} /> : <>
        {draft && <DirectPromptEditor active={active} environment={environmentName(current.environment)} draft={draft} onChange={setDraft}
          onCancel={() => setDraft(undefined)} onConfirm={(value) => void save(value)} busy={busy} blocked={!!error} />}
        {comparing && (!loadingHistory || history.length > 0) && <PromptComparison releases={[active, ...history]} onExpired={onExpired} />}
        <ul key={active.version} aria-label="운영 프롬프트 버전 목록" className="max-h-[38rem] divide-y divide-line overflow-y-auto rounded-xl border border-line">
          <li className="min-w-0 p-4">
            <PromptReleaseSummary release={active} environment={environmentName(current.environment)} action={editButton} />
          </li>
          {history.map((item) => <li key={item.version} className="min-w-0 p-4">
            <PromptReleaseSummary historical release={item} environment={environmentName(current.environment)}
              action={item.sha256 === active.sha256
                ? <span className="text-ink-muted">현재와 본문 동일</span>
                : <button type="button" disabled={disabled} className={styles.secondaryButton} onClick={(event) => {
                  actionTrigger.current = event.currentTarget
                  setComparing(false); setNotice(''); setTarget(item)
                }}>운영 v{item.version} 복원</button>} />
          </li>)}
        </ul>
        {(!!previous || canRestoreDefault) && <div className="flex flex-wrap items-center gap-2 text-sm">
          {loadingHistory && <p role="status" className="text-ink-muted">이전 운영 버전을 불러오고 있습니다.</p>}
          {historyError && <>
            <p role="alert" className="text-red-700">이전 운영 버전을 불러오지 못했습니다.</p>
            <button type="button" className={styles.secondaryButton} onClick={() => setHistoryError(false)}>이전 버전 다시 불러오기</button>
          </>}
          {!!previous && !loadingHistory && !historyError && <button type="button" className={styles.secondaryButton}
            onClick={() => setHistoryLimit(historyLimit + historyPageSize)}>이전 버전 더 보기</button>}
          {canRestoreDefault && <button type="button" disabled={disabled} className={`${styles.cardTextLink} ml-auto text-sm disabled:opacity-60`} onClick={(event) => {
            actionTrigger.current = event.currentTarget
            setComparing(false); void reviewDefault()
          }}>{busy && !draft && !target ? '서비스 기본값 확인 중…' : '서비스 기본값으로 복원'}</button>}
        </div>}
      </>}
      {target && <div className="@container/restore grid min-w-0 gap-3 rounded-xl border border-brand-primary/30 bg-[#f3f7f5] p-4 text-sm">
        {'runId' in target ? <>
          <strong className="[overflow-wrap:anywhere]">{`‘${target.name}’ (평가 v${target.version}) 적용 검토`}</strong>
          <p className="[overflow-wrap:anywhere]">확정하면 {environmentName(current.environment)}에서 다음 공고 답변부터 이 본문을 사용합니다. 모델과 진행 중인 요청은 그대로 유지됩니다.</p>
        </> : <RestoreReview active={active} target={target} environment={environmentName(current.environment)} />}
        <label className="grid gap-2 font-semibold">변경 사유
          <textarea className="w-full rounded-xl border border-line bg-white p-3 font-normal" rows={2} maxLength={300} required
            disabled={busy} value={reason} onChange={(event) => setReason(event.target.value)} />
        </label>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={styles.primaryButton} disabled={busy || !reason.trim() || !!error || active.sha256 === target.sha256} onClick={() => void save(reason)}>
            {'runId' in target ? '운영 적용 확정' : '복원 확정'}
          </button>
          <button type="button" className={styles.secondaryButton} disabled={busy} onClick={() => { setTarget(undefined); setReason('') }}>취소</button>
        </div>
      </div>}
    </>}
  </PromptSection>
  return <>{section}{children?.(active ? [active, ...history] : [])}</>
}
