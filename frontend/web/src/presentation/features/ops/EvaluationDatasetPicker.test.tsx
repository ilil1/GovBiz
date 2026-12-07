// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { getEvaluationCatalog, type EvaluationCatalog } from '../../../data/ops/opsApi'
import { EvaluationDatasetPicker } from './EvaluationDatasetPicker'
import registeredJson from '../../../../../../packages/govbiz-evaluation-contracts/src/govbiz_evaluation_contracts/capture_catalog.json?raw'

type Dataset = EvaluationCatalog['datasets'][number]
let datasets: Dataset[]

beforeAll(async () => {
  const registered = JSON.parse(registeredJson) as Dataset[]
  const response = { datasets: registered.filter((item) => !item.evaluation_scope || item.evaluation_scope === 'fixed-answer-context-only').map((item) => ({
    id: item.id, label: item.label, case_ids: item.case_ids, selection_guide: item.selection_guide,
    evaluation_scope: item.evaluation_scope ?? 'fixed-answer-context-only', fixture: item.fixture,
    captures: item.captures.map(({ id, label }) => ({ id, label })), baseline: null, live_config: null,
    execution_profiles: { replay: 'a'.repeat(64), live: null },
  })) }
  // Repository registration is normalized to the public API contract; no server or model is called.
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(response), { headers: { 'Content-Type': 'application/json' } })))
  try { datasets = (await getEvaluationCatalog()).datasets }
  finally { vi.unstubAllGlobals() }
})
afterEach(cleanup)

const mount = (items = datasets, value = items[0]?.id ?? '', disabled = false, onChange = vi.fn()) =>
  render(<EvaluationDatasetPicker datasets={items} value={value} disabled={disabled} onChange={onChange} />)
const showComposition = () => {
  const guide = screen.getByRole('button', { name: '평가 자료 선택 도움말' })
  if (guide.getAttribute('aria-expanded') !== 'true') fireEvent.click(guide)
  fireEvent.click(screen.getByText('등록 자료 구성 보기'))
  return within(screen.getByRole('table', { name: '등록된 평가 자료 구성' }))
}
const showGuide = () => fireEvent.click(screen.getByRole('button', { name: '평가 자료 선택 도움말' }))

function expectInlineHelp(button: HTMLElement) {
  const panelId = button.getAttribute('aria-controls')
  expect(panelId).toBeTruthy()
  const panel = document.getElementById(panelId!)!
  expect(panel).toBeTruthy()
  expect(button.parentElement?.nextElementSibling).toBe(panel)
  expect(panel.className).not.toMatch(/(?:^|\s)(?:absolute|fixed|overflow-y-auto)(?:\s|$)/)
  expect(panel.className).not.toMatch(/(?:^|\s)max-h-/)
  return panel
}

describe('평가 자료 선택 안내', () => {
  it('현재 선택 가능한 자료만 용도와 사례 수를 보여준다', () => {
    mount()
    const select = screen.getByRole('combobox', { name: '평가 자료' })
    const guideButton = screen.getByRole('button', { name: '평가 자료 선택 도움말' })
    expect(select).toHaveProperty('value', datasets[0].id)
    expect(guideButton.parentElement?.contains(screen.getByRole('heading', { name: '1. 평가 자료 선택' }))).toBe(true)
    expect(guideButton.getAttribute('aria-expanded')).toBe('false')
    showGuide()
    expect(guideButton.getAttribute('aria-expanded')).toBe('true')
    expectInlineHelp(guideButton)
    const cards = within(screen.getByRole('list', { name: '평가 자료 용도 안내' })).getAllByRole('listitem')
    expect(cards.map((card) => card.querySelector('p')?.textContent)).toEqual(['실제 품질 평가용 1개', '개발 검증용 1개', '과거 자료 2개'])
    expect(screen.getByText(/같은 질문이 여러 묶음에 포함될 수 있습니다/)).toBeTruthy()
    expect(screen.getByText(/모든 자료를 실행할 필요는 없습니다/)).toBeTruthy()
    expect(screen.getByText(/공고 내용을 미리 보여주고 답변을 확인합니다/)).toBeTruthy()

    const table = showComposition()
    const available = datasets
    expect(table.getAllByRole('row')).toHaveLength(available.length + 1)
    available.forEach((dataset) => {
      const row = within(table.getByRole('rowheader', { name: dataset.selection_guide!.title }).closest('tr')!)
      expect(row.getByText(`${dataset.case_ids.length}개`)).toBeTruthy()
      expect(row.getByText(dataset.selection_guide!.purpose)).toBeTruthy()
    })
  })

  it('서버 목록의 개수가 달라지면 전체·분류 개수를 갱신하고 선택을 자동 변경하지 않는다', () => {
    const onChange = vi.fn()
    const view = mount(datasets, datasets[0].id, false, onChange)
    const subset = datasets.slice(0, 2)
    view.rerender(<EvaluationDatasetPicker datasets={subset} value={datasets[0].id} disabled={false} onChange={onChange} />)
    showGuide()
    const cards = within(screen.getByRole('list', { name: '평가 자료 용도 안내' })).getAllByRole('listitem')
    expect(cards.map((card) => card.querySelector('p')?.textContent)).toEqual(['개발 검증용 1개', '과거 자료 1개'])
    expect(screen.getByRole('combobox', { name: '평가 자료' })).toHaveProperty('value', datasets[0].id)
    expect(showComposition().getAllByRole('row')).toHaveLength(3)
    expect(onChange).not.toHaveBeenCalled()
  })

  it('게시된 관리 자료만 있으면 빈 이전 자료 분류를 표시하지 않는다', () => {
    const source = datasets.find((item) => item.selection_guide?.category === 'quality')!
    const managed = { ...source, id: `managed-${'a'.repeat(32)}-v1` }
    mount([managed], managed.id)
    showGuide()
    const cards = within(screen.getByRole('list', { name: '평가 자료 용도 안내' })).getAllByRole('listitem')
    expect(cards.map((card) => card.querySelector('p')?.textContent)).toEqual(['실제 품질 평가용 1개'])
    expect(screen.queryByText(/개발 검증용/)).toBeNull()
    expect(screen.queryByText(/과거 자료/)).toBeNull()
    expect(screen.getByRole('combobox', { name: '평가 자료' })).toHaveProperty('value', managed.id)
  })

  it('선택할 자료가 없으면 게시가 필요하다고 안내한다', () => {
    mount([], '')
    expect(screen.getByRole('status').textContent).toContain('평가 자료 관리에서 자료를 게시해 주세요')
  })

  it.each([undefined, null])('용도 설명이 %s인 자료도 전체 수·선택 목록·구성 표에서 누락하지 않는다', (guide) => {
    const unknown = { ...datasets[0], id: 'unclassified-material', label: '새로 등록된 설명 없는 자료', selection_guide: guide, case_ids: ['N01', 'N02'] }
    mount([...datasets, unknown], unknown.id)
    showGuide()
    expect(screen.getByText(/분류 확인 필요 1개 · 용도 설명이 없는 자료도 전체 개수에 포함/)).toBeTruthy()
    const select = screen.getByRole('combobox', { name: '평가 자료' })
    expect(select).toHaveProperty('value', unknown.id)
    expect(within(select).getByRole('group', { name: '분류 확인 필요' })).toBeTruthy()
    expect(within(select).getByRole('option', { name: unknown.label })).toBeTruthy()
    const selected = within(screen.getByRole('region', { name: '선택한 평가 자료 설명' }))
    expect(selected.getByRole('heading', { name: unknown.label })).toBeTruthy()
    expect(selected.getByText(/자료 이름만으로 실제 품질 평가용인지 판단하지 마세요/)).toBeTruthy()
    expect(selected.getByText('질문 2개')).toBeTruthy()
    const table = showComposition()
    expect(table.getAllByRole('row')).toHaveLength(datasets.length + 2)
    const row = within(table.getByRole('rowheader', { name: unknown.label }).closest('tr')!)
    expect(row.getByText('분류 확인 필요')).toBeTruthy()
    expect(row.getByText('용도 설명이 제공되지 않았습니다.')).toBeTruthy()
  })

  it('현재 선택과 비활성 상태를 유지하고 설명 펼치기로 실행이나 자료 변경을 하지 않는다', () => {
    const selected = datasets.find((item) => item.selection_guide?.category === 'quality')!
    const onChange = vi.fn()
    mount(datasets, selected.id, true, onChange)
    const select = screen.getByRole('combobox', { name: '평가 자료' })
    expect(select).toHaveProperty('disabled', true)
    expect(select).toHaveProperty('value', selected.id)
    showComposition()
    expect(select).toHaveProperty('disabled', true)
    expect(select).toHaveProperty('value', selected.id)
    expect(onChange).not.toHaveBeenCalled()
    const explanation = within(screen.getByRole('region', { name: '선택한 평가 자료 설명' }))
    const detailButton = explanation.getByRole('button', { name: '선택한 평가 자료 도움말' })
    const categoryLabel = explanation.getByText('실제 품질 평가용')
    const title = explanation.getByRole('heading', { name: selected.selection_guide!.title })
    const questionCount = explanation.getByText(`질문 ${selected.case_ids.length}개`)
    expect(categoryLabel.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(title.compareDocumentPosition(questionCount) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(questionCount.compareDocumentPosition(detailButton) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(detailButton.getAttribute('aria-expanded')).toBe('false')
    expect(explanation.getByText(selected.selection_guide!.purpose)).toBeTruthy()
    expect(explanation.queryByText(/여러 공고 중 알맞은 공고를 찾는 능력은 확인하지 않습니다/)).toBeNull()
    fireEvent.click(detailButton)
    expect(detailButton.getAttribute('aria-expanded')).toBe('true')
    const popup = document.getElementById(detailButton.getAttribute('aria-controls')!)!
    expect(popup.parentElement).toBe(document.body)
    expect(popup.className).toContain('overflow-auto')
    expect(within(popup).getByText(selected.selection_guide!.material)).toBeTruthy()
    expect(within(popup).getByText(selected.selection_guide!.limitations)).toBeTruthy()
    expect(within(popup).getByText(/v1·v2·v3는 자료의 수정 버전이며/)).toBeTruthy()
    expect(within(popup).getByLabelText('선택한 평가 자료 도움말 내용').tabIndex).toBe(0)
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(detailButton.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(detailButton)
    expect(screen.queryByText(selected.selection_guide!.material)).toBeNull()
    expect(explanation.getByText(selected.selection_guide!.purpose)).toBeTruthy()
    expect(onChange).not.toHaveBeenCalled()
  })

  it('답변 평가 범위를 설명한다', () => {
    const fixed = { ...datasets[0], evaluation_scope: 'fixed-answer-context-only' }
    mount([fixed], fixed.id)
    const selected = () => within(screen.getByRole('region', { name: '선택한 평가 자료 설명' }))
    expect(selected().getByText('답변 확인:')).toBeTruthy()
    expect(selected().getByText(/AI에게 미리 고른 공고 내용을 보여준 뒤 답변을 확인합니다/)).toBeTruthy()
    expect(selected().queryByText(/여러 공고 중 알맞은 공고를 찾는 능력은 확인하지 않습니다/)).toBeNull()

  })

  it('발행된 관리 자료의 정형 설명만 표시할 때 정리하고 원본과 다른 자료는 유지한다', () => {
    const originalMaterial = '관리자 입력 원문·질문·채점 조건과 비교용 저장 답변입니다.'
    const originalLimitations = '출처 URL을 자동 수집하지 않습니다. 등록 자체는 사람 검토 승인이나 실제 모델 실행 기록이 아닙니다. 검색 품질은 평가하지 않습니다.'
    const guide = { ...datasets[0].selection_guide!, material: originalMaterial, limitations: originalLimitations }
    const managed = { ...datasets[0], id: `managed-${'a'.repeat(32)}-v1`, selection_guide: guide }
    const other = { ...datasets[0], id: 'other', selection_guide: guide }
    const view = mount([managed, other], managed.id)
    fireEvent.click(screen.getByRole('button', { name: '선택한 평가 자료 도움말' }))
    expect(screen.getByText('관리자가 입력한 공고 내용·질문·답변 확인 기준과 비교용 답변입니다.')).toBeTruthy()
    expect(screen.getByText('직접 입력한 비교 답변은 AI 실행 결과가 아닙니다.')).toBeTruthy()
    expect(screen.queryByText(/출처 URL을 자동 수집하지 않습니다/)).toBeNull()
    expect(screen.queryByText(originalMaterial)).toBeNull()
    expect(screen.queryByText(originalLimitations)).toBeNull()
    expect(guide.material).toBe(originalMaterial)
    expect(guide.limitations).toBe(originalLimitations)

    view.rerender(<EvaluationDatasetPicker datasets={[managed, other]} value={other.id} disabled={false} onChange={vi.fn()} />)
    expect(screen.getByText(originalMaterial)).toBeTruthy()
    expect(screen.getByText(originalLimitations)).toBeTruthy()

    const custom = { ...managed, selection_guide: { ...guide, material: '사용자 안내 문구', limitations: '사용자가 작성한 범위' } }
    view.rerender(<EvaluationDatasetPicker datasets={[custom]} value={custom.id} disabled={false} onChange={vi.fn()} />)
    expect(screen.getByText('사용자 안내 문구')).toBeTruthy()
    expect(screen.getByText('사용자가 작성한 범위')).toBeTruthy()
  })

  it('사용자가 다른 자료를 선택한 경우에만 기존 변경 콜백을 호출한다', () => {
    const onChange = vi.fn()
    mount(datasets, datasets[0].id, false, onChange)
    const next = datasets.find((item) => item.selection_guide?.category === 'quality')!
    fireEvent.change(screen.getByRole('combobox', { name: '평가 자료' }), { target: { value: next.id } })
    expect(onChange).toHaveBeenCalledExactlyOnceWith(next.id)
  })
})
