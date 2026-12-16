import { type ReactNode, useEffect, useId, useRef, useState } from 'react'
import { Link } from 'react-router'
import { changeProductionPrompt, getProductionPrompt, OpsApiError, type ProductionPrompt } from '../../../data/ops/opsApi'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'

type Release = ProductionPrompt['release']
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

function ReleaseInfo({ release, showApprovalLink = false, historical = false }: { release: Release; showApprovalLink?: boolean; historical?: boolean }) {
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
          {historical ? `운영 v${release.version} 승인 평가 보기` : '현재 운영 버전을 승인한 평가 보기'}
          <span aria-hidden="true">→</span>
        </Link>}
      </dd>
    </div>}
  </dl>
}

function PromptBody({ value }: { value: Target }) {
  return <pre className="mt-2 max-h-60 overflow-auto whitespace-pre-wrap [overflow-wrap:anywhere] rounded-lg bg-white p-3 font-sans leading-6">{value.text}</pre>
}

function PromptText({ value }: { value: Release }) {
  return <details className="min-w-0 text-sm">
    <summary className="cursor-pointer font-semibold text-brand-primary">본문 확인 · {value.sha256.slice(0, 10)}</summary>
    <PromptBody value={value} />
  </details>
}

function ReleaseOrigin({ release }: { release: Release }) {
  return <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1 text-sm">
    <strong className="text-base [overflow-wrap:anywhere]">{label(release)}</strong>
    {!!release.version && <PromptId id={release.prompt_id} />}
    {release.evaluation_version && <>
      <span className="font-semibold">원본 프롬프트 · 평가 v{release.evaluation_version}</span>
      <PromptId id={release.source_prompt_id} />
    </>}
  </div>
}

function PromptSection({ detail, environment, badge, children }: {
  detail: boolean; environment?: string; badge?: ReactNode; children: ReactNode
}) {
  const title = '공고 답변 운영 프롬프트'
  return <section aria-label={title} className={detail ? 'grid min-w-0 gap-3 rounded-xl border border-line bg-white p-4' : `${styles.card} grid min-w-0 gap-4`}>
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
      {detail ? <h4 className="text-base font-bold">{title}</h4> : <h2 className={styles.cardTitle}>{title}</h2>}
      {badge}
      {!detail && environment && <dl className="flex min-w-0 flex-wrap items-baseline gap-x-2 rounded-lg bg-surface-muted px-3 py-1.5 text-sm">
        <dt className="text-ink-muted">적용 환경</dt>
        <dd className="font-semibold [overflow-wrap:anywhere]">{environmentName(environment)}</dd>
      </dl>}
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
  const [target, setTarget] = useState<Target>()
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [unavailable, setUnavailable] = useState(false)
  const [notice, setNotice] = useState('')
  const [revision, setRevision] = useState(0)
  const expiry = useRef(onExpired)
  expiry.current = onExpired

  function failed(cause: unknown) {
    if (cause instanceof OpsApiError && [401, 403].includes(cause.status)) expiry.current()
    else if (cause instanceof OpsApiError && cause.code === 'PROMPT_RELEASES_DISABLED') setUnavailable(true)
    else setError(cause instanceof OpsApiError ? cause.message : '운영 프롬프트를 확인하지 못했습니다. 현재 버전을 다시 조회해 주세요.')
  }

  useEffect(() => {
    const controller = new AbortController()
    setError(''); setNotice(''); setHistory([]); setCurrent(undefined); setTarget(undefined); setReason('')
    getProductionPrompt(undefined, controller.signal).then((data) => {
      if (!controller.signal.aborted) setCurrent(data)
    }).catch((cause) => { if (!controller.signal.aborted) failed(cause) })
    return () => controller.abort()
  }, [revision])

  async function earlier(version: number, restore = false) {
    if (!current || busy) return
    setBusy(true); setNotice('')
    try {
      const item = await getProductionPrompt(version)
      if (item.environment !== current.environment || item.release.version !== version) throw new Error()
      if (restore) setTarget(item.release)
      else setHistory([...history, item.release])
    } catch (cause) { failed(cause) }
    finally { setBusy(false) }
  }

  async function save() {
    if (!current || !target || busy || !reason.trim()) return
    setBusy(true)
    try {
      const updated = await changeProductionPrompt({
        expected_version: current.release.version, environment: current.environment,
        reason: reason.trim(), target_sha256: target.sha256,
        ...('runId' in target ? { run_id: target.runId, review_id: target.reviewId } : { restore_version: target.version }),
      }, owner)
      if (updated.environment !== current.environment || updated.release.sha256 !== target.sha256 ||
          updated.release.previous_version !== current.release.version) throw new Error()
      setCurrent(updated); setTarget(undefined); setReason(''); setHistory([])
      setNotice(`운영 v${updated.release.version} · ‘${target.name}’ 프롬프트를 ${'runId' in target ? '적용' : '복원'}했습니다.`)
    } catch (cause) { failed(cause) }
    finally { setBusy(false) }
  }

  const active = current?.release
  const previous = history.length ? history.at(-1)?.previous_version : active?.previous_version
  const disabled = busy || !!error || !!target
  if (unavailable) {
    const message = '이 환경에서는 운영 프롬프트 관리가 꺼져 있습니다. AI와 Ops 서비스의 운영 프롬프트 설정을 확인해 주세요.'
    return candidate ? <BlockedPromptReview reasons={[message]} /> : <>
      <p role="status" className={`${styles.card} text-sm text-ink-muted`}>{message}</p>
      {children?.([])}
    </>
  }
  const comparison = active && candidate ? comparePrompts(active, candidate) : undefined
  const section = <PromptSection detail={!!candidate} environment={current?.environment} badge={comparison?.badge}>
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
        <div className="grid min-w-0 gap-3 rounded-xl border border-brand-primary/20 bg-[#f3f7f5] p-4 text-sm">
          <div className="flex min-w-0 flex-wrap items-center gap-3">
            <span className={workspaceTagClassName('ok')}>현재 사용 중</span>
            <ReleaseOrigin release={active} />
          </div>
          <ReleaseInfo release={active} showApprovalLink />
          <PromptText value={active} />
        </div>
        {(!!previous || history.length > 0) && <h3 className="text-sm font-bold">운영 변경 이력</h3>}
        {history.map((item) => <div className="grid min-w-0 gap-2 border-t border-line pt-3 text-sm" key={item.version}>
          <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
            <ReleaseOrigin release={item} />
            <button type="button" disabled={disabled || item.sha256 === active.sha256} className={styles.secondaryButton} onClick={() => setTarget(item)}>운영 v{item.version} 복원</button>
          </div>
          <ReleaseInfo release={item} showApprovalLink historical />
          <PromptText value={item} />
        </div>)}
        <div className="flex flex-wrap gap-2">
          {!!previous && <button type="button" disabled={disabled} className={styles.secondaryButton} onClick={() => void earlier(previous)}>이전 버전 보기</button>}
          {active.run_id && <button type="button" disabled={disabled} className={styles.secondaryButton} onClick={() => void earlier(0, true)}>서비스 기본값으로 복원</button>}
          {!active.version && <p className="text-sm text-ink-muted">새 응답 평가에서 품질 판정을 통과하고 최종 승인한 프롬프트를 평가 이력 상세에서 적용할 수 있습니다.</p>}
        </div>
      </>}
      {target && <div className="grid min-w-0 gap-3 rounded-xl border border-brand-primary/30 bg-[#f3f7f5] p-4 text-sm">
        <strong className="[overflow-wrap:anywhere]">{'runId' in target ? `‘${target.name}’ (평가 v${target.version}) 적용 검토` : `${label(target)} 복원 검토`}</strong>
        <p className="[overflow-wrap:anywhere]">확정하면 {environmentName(current.environment)}에서 다음 공고 답변부터 이 본문을 사용합니다. 모델과 진행 중인 요청은 그대로 유지됩니다.</p>
        {!('runId' in target) && <>
          <p>복원할 본문을 새 운영 버전으로 등록합니다. 이전 운영 이력은 유지됩니다.</p>
          <PromptText value={target} />
        </>}
        <label className="grid gap-2 font-semibold">변경 사유
          <textarea className="w-full rounded-xl border border-line bg-white p-3 font-normal" rows={2} maxLength={300}
            disabled={busy} value={reason} onChange={(event) => setReason(event.target.value)} />
        </label>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={styles.primaryButton} disabled={busy || !reason.trim() || !!error || active.sha256 === target.sha256} onClick={() => void save()}>
            {'runId' in target ? '운영 적용 확정' : '복원 확정'}
          </button>
          <button type="button" className={styles.secondaryButton} disabled={busy} onClick={() => { setTarget(undefined); setReason('') }}>취소</button>
        </div>
      </div>}
    </>}
  </PromptSection>
  return <>{section}{children?.(active ? [active, ...history] : [])}</>
}
