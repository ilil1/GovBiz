import { type ReactNode, useEffect, useId, useRef, useState } from 'react'
import { Link } from 'react-router'
import { changeProductionPrompt, getProductionPrompt, OpsApiError, type ProductionPrompt } from '../../../data/ops/opsApi'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'

type Release = ProductionPrompt['release']
type Candidate = Pick<Release, 'name' | 'text' | 'sha256'> & { version: number; runId: string; reviewId: number }
type Target = Candidate | Release

function label(value: Target) {
  if ('runId' in value) return `${value.name} · 평가 v${value.version}`
  return value.version === 0 ? value.name : `${value.name} · 운영 v${value.version}`
}

function ReleaseInfo({ release }: { release: Release }) {
  if (!release.created_at) return null
  const restored = release.restored_version
  return <p className="break-words text-ink-muted">
    {restored !== null && <strong>{restored === 0 ? '서비스 기본값' : `운영 v${restored}`} 복원 · </strong>}
    {new Date(release.created_at).toLocaleString('ko-KR')} · {release.actor} · {release.reason}
  </p>
}

function PromptText({ value }: { value: Target }) {
  return <details className="min-w-0 text-sm">
    <summary className="cursor-pointer font-semibold text-brand-primary">본문 확인 · {value.sha256.slice(0, 10)}</summary>
    <pre className="mt-2 max-h-60 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-white p-3 font-sans leading-6">{value.text}</pre>
  </details>
}

function PromptSection({ detail, action, children }: { detail: boolean; action?: ReactNode; children: ReactNode }) {
  const title = '공고 답변 운영 프롬프트'
  return <section aria-label={title} className={detail ? 'grid min-w-0 gap-3 rounded-xl border border-line bg-white p-4' : `${styles.card} grid min-w-0 gap-4`}>
    <div className="flex flex-wrap items-center justify-between gap-3">
      {detail ? <h4 className="text-base font-bold">{title}</h4> : <h3 className={styles.cardTitle}>{title}</h3>}
      {action}
    </div>
    {children}
  </section>
}

function PromptReviewAction({ reasons = [], onReview }: { reasons?: string[]; onReview?: () => void }) {
  const descriptionId = useId()
  return <>
    {reasons.length > 0 && <ul id={descriptionId} aria-live="polite" className="grid list-disc gap-1 pl-5 text-sm leading-6 text-ink-muted">
      {reasons.map((reason) => <li key={reason}>{reason}</li>)}
    </ul>}
    <button type="button" className={`${styles.primaryButton} min-h-11 justify-self-start !text-sm`}
      aria-describedby={reasons.length ? descriptionId : undefined} disabled={!onReview || reasons.length > 0} onClick={onReview}>
      운영 적용 검토
    </button>
  </>
}

export function BlockedPromptReview({ reasons }: { reasons: string[] }) {
  return <PromptSection detail><PromptReviewAction reasons={reasons} /></PromptSection>
}

export function ProductionPromptPanel({ owner, onExpired, candidate }: {
  owner: string; onExpired: () => void; candidate?: Candidate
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
    return candidate ? <BlockedPromptReview reasons={[message]} /> : <p role="status" className={`${styles.card} text-sm text-ink-muted`}>{message}</p>
  }
  return <PromptSection detail={!!candidate} action={
    <button type="button" disabled={busy} className={styles.secondaryButton} onClick={() => setRevision((v) => v + 1)}>현재 버전 조회</button>
  }>
    {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
    {notice && <p role="status" className="text-sm font-semibold text-brand-primary">{notice}</p>}
    {!current && !error && <p role="status">현재 버전을 확인하고 있습니다.</p>}
    {candidate && !active && <PromptReviewAction />}
    {current && active && <>
      <div className="grid min-w-0 gap-2 rounded-xl bg-surface-muted p-4 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <span className={workspaceTagClassName('ok')}>{current.environment}</span>
          <strong className="break-all">{label(active)}</strong>
        </div>
        <ReleaseInfo release={active} />
        {active.run_id && <Link to={`/ops/evaluations/${active.run_id}`} className="w-fit font-semibold text-brand-primary underline">평가 v{active.evaluation_version} 승인 이력</Link>}
        <PromptText value={active} />
      </div>
      {candidate ? <div className="grid min-w-0 gap-2 text-sm">
        <strong className="break-all">승인된 프롬프트 · {label(candidate)}</strong>
        <PromptText value={candidate} />
        <PromptReviewAction reasons={candidate.sha256 === active.sha256 ? ['현재 운영 버전과 본문이 같습니다.'] : []}
          onReview={disabled ? undefined : () => setTarget(candidate)} />
      </div> : <>
        {history.map((item) => <div className="grid min-w-0 gap-2 border-t border-line pt-3 text-sm" key={item.version}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <strong className="break-all">{label(item)}</strong>
            <button type="button" disabled={disabled || item.sha256 === active.sha256} className={styles.secondaryButton} onClick={() => setTarget(item)}>운영 v{item.version} 복원</button>
          </div>
          <ReleaseInfo release={item} />
          <PromptText value={item} />
        </div>)}
        <div className="flex flex-wrap gap-2">
          {!!previous && <button type="button" disabled={disabled} className={styles.secondaryButton} onClick={() => void earlier(previous)}>이전 버전 보기</button>}
          {active.run_id && <button type="button" disabled={disabled} className={styles.secondaryButton} onClick={() => void earlier(0, true)}>서비스 기본값으로 복원</button>}
          {!active.version && <p className="text-sm text-ink-muted">새 응답 평가에서 품질 판정과 전체 검토 승인을 마친 프롬프트를 평가 상세에서 적용할 수 있습니다.</p>}
        </div>
      </>}
      {target && <div className="grid min-w-0 gap-3 rounded-xl border border-brand-primary/30 bg-[#f3f7f5] p-4 text-sm">
        <strong className="break-all">{label(active)} → {label(target)}</strong>
        <p>{current.environment} 환경의 다음 공고 답변부터 지시문이 변경됩니다. 모델과 진행 중인 요청은 그대로 유지됩니다.</p>
        <PromptText value={target} />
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
}
