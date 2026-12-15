import { reviewQuality, type EvaluationReview } from '../../../data/ops/opsApi'
import { workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'

const labels = { NOT_EVALUATED: '확인 전', NEEDS_REVIEW: '확인 필요', FAIL: '불합격', PASS: '합격' }
const readableReasons = new Map([
  ['FIXTURE_REVIEW_REQUIRED', '이전 판정 정책에서 평가 기준 확인을 요구했어요.'],
  ['CASE_REVIEW_REQUIRED', '답변을 아직 확인하지 않았거나 판단을 보류했어요.'],
  ['CASE_UNSUITABLE', '답변에 문제가 있다고 확인했어요.'],
  ['STATUS_MISMATCH', '답변했는지 또는 보류했는지가 평가 기준과 달라요.'],
  ['EXPECTED_CITATION_MISSING', '답변에 표시해야 할 공고 근거가 빠졌어요.'],
])
const questionReasonCodes = new Set(['CASE_REVIEW_REQUIRED', 'CASE_UNSUITABLE', 'STATUS_MISMATCH', 'EXPECTED_CITATION_MISSING'])

export function QualityResultPanel({ data, suitableCount, navigationDisabled, hasAnswerDrafts, needsRefresh, onNavigate }: {
  data: EvaluationReview; suitableCount: number; navigationDisabled: boolean; hasAnswerDrafts: boolean; needsRefresh: boolean
  onNavigate: (target: string) => void
}) {
  const quality = data.quality
  const cases = data.material?.cases ?? []
  const resultAvailable = !!cases.length && !!quality?.input_sha256
  const result = reviewQuality(quality)
  const current = result.current ?? result.preview
  const qualityStatus = needsRefresh ? '다시 확인 필요'
    : !resultAvailable || result.invalid ? '확인 불가'
    : result.compatible ? '이전 정책 합격 유지'
    : current ? labels[current.status] : quality?.history.length ? '다시 확인 필요' : '확인 전'
  const matched = cases.filter((item) => item.answer_status === item.expected_status).length
  const required = cases.filter((item) => item.expected_citation_orders.length > 0)
  const cited = required.filter((item) => item.expected_citation_orders.every((order) => item.cited_orders.includes(order))).length
  const checks = [
    ['질문별 검토', `${suitableCount} / ${cases.length}개 적합`],
    ['답변 상태', `${matched} / ${cases.length}개 일치`],
    ['필수 근거 인용', required.length ? `${cited} / ${required.length}개 충족` : '필수 인용 없음'],
  ]
  return <div id="quality-review" tabIndex={-1} style={{ scrollMarginTop: 'calc(var(--workspace-header-h, 0px) + 1rem)' }}
    className="grid min-w-0 gap-3 rounded-xl bg-surface-muted p-4 text-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary">
    <div className="flex flex-wrap items-center gap-2">
      <strong>품질 판정</strong>
      <span className={`${workspaceTagClassName(qualityStatus === '합격' || qualityStatus === '이전 정책 합격 유지' ? 'ok' : qualityStatus === '불합격' ? 'danger' : 'info')} !text-sm`}>{qualityStatus}</span>
    </div>
    {resultAvailable && !needsRefresh && <dl className="grid gap-3 sm:grid-cols-3">
      {checks.map(([label, value]) => <div key={label}><dt className="text-ink-muted">{label}</dt><dd className="mt-1 font-bold">{value}</dd></div>)}
    </dl>}
    {needsRefresh ? <p className="text-amber-800">최신 검토 기록을 다시 불러온 뒤 결과를 확인해 주세요.</p>
      : !resultAvailable ? <p className="text-amber-800">판정할 질문이나 자료를 확인할 수 없어요.</p>
      : result.invalid ? <p className="text-amber-800">결과 기록을 확인할 수 없어요. 검토를 다시 불러와 주세요.</p>
      : result.compatible ? <p>이전 정책의 합격 결과는 유지됩니다.</p>
      : result.preview ? <p>기존 검토를 현재 기준으로 계산한 결과예요. 최종 승인할 때 판정 기록도 함께 저장해요.</p>
      : !current && <p>질문별 검토를 저장하면 자동으로 품질을 판정해요.</p>}
    {current && resultAvailable && !needsRefresh && current.status === 'NEEDS_REVIEW' && current.reasons.length === 0 && <p role="alert" className="text-sm text-amber-800">확인할 내용을 불러오지 못했어요. 검토를 새로고침해 주세요.</p>}
    {current && resultAvailable && !needsRefresh && current.reasons.length > 0 && <div className="grid gap-2 text-sm"><p className="font-semibold">{current.status === 'NEEDS_REVIEW' ? '판정은 끝났지만 확인할 내용이 남았어요.' : '결과 이유'}</p><ul className="grid gap-3">{current.reasons.map((reason, index) => {
      const target = questionReasonCodes.has(reason.code) && reason.case_id && data.material?.cases.some((item) => item.case_id === reason.case_id) ? `case-review-${reason.case_id}` : null
      const shownEarlier = target && current.reasons.slice(0, index).some((previous) => previous.case_id === reason.case_id && questionReasonCodes.has(previous.code))
      return <li key={`${reason.code}-${reason.case_id}-${index}`} className="grid justify-items-start gap-1"><p>{reason.case_id ? `${reason.case_id}: ` : ''}{readableReasons.get(reason.code) ?? reason.message}</p>{target && !shownEarlier && <button type="button" className="min-h-11 rounded-md text-left font-semibold text-brand-primary underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary disabled:cursor-not-allowed disabled:opacity-60" disabled={navigationDisabled} onClick={() => onNavigate(target)}>{reason.case_id} 답변 확인하기</button>}</li>
    })}</ul></div>}
    {quality?.blocked_reason && <p role="alert" className="text-amber-800">{quality.blocked_reason}</p>}
    {hasAnswerDrafts && <p className="text-sm text-amber-800">작성 중인 답변은 결과에 반영되지 않았어요. 먼저 저장해 주세요.</p>}
    {quality && quality.history.length > 0 && <details><summary className="cursor-pointer text-sm font-semibold">결과 확인 이력 · {quality.history.length}건</summary><ol className="mt-3 grid gap-3">{quality.history.map((item) => <li key={item.id} className="rounded-xl bg-slate-50 p-3 text-sm"><p>{labels[item.status]} · {item.policy.definition.version} · {item.assessed_by} · {new Date(item.created_at).toLocaleString('ko-KR')}</p><p className="break-all text-xs">판정 근거 ID: {item.input_sha256}</p><ul>{item.reasons.map((reason, index) => <li key={index}>{reason.case_id ? `${reason.case_id}: ` : ''}{reason.message}</li>)}</ul></li>)}</ol></details>}
  </div>
}
