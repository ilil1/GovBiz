import { useId, type Ref } from 'react'
import type { EvaluationCatalog } from '../../../data/ops/opsApi'
import { workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'
import { EvaluationHelp } from './EvaluationHelp'
import { MonitoringHelp } from './MonitoringHelp'

const categories = [
  { id: 'quality', label: '실제 품질 평가용', description: '공고 내용을 미리 보여주고 답변을 확인합니다.' },
  { id: 'development', label: '개발 검증용', description: '가상 자료로 채점·연동·오류 처리를 확인합니다. 실제 공고의 품질을 대표하지 않습니다.' },
  { id: 'historical', label: '과거 자료', description: '이전 자료 버전이나 저장 기록을 비교·재현합니다.' },
] as const

export function EvaluationDatasetPicker({ datasets, value, disabled, onChange, headingRef }: {
  datasets: EvaluationCatalog['datasets']; value: string; disabled: boolean; onChange: (value: string) => void; headingRef?: Ref<HTMLHeadingElement>;
}) {
  const id = useId()
  const available = datasets
  const selected = available.find((dataset) => dataset.id === value)
  const guide = selected?.selection_guide
  // 발행된 자료의 스냅샷은 유지하고 관리 자료의 기존 정형 설명만 화면에서 정리한다.
  const managed = !!selected && /^managed-[a-f0-9]{32}-v[1-9][0-9]{0,8}$/.test(selected.id)
  const material = managed && guide?.material === '관리자 입력 원문·질문·채점 조건과 비교용 저장 답변입니다.'
    ? '관리자가 입력한 공고 내용·질문·답변 확인 기준과 비교용 답변입니다.' : guide?.material
  const limitations = managed && guide?.limitations === '출처 URL을 자동 수집하지 않습니다. 등록 자체는 사람 검토 승인이나 실제 모델 실행 기록이 아닙니다. 검색 품질은 평가하지 않습니다.'
    ? '직접 입력한 비교 답변은 AI 실행 결과가 아닙니다.' : guide?.limitations
  const category = categories.find((item) => item.id === guide?.category)
  const scope = selected?.evaluation_scope === 'fixed-answer-context-only'
    ? { label: '답변 확인', description: 'AI에게 미리 고른 공고 내용을 보여준 뒤 답변을 확인합니다.' }
    : null
  const groups = categories.map((item) => ({ ...item, datasets: available.filter((dataset) => dataset.selection_guide?.category === item.id) }))
  const unclassified = available.filter((dataset) => !dataset.selection_guide)
  const unavailable = available.filter((dataset) => dataset.unavailable_reason)
  const option = (dataset: EvaluationCatalog['datasets'][number]) => <option key={dataset.id} value={dataset.id} disabled={!!dataset.unavailable_reason}>
    {dataset.selection_guide ? `${dataset.selection_guide.title} · ${dataset.case_ids.length}문제` : dataset.label}{dataset.unavailable_reason ? ' · 현재 선택 불가' : ''}
  </option>

  return <div className="grid min-w-0 gap-3 border-t border-line pt-5 md:col-span-2">
    <EvaluationHelp compactTitle label="평가 자료 선택" title={<h3 ref={headingRef} tabIndex={-1} className="text-lg font-bold leading-snug sm:text-xl focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary">1. 평가 자료 선택</h3>}>
      <div className="grid gap-3">
          <h4 className="text-base font-semibold text-ink">어떤 자료를 골라야 하나요?</h4>
          <p className="text-ink-muted">평가 자료는 공고 내용, 질문, 답변을 확인할 기준을 묶어 둔 것입니다. 같은 질문이 여러 묶음에 포함될 수 있습니다. 모든 자료를 실행할 필요는 없습니다.</p>
          <ul aria-label="평가 자료 용도 안내" className="grid list-none gap-2 p-0 sm:grid-cols-3">
            {groups.filter((group) => group.datasets.length > 0).map((group) => <li key={group.id} className={`min-w-0 rounded-xl border p-3 ${category?.id === group.id ? 'border-brand-primary bg-brand-soft' : 'border-line bg-surface-muted'}`}>
              <p className="font-semibold">{group.label} <span className="ml-1 font-normal text-ink-muted">{group.datasets.length}개</span></p>
              <p className="mt-1 text-ink-muted">{group.description}</p>
            </li>)}
          </ul>
          {unclassified.length > 0 && <p className="text-ink-muted">분류 확인 필요 {unclassified.length}개 · 용도 설명이 없는 자료도 전체 개수에 포함됩니다.</p>}
          <details className="min-w-0 rounded-lg border border-line">
            <summary className="min-h-11 cursor-pointer px-3 py-2 font-semibold focus-visible:outline-2 focus-visible:outline-brand-primary">등록 자료 구성 보기</summary>
            <div className="min-w-0 px-3 pb-3">
              <table className="w-full border-collapse text-left text-sm leading-6 [overflow-wrap:anywhere]">
                <caption className="sr-only">등록된 평가 자료 구성</caption>
                <thead className="sr-only sm:not-sr-only"><tr className="border-b border-line text-ink-muted"><th scope="col" className="w-1/3 py-2 pr-4 font-semibold">자료 이름</th><th scope="col" className="py-2 pr-4 font-semibold">용도</th><th scope="col" className="py-2 pr-4 font-semibold">사례 수</th><th scope="col" className="py-2 font-semibold">평가 목적</th></tr></thead>
                <tbody className="block sm:table-row-group">{available.map((dataset) => <tr key={dataset.id} className="block border-b border-line py-3 last:border-0 sm:table-row"><th scope="row" className="block pb-1 text-left font-semibold sm:table-cell sm:py-3 sm:pr-4 sm:align-top">{dataset.selection_guide?.title ?? dataset.label}</th><td className="block text-ink-muted sm:table-cell sm:py-3 sm:pr-4 sm:align-top"><span aria-hidden="true" className="font-semibold sm:hidden">용도: </span><span>{categories.find((item) => item.id === dataset.selection_guide?.category)?.label ?? '분류 확인 필요'}</span></td><td className="block text-ink-muted sm:table-cell sm:py-3 sm:pr-4 sm:align-top"><span aria-hidden="true" className="font-semibold sm:hidden">사례 수: </span><span>{dataset.case_ids.length}개</span></td><td className="block text-ink-muted sm:table-cell sm:py-3 sm:align-top"><span aria-hidden="true" className="font-semibold sm:hidden">평가 목적: </span><span>{dataset.selection_guide?.purpose ?? '용도 설명이 제공되지 않았습니다.'}</span></td></tr>)}</tbody>
              </table>
            </div>
          </details>
      </div>
    </EvaluationHelp>
    <label htmlFor={id} className="sr-only">평가 자료</label>
    <select id={id} className="min-h-11 w-full min-w-0 rounded-xl border border-line bg-white px-3 text-base focus:outline-2 focus:outline-brand-primary"
      value={value} disabled={disabled} onChange={(event) => onChange(event.target.value)}>
      <option value="" disabled>평가 자료를 선택하세요</option>
      {groups.filter((group) => group.datasets.length > 0).map((group) => <optgroup key={group.id} label={group.label}>{group.datasets.map(option)}</optgroup>)}
      {unclassified.length > 0 && <optgroup label="분류 확인 필요">{unclassified.map(option)}</optgroup>}
    </select>
    {available.length === 0 && <p role="status" className="text-sm text-ink-muted">선택할 평가 자료가 없습니다. 평가 자료 관리에서 자료를 게시해 주세요.</p>}
    {unavailable.length > 0 && <ul aria-label="현재 선택할 수 없는 평가 자료" className="grid gap-2 text-sm text-amber-800">
      {unavailable.map((item) => <li key={item.id}><strong>{item.selection_guide?.title ?? item.label}:</strong> {item.unavailable_reason}</li>)}
    </ul>}
    {selected && <section aria-label="선택한 평가 자료 설명" aria-live="polite" className="min-w-0 rounded-xl border border-line p-4 text-sm leading-6">
      <MonitoringHelp compact label="선택한 평가 자료" title={<div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1"><span className={workspaceTagClassName('info')}>{category?.label ?? '분류 확인 필요'}</span><h4 className="min-w-0 text-base font-bold break-words text-ink">{guide?.title ?? selected.label}</h4><span className="text-ink-muted">질문 {selected.case_ids.length}개</span></div>}>
        <div tabIndex={0} aria-label="선택한 평가 자료 도움말 내용" className="grid gap-3 text-ink-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary">
            <h5 className="text-base font-semibold text-ink">사용 자료와 평가 범위</h5>
            {guide && <dl className="grid gap-3"><div><dt className="font-semibold text-ink">사용 자료</dt><dd className="mt-1">{material}</dd></div><div><dt className="font-semibold text-ink">평가 범위와 한계</dt><dd className="mt-1">{limitations}</dd></div></dl>}
            <p>v1·v2·v3는 자료의 수정 버전이며, H01 같은 표시는 질문 번호입니다.</p>
        </div>
      </MonitoringHelp>
      {scope && <p className="text-ink-muted"><strong className="text-ink">{scope.label}:</strong> {scope.description}</p>}
      {guide ? <p className="mt-2 text-ink-muted"><strong className="text-ink">평가 목적:</strong> {guide.purpose}</p> : <p className="mt-2 text-ink-muted">이 자료의 용도 설명이 아직 제공되지 않았습니다. 자료 이름만으로 실제 품질 평가용인지 판단하지 마세요.</p>}
    </section>}
  </div>
}
