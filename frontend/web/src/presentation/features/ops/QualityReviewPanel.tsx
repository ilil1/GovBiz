import { useEffect, useRef, useState, type RefObject } from 'react'
import { assessEvaluationQuality, hasCompatiblePriorPass, OpsApiError } from '../../../data/ops/opsApi'
import type { EvaluationReview } from '../../../data/ops/opsApi'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'

const labels = { NOT_EVALUATED: '확인 전', NEEDS_REVIEW: '확인 필요', FAIL: '불합격', PASS: '합격' }
const readableReasons = new Map([
  ['FIXTURE_REVIEW_REQUIRED', '이전 판정 정책에서 평가 기준 확인을 요구했어요.'],
  ['CASE_REVIEW_REQUIRED', '답변을 아직 확인하지 않았거나 판단을 보류했어요.'],
  ['CASE_UNSUITABLE', '답변에 문제가 있다고 확인했어요.'],
  ['STATUS_MISMATCH', '답변했는지 또는 보류했는지가 평가 기준과 달라요.'],
  ['EXPECTED_CITATION_MISSING', '답변에 표시해야 할 공고 근거가 빠졌어요.'],
])
const questionReasonCodes = new Set(['CASE_REVIEW_REQUIRED', 'CASE_UNSUITABLE', 'STATUS_MISMATCH', 'EXPECTED_CITATION_MISSING'])

export function QualityResultPanel({ runId, data, busy, navigationDisabled, hasAnswerDrafts, needsRefresh, active, onBusy, onNavigate, onConflict, onSaved, onExpired }: {
  runId: string; data: EvaluationReview; busy: boolean; navigationDisabled: boolean; hasAnswerDrafts: boolean; needsRefresh: boolean; active: RefObject<boolean>;
  onBusy: (value: boolean) => void; onNavigate: (target: string) => void; onConflict: () => void;
  onSaved: (value: EvaluationReview) => void; onExpired: () => void;
}) {
  const [error, setError] = useState('')
  const [announcement, setAnnouncement] = useState('')
  const [assessing, setAssessing] = useState(false)
  const assessButton = useRef<HTMLButtonElement>(null)
  const quality = data.quality
  const latest = useRef({ runId, quality, needsRefresh })
  latest.current = { runId, quality, needsRefresh }
  useEffect(() => { setAnnouncement('') }, [quality?.input_sha256])
  if (!quality) return <section id="quality-review" tabIndex={-1} style={{ scrollMarginTop: 'calc(var(--workspace-header-h, 0px) + 1rem)' }} className="rounded-xl border border-line p-4"><h3 className="font-bold">전체 답변 결과</h3><p className="mt-2 text-sm">결과를 확인할 수 없어요.</p></section>
  const resultAvailable = !!data.material?.cases.length && !!quality.input_sha256
  const current = quality.is_current ? quality.history.find((item) => item.id === quality.current_id && item.status === quality.status && item.input_sha256 === quality.input_sha256) : undefined
  const currentUnavailable = quality.is_current ? !current : quality.history.length === 0 && quality.status !== 'NOT_EVALUATED'
  const qualityStale = !quality.is_current && quality.history.length > 0
  const compatiblePriorPass = !quality.is_current && hasCompatiblePriorPass(quality)
  const qualityStatus = !resultAvailable || currentUnavailable ? '확인 불가' : needsRefresh ? '다시 확인 필요' : compatiblePriorPass ? '이전 정책 합격 유지' : qualityStale ? '다시 판정 필요' : labels[quality.status]
  const save = async () => {
    if (active.current || busy || needsRefresh || !resultAvailable || !quality.input_sha256 || quality.is_current || currentUnavailable) return
    const requestedInputHash = quality.input_sha256
    const initiatingButton = assessButton.current
    const wasFocused = !!initiatingButton && document.activeElement === initiatingButton
    let focusMoved = false
    let restoreFocus = true
    const noteFocusChange = (event: FocusEvent) => { if (event.target !== initiatingButton && event.target !== document.body) focusMoved = true }
    const noteInteraction = () => { focusMoved = true }
    if (wasFocused) {
      document.addEventListener('focusin', noteFocusChange)
      document.addEventListener('pointerdown', noteInteraction)
      document.addEventListener('keydown', noteInteraction)
    }
    active.current = true; onBusy(true); setAssessing(true); setError(''); setAnnouncement('')
    try {
      const value = await assessEvaluationQuality(runId, requestedInputHash)
      const next = value.quality
      const latestQuality = latest.current.quality
      const sameRequest = latest.current.runId === runId && !latest.current.needsRefresh && latestQuality?.input_sha256 === requestedInputHash
        && latestQuality.current_id === quality.current_id && latestQuality.status === quality.status && latestQuality.is_current === quality.is_current
      const validResult = sameRequest && !!next?.is_current && next.status !== 'NOT_EVALUATED' && next.input_sha256 === requestedInputHash && !!value.material?.cases.length
        && next.history.some((item) => item.id === next.current_id && item.status === next.status && item.input_sha256 === requestedInputHash)
      if (!validResult || !next) {
        onConflict()
        setError('결과를 확인할 수 없어요. 검토를 새로고침해 주세요.')
        return
      }
      onSaved(value)
      setAnnouncement(`판정 결과: ${labels[next.status]}`)
    } catch (reason) {
      if (reason instanceof OpsApiError && reason.status >= 200 && reason.status < 300) {
        onConflict()
        setError('결과를 확인할 수 없어요. 검토를 새로고침해 주세요.')
        return
      }
      if (reason instanceof OpsApiError && reason.status === 409) onConflict()
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) { restoreFocus = false; onExpired() }
      else setError(reason instanceof Error ? reason.message : '결과를 확인하지 못했어요. 다시 시도해 주세요.')
    } finally {
      document.removeEventListener('focusin', noteFocusChange)
      document.removeEventListener('pointerdown', noteInteraction)
      document.removeEventListener('keydown', noteInteraction)
      if (restoreFocus && wasFocused && !focusMoved && (document.activeElement === initiatingButton || document.activeElement === document.body)) {
        document.getElementById('quality-review')?.focus({ preventScroll: true })
      }
      active.current = false; setAssessing(false); onBusy(false)
    }
  }
  return <section aria-label="전체 답변 결과 판정" className="grid gap-4">
    <section id="quality-review" aria-label="전체 답변 결과" tabIndex={-1} style={{ scrollMarginTop: 'calc(var(--workspace-header-h, 0px) + 1rem)' }} className="min-w-0 rounded-xl border border-line bg-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary">
    <div className="flex min-h-11 min-w-0 flex-wrap items-center gap-2 px-4 py-3 text-base font-bold text-ink"><h3>전체 답변 결과</h3><span className={`${workspaceTagClassName(qualityStatus === '합격' || qualityStatus === '이전 정책 합격 유지' ? 'ok' : qualityStatus === '불합격' ? 'danger' : 'info')} !text-sm`}>{qualityStatus}</span></div>
    <div className="grid gap-4 border-t border-line p-4">
    <p className="text-sm leading-6">저장한 기준과 질문별 확인을 종합해요. 비교 기준을 지정할 때 필요하며, 답변 확인만 한다면 선택 사항이에요. 답변 내용의 정확성은 자동으로 측정하지 않아요.</p>
    {needsRefresh && <p className="text-sm text-amber-800">최신 검토 기록을 다시 불러온 뒤 결과를 확인해 주세요.</p>}
    {currentUnavailable && !needsRefresh && <p className="text-sm text-amber-800">결과 기록을 확인할 수 없어요. 검토를 다시 불러와 주세요.</p>}
    {!resultAvailable && <p className="text-sm text-amber-800">판정할 질문이나 자료를 확인할 수 없어요.</p>}
    {compatiblePriorPass && resultAvailable && !needsRefresh && <p className="text-sm text-ink-muted">이전 정책의 합격 결과는 유지됩니다. 새 정책의 결과가 필요하면 다시 판정할 수 있어요.</p>}
    {qualityStale && !compatiblePriorPass && resultAvailable && !needsRefresh && <p className="text-sm text-amber-800">판정에 사용한 내용이 바뀌어 다시 판정해야 해요.</p>}
    {current && resultAvailable && !needsRefresh && current.status === 'NEEDS_REVIEW' && current.reasons.length === 0 && <p role="alert" className="text-sm text-amber-800">확인할 내용을 불러오지 못했어요. 검토를 새로고침해 주세요.</p>}
    {current && resultAvailable && !needsRefresh && current.reasons.length > 0 && <div className="grid gap-2 text-sm"><p className="font-semibold">{current.status === 'NEEDS_REVIEW' ? '판정은 끝났지만 확인할 내용이 남았어요.' : '결과 이유'}</p><ul className="grid gap-3">{current.reasons.map((reason, index) => {
      const target = questionReasonCodes.has(reason.code) && reason.case_id && data.material?.cases.some((item) => item.case_id === reason.case_id) ? `case-review-${reason.case_id}` : null
      const shownEarlier = target && current.reasons.slice(0, index).some((previous) => previous.case_id === reason.case_id && questionReasonCodes.has(previous.code))
      return <li key={`${reason.code}-${reason.case_id}-${index}`} className="grid justify-items-start gap-1"><p>{reason.case_id ? `${reason.case_id}: ` : ''}{readableReasons.get(reason.code) ?? reason.message}</p>{target && !shownEarlier && <button type="button" className="min-h-11 rounded-md text-left font-semibold text-brand-primary underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary disabled:cursor-not-allowed disabled:opacity-60" disabled={navigationDisabled} onClick={() => onNavigate(target)}>{reason.case_id} 답변 확인하기</button>}</li>
    })}</ul></div>}
    {quality.blocked_reason && <p role="alert" className="text-sm text-amber-800">{quality.blocked_reason}</p>}
    {!quality.is_current && !currentUnavailable && data.is_baseline && resultAvailable && <p className="text-sm text-amber-800">판정 결과에 따라 현재 비교 기준이 해제될 수 있어요.</p>}
    {!quality.is_current && !currentUnavailable && <button ref={assessButton} className={`${styles.secondaryButton} min-h-11 !text-sm justify-self-start`} disabled={busy || assessing || needsRefresh || !resultAvailable} onClick={() => void save()}>{assessing ? '판정 중…' : compatiblePriorPass ? '새 정책으로 판정하기' : qualityStale ? '결과 다시 판정하기' : '결과 판정하기'}</button>}
    {hasAnswerDrafts && <p className="text-sm text-amber-800">작성 중인 답변은 결과에 반영되지 않았어요. 먼저 저장해 주세요.</p>}
    {quality.history.length > 0 && <details><summary className="cursor-pointer text-sm font-semibold">결과 확인 이력 · {quality.history.length}건</summary><ol className="mt-3 grid gap-3">{quality.history.map((item) => <li key={item.id} className="rounded-xl bg-slate-50 p-3 text-sm"><p>{labels[item.status]} · {item.policy.definition.version} · {item.assessed_by} · {new Date(item.created_at).toLocaleString('ko-KR')}</p><p className="break-all text-xs">판정 근거 ID: {item.input_sha256}</p><ul>{item.reasons.map((reason, index) => <li key={index}>{reason.case_id ? `${reason.case_id}: ` : ''}{reason.message}</li>)}</ul></li>)}</ol></details>}
    </div>
    </section>
    <p role="status" aria-atomic="true" className="sr-only">{announcement}</p>
    {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
  </section>
}
