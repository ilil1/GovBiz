import { hasCompatiblePriorPass, type EvaluationReview } from '../../../data/ops/opsApi'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'

// Navigation only. The existing API remains responsible for approval and promotion.
export function EvaluationReviewProgress({ data, hasDrafts, draftCaseId, disabled, onNavigate }: {
  data: EvaluationReview; hasDrafts: boolean; draftCaseId?: string; disabled: boolean; onNavigate: (target: string) => void
}) {
  const material = data.material
  const quality = data.quality
  if (disabled) return null
  if (!material?.cases.length || !quality || !quality.input_sha256) return <section aria-label="검토 진행 안내" className="rounded-xl bg-slate-50 p-4 text-sm">
    <h3 className="font-semibold">검토 상태를 확인할 수 없어요</h3>
    <p>검토 자료와 결과를 확인해 주세요.</p>
  </section>
  const cases = material.cases.map((item) => {
    const review = data.case_reviews.find((row) => row.case_id === item.case_id)
    const current = review?.capture_sha256 === material.capture_sha256
      && review?.fixture_sha256 === material.fixture_sha256 && review?.rubric_version === data.rubric.version
    return { id: item.case_id, question: item.question, reviewed: !!current, suitable: current && review.decision === 'SUITABLE',
      state: current ? { SUITABLE: '문제없음', UNSUITABLE: '문제 있음', DEFERRED: '판단 보류' }[review.decision] : review ? '다시 확인 필요' : '확인 전' }
  })
  const reviewedCount = cases.filter((item) => item.reviewed).length
  const remaining = cases.filter((item) => !item.suitable)
  const unsuitable = cases.some((item) => item.state === '문제 있음')
  // '문제 있음'도 검토를 마친 판단이다. 판정에서 불합격으로 반영한다.
  const pending = [...cases.filter((item) => !item.reviewed), ...cases.filter((item) => item.state === '판단 보류')]
  const resultInvalid = quality.is_current
    ? !quality.history.some((item) => item.id === quality.current_id && item.status === quality.status && item.input_sha256 === quality.input_sha256)
    : quality.history.length === 0 && quality.status !== 'NOT_EVALUATED'
  const compatiblePriorPass = hasCompatiblePriorPass(quality)
  const qualityPassed = !resultInvalid && (quality.is_current ? quality.status === 'PASS' : compatiblePriorPass)
  const baselineCurrent = data.is_baseline && !data.baseline_requires_review && data.can_promote
    && remaining.length === 0 && data.approval_current && qualityPassed
  const latestReview = data.reviews[0]
  const steps = [
    { label: '현재 자료로 검토한 질문', value: `${reviewedCount} / ${cases.length}개` },
    { label: '문제없는 답변', value: `${cases.length - remaining.length} / ${cases.length}개` },
    { label: '전체 답변 결과', value: resultInvalid ? '확인 불가' : quality.is_current ? { PASS: '합격', FAIL: '불합격', NEEDS_REVIEW: '확인 필요', NOT_EVALUATED: '확인 전' }[quality.status] : compatiblePriorPass ? '이전 정책 합격 유지' : quality.history.length ? '다시 판정 필요' : '확인 전' },
    { label: '전체 검토 (비교 기준 설정용)', value: data.approval_current ? '승인 완료' : latestReview?.decision === 'CHANGES_REQUESTED' ? '저장된 기록: 수정 필요' : latestReview?.decision === 'APPROVED' ? '다시 확인 필요' : '승인 전' },
    { label: '비교 기준 (선택)', value: baselineCurrent ? '지정됨' : data.is_baseline ? '다시 확인 필요' : '지정 전' },
  ]
  const next = hasDrafts ? { title: '작성 중인 답변을 저장해 주세요', description: '작성한 내용을 확인하고 저장해 주세요.', target: draftCaseId ? `case-review-${draftCaseId}` : null, label: '작성 중인 답변으로 이동' }
    : pending.length ? { title: pending[0].state === '확인 전' ? '확인할 답변이 남아 있어요' : '답변을 다시 확인해 주세요', description: pending[0].state === '확인 전' ? '공고 내용과 답변을 비교한 뒤 결과를 저장해 주세요.' : `이전에 저장한 상태: ${pending[0].state}. 공고 내용과 답변을 다시 확인해 주세요.`, target: `case-review-${pending[0].id}`, label: '답변 확인하기' }
    : resultInvalid ? { title: '결과 기록을 확인할 수 없어요', description: '검토를 새로고침해 주세요.', target: 'quality-review', label: '결과 확인하기' }
    : !qualityPassed && (!quality.is_current || quality.status === 'NOT_EVALUATED') && data.is_baseline ? { title: '비교 기준을 다시 확인해 주세요', description: '비교 기준을 계속 사용하려면 전체 결과를 다시 판정해 주세요.', target: 'quality-review', label: '전체 답변 결과로 이동' }
    : !qualityPassed && (!quality.is_current || quality.status === 'NOT_EVALUATED') && unsuitable ? { title: '문제가 있는 답변이 있어요', description: '필요하면 전체 비교에서 답변 결과를 판정할 수 있어요.', target: 'quality-review', label: '전체 답변 결과 보기 (선택)' }
    : !qualityPassed && (!quality.is_current || quality.status === 'NOT_EVALUATED') ? quality.history.length
      ? { title: '답변 검토를 마쳤어요', description: '검토 내용이 바뀌었어요. 전체 비교에서 결과를 다시 판정할 수 있어요.', target: 'quality-review', label: '전체 답변 결과 보기 (선택)' }
      : { title: '답변 검토를 마쳤어요', description: '비교 기준으로 지정하려면 전체 비교에서 결과를 판정해 주세요.', target: 'quality-review', label: '전체 답변 결과 보기 (선택)' }
    : !qualityPassed && quality.status !== 'PASS' ? { title: '전체 답변 결과에서 확인할 내용이 있어요', description: '판정 이유를 확인하고 필요한 내용을 다시 살펴봐 주세요.', target: 'quality-review', label: '판정 이유 보기' }
    : !data.is_baseline && data.can_promote ? { title: '검토가 끝났어요', description: '필요하면 이 결과를 다음 평가의 비교 기준으로 사용할 수 있어요. 선택 사항이에요.', target: 'overall-review', label: '비교 기준 설정 확인하기' }
    : data.is_baseline && !baselineCurrent ? { title: '검토가 끝났어요', description: '기존 비교 기준의 상태를 확인해 주세요.', target: 'overall-review', label: '비교 기준 상태 확인하기' }
    : !data.approval_current && data.can_approve ? { title: '결과 판정을 마쳤어요', description: '다음 평가와 비교하려면 전체 검토를 진행하세요. 선택 사항이에요.', target: 'overall-review', label: '전체 검토 보기' }
    : { title: '검토가 끝났어요', description: baselineCurrent ? '이 결과는 다음 평가의 비교 기준으로 지정되어 있어요.' : '검토와 전체 답변 결과를 확인했어요.', target: null, label: '' }
  return <section aria-label="검토 진행 안내" className="grid gap-2 rounded-xl border border-line bg-white px-4 py-3 text-sm">
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1"><h3 className="text-base font-bold">{next.title}</h3><span className="text-xs font-semibold text-ink-muted">현재 자료 검토 {reviewedCount} / {cases.length}개</span></div>
        {next.description && <p className="mt-1 leading-6 text-ink-muted">{next.description}</p>}
      </div>
      {next.target && <button type="button" className={`${styles.secondaryButton} min-h-11 !text-sm`} onClick={() => onNavigate(next.target!)}>{next.label}</button>}
    </div>
    <details className="group min-w-0">
      <summary className="flex min-h-9 cursor-pointer list-none items-center gap-2 font-semibold text-brand-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary [&::-webkit-details-marker]:hidden">
        <span>전체 검토 상태 보기</span><span aria-hidden="true" className="shrink-0 text-xs"><span className="group-open:hidden">+</span><span className="hidden group-open:inline">−</span></span>
      </summary>
      <div className="border-t border-line pb-2">
        <dl className="divide-y divide-line">{steps.map((step) => <div key={step.label} className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-start gap-3 py-3"><dt className="text-ink-muted">{step.label}</dt><dd className="text-right font-semibold">{step.value}</dd></div>)}</dl>
        {remaining.length > 0 && <div className="mt-3"><p className="font-semibold">문제가 있거나 확인이 필요한 질문</p><ul className="mt-2 grid gap-2">{remaining.map((item) => <li key={item.id} className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] gap-3"><span className="[overflow-wrap:anywhere]">{item.question}</span><span className="text-right text-ink-muted">{item.state}</span></li>)}</ul></div>}
      </div>
    </details>
  </section>
}
