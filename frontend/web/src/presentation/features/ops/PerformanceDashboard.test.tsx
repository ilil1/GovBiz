// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, useLocation } from 'react-router'
import { getPerformanceDashboard } from '../../../data/ops/opsApi'
import type { PerformanceDashboard as Dashboard, PerformancePoint } from '../../../data/ops/opsApi'
import { PerformanceDashboard } from './PerformanceDashboard'

// 검토 조회의 계약·오류·경쟁 응답은 DashboardReviewStatus.test.tsx에서 별도로 검증한다.
vi.mock('./DashboardReviewStatus', () => ({ DashboardReviewStatus: ({ runId }: { runId: string }) => <output aria-label="검토 대상 실행">{runId}</output> }))

const point = (id: string, measuredAt: string, value: number): PerformancePoint => ({
  run_id: id, source_run_id: null, mode: 'live', measured_at: measuredAt, evaluated_at: measuredAt,
  prompt_sha256: 'a'.repeat(64),
  generation_config_sha256: 'f'.repeat(64),
  values: { status: value, citation: 0, faithfulness: null, relevancy: null, latency: 1234, input_tokens: null, output_tokens: null },
  samples: { status: 6, citation: 2, faithfulness: null, relevancy: null, latency: null, input_tokens: null, output_tokens: null },
  coverage: { status: 'same-status-cases', citation: 'same-citation-cases', faithfulness: null, relevancy: null, latency: null, input_tokens: null, output_tokens: null },
})
const old = point('10000000-0000-4000-8000-000000000001', '2026-08-01T02:00:00Z', 1)
const latest = point('10000000-0000-4000-8000-000000000002', '2026-10-07T02:00:00Z', 0.5)
const data = (): Dashboard => ({
  as_of: '2026-10-07T03:00:00Z', configured_model: 'current-model',
  allowed_models: ['current-model', 'gpt-5.6-luna'],
  window: { limit: 200, loaded: 3, total: 3, truncated: false },
  states: { completed: 2, failed: 1, active: 0, cancelled: 0 },
  excluded: { replay: 1, incomplete: 0, unverifiable: 0, duplicate: 0 },
  series: [{ id: 'answer-series', dataset_id: 'answer', dataset_label: '공식 공고 답변 6건',
    model: 'current-model', scope: 'fixed-answer-context-only', fixture_sha256: 'b'.repeat(64),
    evaluator_version: 'c'.repeat(64), case_ids: ['H01', 'H02', 'H03', 'H04', 'H05', 'H06'],
    points: [old, latest],
  }],
})
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
function Location() { const location = useLocation(); return <output aria-label="현재 경로">{location.pathname}{location.search}</output> }
function mount(onExpired = vi.fn(), path = '/ops/dashboard') {
  return render(<MemoryRouter initialEntries={[path]}><PerformanceDashboard onExpired={onExpired} /><Location /></MemoryRouter>)
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('성능 대시보드', () => {
  it('질문 관련성의 측정값, 비교 불가와 도움말을 표시한다', async () => {
    const payload = data()
    payload.series[0].points = [{ ...latest, values: { ...latest.values, relevancy: 0.75 }, samples: { ...latest.samples, relevancy: 1 }, coverage: { ...latest.coverage, relevancy: 'judge-a:H01' } }]
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    const cards = within(await screen.findByRole('region', { name: '최근 성능 지표' }))
    const card = cards.getByRole('heading', { name: '질문 관련성' }).closest('article')!
    expect(within(card).getByText('75%')).toBeTruthy()
    expect(within(card).getByText('1개 사례 측정 / 전체 6개')).toBeTruthy()
    expect(within(card).getByText('비교 가능한 이전 측정 없음')).toBeTruthy()
    fireEvent.click(within(card).getByRole('button', { name: '질문 관련성 도움말' }))
    expect(screen.getByText(/필요한 내용을 빠짐없이 답했거나 사실에 맞는다는 보장은 없습니다/)).toBeTruthy()
  })
  it('기존 기록에 질문 관련성 측정값이 없으면 0%가 아닌 미측정으로 표시한다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(data())))
    mount()
    const card = within(await screen.findByRole('region', { name: '최근 성능 지표' })).getByRole('heading', { name: '질문 관련성' }).closest('article')!
    expect(within(card).getByText('미측정')).toBeTruthy()
    expect(within(card).queryByText('0%')).toBeNull()
  })
  it('측정된 AI 근거 충실도의 점수와 사례 수를 표시한다', async () => {
    const payload = data()
    const previous = { ...old, values: { ...old.values, faithfulness: 0.9 }, samples: { ...old.samples, faithfulness: 1 }, coverage: { ...old.coverage, faithfulness: 'judge-a:case-h01' } }
    const current = { ...latest, values: { ...latest.values, faithfulness: 0.75 }, samples: { ...latest.samples, faithfulness: 1 }, coverage: { ...latest.coverage, faithfulness: 'judge-b:case-h01' } }
    payload.series[0].points = [previous, current]
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    const cards = within(await screen.findByRole('region', { name: '최근 성능 지표' }))
    const card = cards.getByRole('heading', { name: '답변의 근거 충실도' }).closest('article')!
    expect(within(card).getByText('75%')).toBeTruthy()
    expect(within(card).getByText('1개 사례 측정 / 전체 6개')).toBeTruthy()
    expect(within(card).getByText('비교 가능한 이전 측정 없음')).toBeTruthy()
    fireEvent.click(within(card).getByRole('button', { name: '답변의 근거 충실도 도움말' }))
    expect(screen.getByText(/AI 평가자가 답변과 제공된 공고 내용/)).toBeTruthy()
  })
  it('통계 기준에서 성능 추이와 차이의 의미를 설명한다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(data())))
    mount()
    const inventory = within(await screen.findByRole('region', { name: '집계 기준' }))
    fireEvent.click(inventory.getByText('통계에 포함하는 기준'))
    expect(inventory.getByText('성능 변화 비교 기준')).toBeTruthy()
    expect(inventory.getByText(/같은 방식으로 답변을 평가했는지/)).toBeTruthy()
    expect(inventory.getByText(/이전 80%, 이번 90%라면 10%p 상승/)).toBeTruthy()
    expect(inventory.getByText(/직전 결과에 같은 지표의 값이 있고 실제로 측정된 사례도 같을 때만/)).toBeTruthy()
    expect(inventory.getByText(/측정하지 않은 지표는 0점으로 취급하지 않습니다/)).toBeTruthy()
  })

  it.each([
    { replay: 0, incomplete: 4, unverifiable: 0, duplicate: 0 },
    { replay: 2, incomplete: 0, unverifiable: 1, duplicate: 3 },
  ])('실측에서 제외한 기록의 의미와 실제 건수를 설명한다: %j', async (excluded) => {
    const payload = data()
    payload.excluded = excluded
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    const inventory = within(await screen.findByRole('region', { name: '집계 기준' }))
    fireEvent.click(inventory.getByText('통계에 포함하는 기준'))
    for (const [label, value, description] of [
      ['저장 응답 재평가', excluded.replay, '이전에 저장한 답변을 다시 평가하려는 기록'],
      ['미완료', excluded.incomplete, '실패하거나 취소된 평가도 여기에 포함될 수 있습니다'],
      ['실측 근거 확인 불가', excluded.unverifiable, '비교에 필요한 정보가 충분한지 확인할 수 없는 기록'],
      ['같은 실행 중복', excluded.duplicate, '같은 실행의 결과를 같은 조건으로 다시 정리하거나 복구해 중복 집계에서 제외한 기록'],
    ] as const) {
      const item = inventory.getByText(`${label} ${value}건`).closest('li')!
      expect(item.textContent).toContain(description)
      expect(item.textContent?.includes('현재 해당 기록은 없습니다.')).toBe(value === 0)
    }
    expect(inventory.getByText(/서로 다른 실행은 답변이 같아도 각각 집계합니다/)).toBeTruthy()
  })

  it('각 성능 지표의 도움말을 열고 닫아 의미와 해석 범위를 확인한다', async () => {
    const fetch = vi.fn(async () => json(data()))
    vi.stubGlobal('fetch', fetch)
    mount()
    const cards = await screen.findByRole('region', { name: '최근 성능 지표' })
    for (const [label, description] of [
      ['답변 상태 일치율', /답변 내용이 사실에 맞는지까지 평가하지는 않습니다/],
      ['근거 인용 재현율', /필요한 근거를 모두 인용했다는 뜻/],
    ] as const) {
      const card = within(cards).getByRole('heading', { name: label }).closest('article')!
      const help = within(card).getByRole('button', { name: `${label} 도움말` })
      const contentBefore = card.textContent
      expect(help.getAttribute('aria-expanded')).toBe('false')
      fireEvent.click(help)
      expect(help.getAttribute('aria-expanded')).toBe('true')
      expect(screen.getByText(description)).toBeTruthy()
      expect(card.textContent).toBe(contentBefore)
      fireEvent.keyDown(document, { key: 'Escape' })
      expect(help.getAttribute('aria-expanded')).toBe('false')
      expect(screen.queryByText(description)).toBeNull()
    }
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('조회 범위 설명은 도움말에서 열고 닫을 수 있다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(data())))
    mount()
    const help = await screen.findByRole('button', { name: '조회 범위 도움말' })
    expect(help.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText(/실시간 서비스 전체의 품질을 의미하지 않습니다/)).toBeNull()
    fireEvent.click(help)
    expect(help.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText(/실시간 서비스 전체의 품질을 의미하지 않습니다/)).toBeTruthy()
    fireEvent.click(help)
    expect(screen.queryByText(/실시간 서비스 전체의 품질을 의미하지 않습니다/)).toBeNull()
  })

  it('도움말은 화면 배치 밖에 표시되고 다른 도움말이나 Escape로 닫힌다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(data())))
    mount()
    const range = await screen.findByRole('button', { name: '조회 범위 도움말' })
    const latency = screen.getByRole('button', { name: '평균 답변 지연 도움말' })
    fireEvent.click(range)
    const explanation = screen.getByText(/실시간 서비스 전체의 품질을 의미하지 않습니다/)
    expect(explanation.closest('[id]')?.parentElement).toBe(document.body)
    expect(range.getAttribute('aria-describedby')).toBe(explanation.closest('[id]')?.id)
    fireEvent.pointerDown(latency)
    fireEvent.click(latency)
    expect(range.getAttribute('aria-expanded')).toBe('false')
    expect(latency.getAttribute('aria-expanded')).toBe('true')
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(latency.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(latency)
    fireEvent.click(range)
    fireEvent.pointerDown(document.body)
    expect(range.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(range)
    fireEvent.focusIn(screen.getByLabelText('측정 모델'))
    expect(range.getAttribute('aria-expanded')).toBe('false')
  })

  it('답변 지연을 초 단위와 측정 표본으로 표시하고 과거 미측정 사유를 안내한다', async () => {
    const payload = data()
    payload.series[0].points = [{ ...latest, samples: { ...latest.samples, latency: 4 } }]
    payload.series.push({ ...payload.series[0], id: 'legacy-latency', dataset_label: '시간 기록 없는 과거 평가',
      points: [{ ...old, values: { ...old.values, latency: null } }] })
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    const cards = await screen.findByRole('region', { name: '최근 성능 지표' })
    const card = within(cards).getByRole('heading', { name: '평균 답변 지연' }).closest('article')!
    expect(within(card).getByText('1.23')).toBeTruthy()
    expect(within(card).getByText('4개 답변 측정 / 전체 6개')).toBeTruthy()
    fireEvent.click(within(card).getByRole('button', { name: '평균 답변 지연 도움말' }))
    expect(screen.getByText(/전체 API 응답 시간과 다릅니다/)).toBeTruthy()
    fireEvent.change(screen.getByLabelText('평가 자료 · 채점 버전'), { target: { value: 'legacy-latency' } })
    expect(within(card).getByText('미측정')).toBeTruthy()
    expect(within(card).getByText('이 평가에는 답변 생성 시간이 저장되지 않았습니다.')).toBeTruthy()
    expect(within(card).queryByText('0')).toBeNull()
  })

  it('실측 없는 허용 모델을 미측정으로 선택하고 점수나 평가 요청을 만들지 않는다', async () => {
    const fetch = vi.fn(async () => json(data())); vi.stubGlobal('fetch', fetch)
    mount()
    await screen.findByRole('region', { name: '최근 성능 지표' })
    const models = screen.getByLabelText('측정 모델')
    expect(within(models).getByRole('option', { name: 'gpt-5.6-luna · 미측정' })).toBeTruthy()
    expect(within(models).getAllByRole('option')).toHaveLength(2)
    fireEvent.change(models, { target: { value: 'gpt-5.6-luna' } })
    expect(within(screen.getByRole('region', { name: '실측 없음' })).getByText('gpt-5.6-luna · 미측정')).toBeTruthy()
    expect(screen.getByLabelText('현재 경로').textContent).toContain('model=gpt-5.6-luna')
    expect(screen.queryByRole('region', { name: '최근 성능 지표' })).toBeNull()
    expect(screen.queryByRole('region', { name: '모델별 결과 비교' })).toBeNull()
    expect(fetch).toHaveBeenCalledTimes(1)
    fireEvent.change(models, { target: { value: 'current-model' } })
    expect(screen.getByRole('region', { name: '최근 성능 지표' })).toBeTruthy()
  })

  it('허용 모델 목록이 없는 이전 API에서는 기존 실측 모델을 계속 조회한다', async () => {
    const { allowed_models: _omitted, ...legacy } = data()
    legacy.series.push({ ...legacy.series[0], id: 'historical', model: 'historical-model', points: [old] })
    vi.stubGlobal('fetch', vi.fn(async () => json(legacy)))
    mount()
    await screen.findByRole('region', { name: '최근 성능 지표' })
    const models = within(screen.getByLabelText('측정 모델'))
    expect(models.getByRole('option', { name: 'historical-model' })).toBeTruthy()
    expect(models.queryByRole('option', { name: /gpt-5.6-luna/ })).toBeNull()
  })

  it('전체 평가 이력은 선택 모델이나 기간을 바꿔도 유지된다', async () => {
    const payload = data()
    payload.window = { limit: 200, loaded: 4, total: 4, truncated: false }
    payload.states = { completed: 4, failed: 0, active: 0, cancelled: 0 }
    payload.excluded.replay = 3
    payload.series[0].points = [latest]
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount(vi.fn(), '/ops/dashboard?model=gpt-5.6-luna')
    await screen.findByRole('region', { name: '실측 없음' })
    const inventoryRegion = screen.getByRole('region', { name: '집계 기준' })
    const inventory = within(inventoryRegion)
    expect(inventoryRegion.compareDocumentPosition(screen.getByRole('region', { name: '조회 범위' })) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0)
    expect(inventory.getByRole('heading', { name: '등록한 평가 자료의 저장 이력' })).toBeTruthy()
    fireEvent.click(inventory.getByRole('button', { name: '등록한 평가 자료의 저장 이력 도움말' }))
    expect(screen.getByText(/등록한 평가 자료의 모든 게시 버전과 보관된 자료의 이력/)).toBeTruthy()
    expect(inventory.queryByText(/모든 모델의 최근 저장 이력/)).toBeNull()
    expect(inventory.queryByText(/건까지만 조회하므로/)).toBeNull()
    expect(inventory.queryByText(/이 조회 범위에서 실측으로 집계한 기록/)).toBeNull()
    expect(inventory.getByText('처리 완료').parentElement?.textContent).toBe('처리 완료4건')
    fireEvent.change(screen.getByLabelText('측정 모델'), { target: { value: 'current-model' } })
    expect(screen.getByRole('region', { name: '최근 성능 지표' })).toBeTruthy()
    expect(inventory.getByText('처리 완료').parentElement?.textContent).toBe('처리 완료4건')
    fireEvent.click(inventory.getByText('통계에 포함하는 기준'))
    expect(inventory.getByText(new RegExp(`자료 해시: ${'b'.repeat(64)}`))).toBeTruthy()
    fireEvent.change(screen.getByLabelText('측정 기간'), { target: { value: '30' } })
    expect(screen.getByRole('region', { name: '최근 성능 지표' })).toBeTruthy()
  })

  it('조회 범위에 상세 링크를 표시하고 실측이 없으면 링크를 숨긴다', async () => {
    const payload = data()
    payload.series[0].points = [{ ...latest, mode: 'recovery', source_run_id: old.run_id }]
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    const range = within(await screen.findByRole('region', { name: '조회 범위' }))
    expect(range.queryByText(/최근 실측 ·/)).toBeNull()
    expect(range.queryByText(/조회 .*서울 시간/)).toBeNull()
    const reviewLink = range.getByRole('link', { name: '최근 답변·검토 확인 →' })
    expect(reviewLink.getAttribute('href')).toBe(`/ops/evaluations/${latest.run_id}`)
    expect(reviewLink.parentElement?.contains(range.getByRole('heading', { name: '조회 범위' }))).toBe(true)
    fireEvent.change(range.getByLabelText('측정 모델'), { target: { value: 'gpt-5.6-luna' } })
    expect(range.queryByRole('link', { name: '최근 답변·검토 확인 →' })).toBeNull()
    expect(range.queryByText(/최근 실측 · 고정 근거 답변/)).toBeNull()
  })

  it('기존 답변의 AI 판정을 이어간 기록을 구분해서 표시한다', async () => {
    const payload = data()
    payload.series[0].points = [{ ...latest, mode: 'judge', source_run_id: old.run_id }]
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    const history = within(await screen.findByRole('region', { name: '실측 이력' }))
    expect(history.getByText('판정 이어가기')).toBeTruthy()
    expect(history.queryByRole('columnheader', { name: '프롬프트' })).toBeNull()
    expect(history.getByRole('table').textContent).not.toContain('a'.repeat(7))
    expect(history.getByRole('link', { name: /평가 상세/ }).getAttribute('href')).toBe(`/ops/evaluations/${latest.run_id}`)
  })

  it('실측 지표·퍼센트포인트 하락·표본과 상세 링크를 표시하며 조회만 한다', async () => {
    const fetch = vi.fn(async () => json(data())); vi.stubGlobal('fetch', fetch)
    mount()
    const cards = await screen.findByRole('region', { name: '최근 성능 지표' })
    expect(within(cards).getByText('50%')).toBeTruthy()
    expect(within(cards).getByText('이전 대비 −50%p')).toBeTruthy()
    expect(within(cards).getByText('0%')).toBeTruthy()
    expect(within(cards).getByText('2개 사례 측정 / 전체 6개')).toBeTruthy()
    expect(within(cards).queryByText('근거 검색 재현율')).toBeNull()
    expect(screen.getByRole('link', { name: '최근 답변·검토 확인 →' }).getAttribute('href')).toBe(`/ops/evaluations/${latest.run_id}`)
    expect(screen.getByLabelText('검토 대상 실행').textContent).toBe(latest.run_id)
    expect(screen.getByRole('img').getAttribute('aria-label')).toContain('2회 중 2회 측정')
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(fetch).toHaveBeenCalledWith('/api/v1/ops/dashboard', expect.objectContaining({ credentials: 'same-origin', cache: 'no-store' }))
    expect(fetch.mock.calls.every((args) => !(args as unknown as [string, RequestInit])[1]?.method)).toBe(true)
  })

  it('모델 변경과 기간 선택을 URL에 보존하고 추가 실행을 하지 않는다', async () => {
    const payload = data()
    payload.series.push({ ...payload.series[0], id: 'other-series', model: 'older-model', points: [old] })
    const fetch = vi.fn(async () => json(payload)); vi.stubGlobal('fetch', fetch)
    mount()
    await screen.findByRole('region', { name: '최근 성능 지표' })
    fireEvent.change(screen.getByLabelText('측정 기간'), { target: { value: '30' } })
    expect(screen.getByText('측정 1회만 있어 변화 추이를 판단할 수 없습니다.')).toBeTruthy()
    expect(screen.getByLabelText('현재 경로').textContent).toContain('days=30')
    fireEvent.change(screen.getByLabelText('측정 모델'), { target: { value: 'older-model' } })
    expect(screen.getByRole('region', { name: '실측 없음' })).toBeTruthy()
    expect(screen.getByLabelText('현재 경로').textContent).toContain('model=older-model')
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('다른 자료의 지표를 따로 표시하고 미측정은 0으로 그리지 않는다', async () => {
    const payload = data()
    payload.series[0].points = payload.series[0].points.map((item) => ({ ...item, values: { ...item.values, status: null } }))
    payload.series.push({ ...payload.series[0], id: 'other-series', dataset_label: '다른 자료',
      points: [{ ...latest, values: { ...latest.values, status: 0.75 }, samples: { ...latest.samples, status: 2 } }] })
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    await screen.findByRole('region', { name: '최근 성능 지표' })
    expect(screen.getByText('이 지표는 측정되지 않았습니다.')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('평가 자료 · 채점 버전'), { target: { value: 'other-series' } })
    expect(screen.getByRole('img').getAttribute('aria-label')).toContain('답변 상태 일치율 추이, 1회')
    expect(within(screen.getByRole('region', { name: '실측 이력' })).getByRole('table').textContent).toContain('75%')
  })

  it('측정한 사례가 다르면 차이와 연결선을 표시하지 않는다', async () => {
    const payload = data()
    payload.series[0].points[1] = { ...latest, coverage: { ...latest.coverage, status: 'different-cases' } }
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    await screen.findByRole('region', { name: '최근 성능 지표' })
    expect(screen.queryByText('이전 대비 −50%p')).toBeNull()
    expect(screen.getByRole('img').querySelectorAll('line')).toHaveLength(3) // 축만 표시
  })

  it('같은 조건의 모델별 최신 결과와 기준 모델 대비 차이를 비교하고 추가 실행하지 않는다', async () => {
    const payload = data()
    const other = point('10000000-0000-4000-8000-000000000003', '2026-10-07T02:30:00Z', 0.75)
    payload.series.push({ ...payload.series[0], id: 'other-series', model: 'other-model', points: [old, other] })
    const fetch = vi.fn(async () => json(payload)); vi.stubGlobal('fetch', fetch)
    mount()
    const comparison = within(await screen.findByRole('region', { name: '모델별 결과 비교' }))
    const otherRow = within(comparison.getByRole('rowheader', { name: 'other-model' }).closest('tr')!)
    expect(otherRow.getByText('75%')).toBeTruthy()
    expect(otherRow.getByText('기준 대비 +25%p')).toBeTruthy()
    expect(otherRow.getByText('기준 대비 동일')).toBeTruthy()
    expect(otherRow.getByRole('link', { name: 'other-model 최신 평가 상세' }).getAttribute('href')).toBe(`/ops/evaluations/${other.run_id}`)
    expect(comparison.getByRole('link', { name: '다른 모델 평가하기' }).getAttribute('href')).toBe('/ops/evaluations/new')
    fireEvent.change(screen.getByLabelText('측정 모델'), { target: { value: 'other-model' } })
    expect(comparison.getByText('기준 대비 −25%p')).toBeTruthy()
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('같은 자료의 조건 차이를 표시하고 다른 원문이나 기간의 결과는 제외한다', async () => {
    const payload = data()
    const original = payload.series[0]
    const variants = [
      { dataset_id: 'other-dataset' }, { fixture_sha256: 'd'.repeat(64) },
      { case_ids: ['H01'] },
      { evaluator_version: 'e'.repeat(64) },
      { points: [old] },
    ]
    payload.series.push(...variants.map((variant, index) => ({ ...original, ...variant, id: `different-${index}`, model: `different-model-${index}` })))
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount(vi.fn(), '/ops/dashboard?days=30')
    const comparison = within(await screen.findByRole('region', { name: '모델별 결과 비교' }))
    expect(comparison.getAllByRole('row')).toHaveLength(4)
    expect(comparison.queryByText('different-model-0')).toBeNull()
    expect(comparison.queryByText('different-model-1')).toBeNull()
    expect(comparison.queryByText('different-model-4')).toBeNull()
    for (const [index, reason] of [[2, '평가 사례 다름'], [3, '채점 버전 다름']] as const) {
      const row = within(comparison.getByRole('rowheader', { name: new RegExp(`different-model-${index}`) }).closest('tr')!)
      expect(row.getByText(reason)).toBeTruthy()
      expect(row.getAllByText('평가 조건 달라 직접 비교 불가')).toHaveLength(3)
      expect(row.queryByText(/기준 대비/)).toBeNull()
    }
  })

  it('같은 모델의 조건별 결과를 모두 표시하고 선택한 결과만 기준으로 사용한다', async () => {
    const payload = data()
    const original = payload.series[0]
    const olderComparable = point('10000000-0000-4000-8000-000000000003', '2026-10-06T02:30:00Z', 0.75)
    const newerDifferent = point('10000000-0000-4000-8000-000000000004', '2026-10-07T02:30:00Z', 0.9)
    payload.series.push(
      { ...original, id: 'other-comparable', model: 'other-model', points: [olderComparable] },
      { ...original, id: 'other-different', model: 'other-model', evaluator_version: 'd'.repeat(64), points: [newerDifferent] },
      { ...original, id: 'selected-other-version', evaluator_version: 'd'.repeat(64), points: [newerDifferent] },
    )
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    const comparison = within(await screen.findByRole('region', { name: '모델별 결과 비교' }))
    expect(comparison.getAllByText('차이 기준')).toHaveLength(1)
    expect(comparison.getAllByText('채점 버전 다름')).toHaveLength(2)
    expect(comparison.getByText('기준 대비 +25%p')).toBeTruthy()
    const links = comparison.getAllByRole('link', { name: /other-model .* 평가 상세/ })
    expect(links.map((link) => link.getAttribute('href'))).toEqual(expect.arrayContaining([
      `/ops/evaluations/${olderComparable.run_id}`, `/ops/evaluations/${newerDifferent.run_id}`,
    ]))
  })

  it('프롬프트 또는 지표별 표본이 다른 모델에는 직접 비교 차이를 표시하지 않는다', async () => {
    const payload = data()
    const candidate = point('10000000-0000-4000-8000-000000000003', '2026-10-07T02:30:00Z', 0.75)
    payload.series.push(
      { ...payload.series[0], id: 'different-prompt', model: 'different-prompt', points: [{ ...candidate, prompt_sha256: 'd'.repeat(64) }] },
      { ...payload.series[0], id: 'missing-prompt', model: 'missing-prompt', points: [{ ...candidate, prompt_sha256: null }] },
      { ...payload.series[0], id: 'different-samples', model: 'different-samples', points: [{ ...candidate, coverage: { ...candidate.coverage, status: 'other-cases', citation: null } }] },
    )
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    const comparison = within(await screen.findByRole('region', { name: '모델별 결과 비교' }))
    expect(comparison.queryByText('기준 대비 +25%p')).toBeNull()
    expect(comparison.getAllByText('프롬프트 다름')).toHaveLength(2)
    expect(comparison.getAllByText('프롬프트 확인 불가')).toHaveLength(2)
    expect(comparison.getByText('측정 사례 다름')).toBeTruthy()
    expect(comparison.getByText('측정 사례 확인 불가')).toBeTruthy()
    expect(comparison.getAllByText('75%')).toHaveLength(3)
  })

  it('모델 외 생성 설정이 다르거나 과거 서버에서 확인되지 않으면 차이를 표시하지 않는다', async () => {
    const payload = data()
    const candidate = point('10000000-0000-4000-8000-000000000003', '2026-10-07T02:30:00Z', 0.75)
    const { generation_config_sha256: _omitted, ...legacy } = candidate
    payload.series.push(
      { ...payload.series[0], id: 'different-generation', model: 'different-generation', points: [{ ...candidate, generation_config_sha256: 'e'.repeat(64) }] },
      { ...payload.series[0], id: 'missing-generation', model: 'missing-generation', points: [legacy as PerformancePoint] },
    )
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    mount()
    const comparison = within(await screen.findByRole('region', { name: '모델별 결과 비교' }))
    expect(comparison.queryByText('기준 대비 +25%p')).toBeNull()
    expect(comparison.getAllByText('생성 설정 다름')).toHaveLength(2)
    expect(comparison.getAllByText('생성 설정 확인 불가')).toHaveLength(2)
    expect(comparison.getAllByText('75%')).toHaveLength(2)
    expect(comparison.getByRole('link', { name: 'missing-generation 최신 평가 상세' })).toBeTruthy()
  })

  it('실측이 없어도 구성 모델·집계 범위를 알리고 실행을 유도하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...data(), series: [], window: { limit: 200, loaded: 200, total: 400, truncated: true } })))
    mount()
    expect(await screen.findByRole('region', { name: '실측 없음' })).toBeTruthy()
    expect(screen.getByText(/최근 200건까지만 조회하므로/)).toBeTruthy()
    expect(screen.queryByRole('region', { name: '최근 성능 지표' })).toBeNull()
  })

  it('새로고침 오류에는 마지막 결과를 남기고 재시도할 수 있다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(json(data())).mockResolvedValueOnce(json({}, 503)).mockResolvedValueOnce(json(data())))
    mount()
    await screen.findByRole('region', { name: '최근 성능 지표' })
    fireEvent.click(screen.getByRole('button', { name: '지표 새로고침' }))
    expect((await screen.findByRole('alert')).textContent).toContain('마지막 조회 결과')
    expect(screen.getByRole('region', { name: '최근 성능 지표' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '지표 새로고침' }))
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
  })

  it.each([401, 403])('인증 오류 %s는 기존 로그인 처리를 사용한다', async (status) => {
    const expired = vi.fn()
    vi.stubGlobal('fetch', vi.fn(async () => json({}, status)))
    mount(expired)
    await waitFor(() => expect(expired).toHaveBeenCalledOnce())
  })

  it('페이지를 떠나면 조회를 취소하고 지연 응답을 무시한다', async () => {
    let resolve!: (response: Response) => void
    const fetch = vi.fn((_path, _options) => new Promise<Response>((done) => { resolve = done }))
    vi.stubGlobal('fetch', fetch)
    const view = mount()
    const signal = fetch.mock.calls[0][1].signal as AbortSignal
    view.unmount()
    expect(signal.aborted).toBe(true)
    await act(async () => resolve(json(data())))
    expect(screen.queryByRole('region', { name: '최근 성능 지표' })).toBeNull()
  })

  it('범위를 벗어난 지표는 API 계약에서 거부한다', async () => {
    const payload = data(); payload.series[0].points[0].values.status = 2
    vi.stubGlobal('fetch', vi.fn(async () => json(payload)))
    await expect(getPerformanceDashboard()).rejects.toThrow()
  })
})
