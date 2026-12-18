// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DatasetManagementPage } from './DatasetManagementPage'
import type { ManagedDataset, ManagedDatasetContent } from '../../../data/ops/opsApi'
import { browseSupportProgramsApi, getSupportProgramSourceDocumentApi, SupportProgramSourceDocumentError } from '../../../data/api/supportProgramCatalogApi'

vi.mock('../../../data/api/supportProgramCatalogApi', async (importOriginal) => ({ ...await importOriginal<typeof import('../../../data/api/supportProgramCatalogApi')>(), browseSupportProgramsApi: vi.fn(), getSupportProgramSourceDocumentApi: vi.fn() }))
const browseMock = vi.mocked(browseSupportProgramsApi)
const sourceMock = vi.mocked(getSupportProgramSourceDocumentApi)
type CatalogResponse = Awaited<ReturnType<typeof browseSupportProgramsApi>>
type CatalogProgram = CatalogResponse['programs'][number]
const catalogProgram = (overrides: Partial<CatalogProgram>): CatalogProgram => ({
  sourceCode: 'BIZINFO', id: 'notice-1', title: '공고', organization: '서울시', summary: '',
  categories: [], regions: [], targetDescription: '', applicationPeriod: '미정',
  applicationStartDate: null, applicationEndDate: null, status: 'OPEN',
  sourceName: '기업마당', sourceUrl: 'https://www.bizinfo.go.kr/notice/1',
  matchedReasons: [], recommendationScore: null, eligibilityReview: null,
  ...overrides,
})
const catalogPage = (overrides: Partial<CatalogResponse>): CatalogResponse => ({
  programs: [], total: 0, page: 1, pageSize: 10, totalPages: 0,
  regions: [], categories: [], startupStages: [], applicantTypes: [], founderAges: [],
  ...overrides,
})

const id = '10000000-0000-4000-8000-000000000001'
const at = '2026-10-15T09:00:00+09:00'
const content: ManagedDatasetContent = { title: '신청 조건 확인', description: '지원 대상 확인', documents: [{ id: 'doc-1', title: '공식 공고', source_url: 'https://example.org/notice', chunks: ['창업 3년 이내 기업을 지원합니다.', '지원 한도는 천만 원입니다.'] }], cases: [{ id: 'Q01', document_id: 'doc-1', question: '지원 대상은 누구인가요?', expected_status: 'ANSWERED', expected_citation_orders: [0], reference_facts: ['창업 3년 이내 기업'], forbidden_claims: ['모든 기업이 신청 가능'], answer: null }] }
const saved: ManagedDataset = { id, version: 1, archived: false, content, created_at: at, updated_at: at, revisions: [] }
const session = { user: { id: 'core:81', username: '관리자' }, csrf_token: 'csrf-test', live_enabled: false }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const setup = (initial: ManagedDataset[] = [], handler?: (url: string, data: Record<string, unknown>) => Response | Promise<Response>) => {
  let current = structuredClone(initial)
  const fetch = vi.fn<typeof globalThis.fetch>(async (input, options) => {
    const url = String(input)
    if (url === '/api/v1/ops/session') return json(session)
    if (url === '/api/v1/ops/datasets' && (!options?.method || options.method === 'GET')) return json({ datasets: current, builtin_count: 10 })
    if (options?.method && ['POST', 'PUT'].includes(options.method)) {
      const data = JSON.parse(options.body as string)
      if (handler) return handler(url, data)
      const old = current[0] ?? saved
      const result = { ...old, version: old.version + 1, content: data.content ?? old.content,
        ...(url.endsWith('/archive') ? { archived: data.archived } : {}),
        ...(url.endsWith('/publish') ? { revisions: [{ id: 'managed-example-v1', number: 1, created_at: at, label: '신청 조건 확인 v1', evaluation_scope: 'fixed-answer-context-only' as const }] } : {}),
      }
      current = [result]; return json(result)
    }
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const writes = (fetch: ReturnType<typeof setup>) => fetch.mock.calls.filter(([, options]) => ['POST', 'PUT'].includes(options?.method ?? ''))
const open = (onExpired = vi.fn()) => render(<MemoryRouter><DatasetManagementPage owner="core:81" onExpired={onExpired} /></MemoryRouter>)
const selectSaved = async () => fireEvent.click(await screen.findByRole('button', { name: '신청 조건 확인' }))
const showDocuments = () => fireEvent.click(screen.getByRole('button', { name: '1. 공고 입력' }))
const showQuestions = () => fireEvent.click(screen.getByRole('button', { name: '2. 질문·비교 답변' }))
const showPublish = () => fireEvent.click(screen.getByRole('button', { name: '3. 평가 준비 확인' }))
const candidateId = '20000000-0000-4000-8000-000000000001'
const candidate = { id: candidateId, sample_id: '30000000-0000-4000-8000-000000000001', captured_at: at, expires_at: '2026-10-29T09:00:00+09:00', source_document_id: 'BIZINFO:one', question: '누가 신청할 수 있나요?', reference_answer: '창업 3년 이내 기업입니다.', expected_status: 'ANSWERED', chunks: [{ id: 'chunk-1', order: 0, text: '창업 3년 이내 기업을 지원합니다.' }], expected_citation_ids: ['chunk-1'], imported_dataset_id: null }
const setupCandidates = (options: { rows?: unknown[]; datasets?: ManagedDataset[]; onImport?: (body: Record<string, unknown>) => Response | Promise<Response> } = {}) => {
  const fetch = vi.fn<typeof globalThis.fetch>(async (input, init) => {
    const url = String(input)
    if (url === '/api/v1/ops/session') return json(session)
    if (url === '/api/v1/ops/datasets') return json({ datasets: options.datasets ?? [], builtin_count: 10 })
    if (url === `/api/v1/ops/datasets/${id}`) return json(saved)
    if (url === '/api/v1/ops/datasets/regression-candidates?page=1') return json({ results: options.rows ?? [candidate], page: 1, has_next: false })
    if (url === `/api/v1/ops/datasets/regression-candidates/${candidateId}/import`) return options.onImport?.(JSON.parse(init!.body as string)) ?? json(saved, 201)
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}
beforeEach(() => { sourceMock.mockImplementation(async (sourceCode, sourceProgramId) => {
  const response = await browseMock.mock.results.at(-1)?.value
  const program = response?.programs.find((item: CatalogProgram) => item.sourceCode === sourceCode && item.id === sourceProgramId)
  return [program?.summary, program?.targetDescription].filter(Boolean).join('\n\n') || '공식 본문'
}) })
afterEach(() => { cleanup(); vi.useRealTimers(); browseMock.mockReset(); sourceMock.mockReset(); vi.unstubAllGlobals() })

describe('이전 검색 평가 자료', () => {
  it('새 자료 작성에서 검색 평가를 선택할 수 없다', async () => {
    setup(); open()
    fireEvent.click(await screen.findByRole('button', { name: '새 평가 자료 만들기' }))
    expect(screen.queryByRole('radio', { name: '고정 원문의 근거 검색과 답변 평가' })).toBeNull()
    expect(screen.getByRole('heading', { name: '새 자료 작성' })).toBeTruthy()
  })


})

describe('운영 회귀 후보 가져오기', () => {
  it('한 시작 영역에서 직접 만들기와 후보 가져오기를 선택하며 펼칠 때만 후보를 불러온다', async () => {
    const fetch = setupCandidates(); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    const start = within(screen.getByRole('region', { name: '평가 자료 시작' }))
    expect(start.getByRole('button', { name: '새 평가 자료 만들기' })).toBeTruthy()
    const toggle = start.getByRole('button', { name: '운영 회귀 후보에서 가져오기' })
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    expect(fetch.mock.calls.some(([path]) => String(path).includes('regression-candidates'))).toBe(false)
    expect(screen.queryByText('공고와 질문을 직접 작성해 평가에 사용할 수 있습니다.')).toBeNull()
    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    expect(await screen.findByText(candidate.question)).toBeTruthy()
    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
  })

  it('같은 질문도 펼치기 전에 공고와 근거 수, 가져오기 상태로 구분한다', async () => {
    const other = { ...candidate, id: '20000000-0000-4000-8000-000000000002', source_document_id: null,
      expected_status: 'INSUFFICIENT_EVIDENCE', expected_citation_ids: [], imported_dataset_id: id }
    const fetch = setupCandidates({ rows: [candidate, other] }); open()
    fireEvent.click(await screen.findByRole('button', { name: '운영 회귀 후보에서 가져오기' }))
    const list = await screen.findByRole('list', { name: '운영 회귀 후보 목록' })
    const rows = list.querySelectorAll('summary')
    expect(rows).toHaveLength(2)
    expect(rows[0].textContent).toContain('기업마당 · 공고 번호 one')
    expect(rows[0].textContent).toContain('답변 가능 · 공고 내용 1개 · 선택한 출처 1개')
    expect(rows[0].textContent).toContain('가져오기 전')
    expect(rows[1].textContent).toContain('공고 정보 없음')
    expect(rows[1].textContent).toContain('근거 부족 · 공고 내용 1개 · 선택한 출처 0개')
    expect(rows[1].textContent).toContain('가져옴')
    expect(list.querySelector('details[open]')).toBeNull()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('저장한 후보 내용을 확인하고 평가 자료 초안으로 가져온다', async () => {
    const fetch = setupCandidates(); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByText('운영 회귀 후보에서 가져오기'))
    fireEvent.click(await screen.findByText(candidate.question))
    expect(screen.getByText(candidate.reference_answer)).toBeTruthy()
    expect(screen.getByText('공고 내용 1 · 선택한 출처')).toBeTruthy()
    expect(screen.getByText(/개인정보가 남아 있는지 확인/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '평가 자료 초안으로 가져오기' }))
    expect(await screen.findByText('회귀 후보를 평가 자료 초안으로 가져왔습니다. 내용을 확인한 뒤 등록해 주세요.')).toBeTruthy()
    expect(screen.getByRole('heading', { name: '신청 조건 확인 수정' })).toBeTruthy()
    expect(fetch.mock.calls.filter(([path]) => String(path).endsWith('/import'))).toHaveLength(1)
  })

  it('응답을 확인하지 못했을 때 같은 요청 ID로 재확인한다', async () => {
    const bodies: Record<string, unknown>[] = []
    setupCandidates({ onImport: (body) => { bodies.push(body); return bodies.length === 1 ? json({}, 503) : json(saved, 201) } }); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByText('운영 회귀 후보에서 가져오기'))
    fireEvent.click(await screen.findByText(candidate.question))
    fireEvent.click(screen.getByRole('button', { name: '평가 자료 초안으로 가져오기' }))
    await screen.findByText(/가져오기 결과가 확인되지 않았습니다/)
    fireEvent.click(screen.getByRole('button', { name: '가져오기 다시 확인' }))
    await screen.findByText('회귀 후보를 평가 자료 초안으로 가져왔습니다. 내용을 확인한 뒤 등록해 주세요.')
    expect(bodies).toHaveLength(2)
    expect(bodies[1]).toEqual(bodies[0])
  })

  it('가져오기 결과 확인 전에는 다른 자료로 이동하거나 후보를 닫지 않는다', async () => {
    const bodies: Record<string, unknown>[] = []
    const other = { ...candidate, id: '20000000-0000-4000-8000-000000000002', question: '다른 회귀 후보' }
    setupCandidates({ rows: [candidate, other], datasets: [saved], onImport: (body) => { bodies.push(body); return bodies.length === 1 ? json({}, 503) : json(saved, 201) } }); open()
    await screen.findByRole('button', { name: '신청 조건 확인' })
    fireEvent.click(screen.getByRole('button', { name: '운영 회귀 후보에서 가져오기' }))
    fireEvent.click(await screen.findByText(candidate.question))
    fireEvent.click(within(screen.getByText(candidate.question).closest('li')!).getByRole('button', { name: '평가 자료 초안으로 가져오기' }))
    await screen.findByText(/가져오기 결과를 확인할 때까지 다른 작업을 선택할 수 없습니다/)
    expect(screen.getByRole('button', { name: '새 평가 자료 만들기' })).toHaveProperty('disabled', true)
    expect(screen.getByRole('button', { name: '운영 회귀 후보에서 가져오기' })).toHaveProperty('disabled', true)
    expect(screen.getByRole('button', { name: '목록 새로고침' })).toHaveProperty('disabled', true)
    expect(screen.getByRole('button', { name: '신청 조건 확인' })).toHaveProperty('disabled', true)
    fireEvent.click(screen.getByText(candidate.question))
    fireEvent.click(screen.getByText(other.question))
    expect(screen.getByText(candidate.question).closest('details')?.open).toBe(true)
    expect(screen.getByText(other.question).closest('details')?.open).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: '가져오기 다시 확인' }))
    await screen.findByRole('heading', { name: '신청 조건 확인 수정' })
    expect(bodies[1]).toEqual(bodies[0])
    fireEvent.click(screen.getByRole('button', { name: '자료 목록으로' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '새 평가 자료 만들기' })).toHaveProperty('disabled', false))
    expect(document.activeElement).toBe(screen.getByRole('heading', { name: '평가 자료 만들기' }))
  })

  it('이미 가져온 후보는 기존 초안을 열고 다시 만들지 않는다', async () => {
    const fetch = setupCandidates({ rows: [{ ...candidate, imported_dataset_id: id }] }); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByText('운영 회귀 후보에서 가져오기'))
    fireEvent.click(await screen.findByText(candidate.question))
    fireEvent.click(screen.getByRole('button', { name: '가져온 평가 자료 열기' }))
    expect(await screen.findByRole('heading', { name: '신청 조건 확인 수정' })).toBeTruthy()
    expect(screen.getByText('기존 평가 자료를 열었습니다.')).toBeTruthy()
    expect(fetch.mock.calls.filter(([path]) => String(path).endsWith('/import'))).toHaveLength(0)
  })

  it('긴 비교 답변은 잘라내지 않고 수정한 답변으로 가져온다', async () => {
    const long = { ...candidate, reference_answer: '가'.repeat(1201) }
    const bodies: Record<string, unknown>[] = []
    setupCandidates({ rows: [long], onImport: (body) => { bodies.push(body); return json(saved, 201) } }); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByText('운영 회귀 후보에서 가져오기'))
    fireEvent.click(await screen.findByText(candidate.question))
    fireEvent.click(screen.getByRole('button', { name: '평가 자료 초안으로 가져오기' }))
    expect(screen.getByRole('alert').textContent).toContain('1,200자 이내로 수정')
    expect(bodies).toHaveLength(0)
    fireEvent.change(screen.getByRole('textbox', { name: /평가 자료에 사용할 비교 답변/ }), { target: { value: '수정한 답변' } })
    fireEvent.click(screen.getByRole('button', { name: '평가 자료 초안으로 가져오기' }))
    await screen.findByText('회귀 후보를 평가 자료 초안으로 가져왔습니다. 내용을 확인한 뒤 등록해 주세요.')
    expect(bodies[0]).toMatchObject({ reference_answer: '수정한 답변' })
  })

  it('이모지가 포함된 비교 답변의 글자 수를 서버와 동일하게 계산한다', async () => {
    const withinLimit = '가'.repeat(1199) + '😀'
    const short = { ...candidate, id: '20000000-0000-4000-8000-000000000002', question: '제한 이내 답변', reference_answer: withinLimit }
    const long = { ...candidate, question: '제한을 넘는 답변', reference_answer: '가'.repeat(1200) + '😀' }
    const bodies: Record<string, unknown>[] = []
    setupCandidates({ rows: [short, long], onImport: (body) => { bodies.push(body); return json(saved, 201) } }); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByText('운영 회귀 후보에서 가져오기'))
    fireEvent.click(await screen.findByText(short.question))
    const shortItem = within(screen.getByText(short.question).closest('li')!)
    const longItem = within(screen.getByText(long.question).closest('li')!)
    expect(shortItem.queryByRole('textbox', { name: /평가 자료에 사용할 비교 답변/ })).toBeNull()
    fireEvent.click(screen.getByText(long.question))
    expect(longItem.getByText(/1201 \/ 1,200자/)).toBeTruthy()
    fireEvent.change(longItem.getByRole('textbox', { name: /평가 자료에 사용할 비교 답변/ }), { target: { value: withinLimit } })
    expect(longItem.getByText(/1200 \/ 1,200자/)).toBeTruthy()
    fireEvent.click(longItem.getByRole('button', { name: '평가 자료 초안으로 가져오기' }))
    await screen.findByText('회귀 후보를 평가 자료 초안으로 가져왔습니다. 내용을 확인한 뒤 등록해 주세요.')
    expect(bodies[0]).toMatchObject({ reference_answer: withinLimit })
  })

  it('보존 기간 만료는 목록 새로고침 안내를 보여준다', async () => {
    setupCandidates({ onImport: () => json({ code: 'REGRESSION_CANDIDATE_NOT_FOUND' }, 404) }); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByText('운영 회귀 후보에서 가져오기'))
    fireEvent.click(await screen.findByText(candidate.question))
    fireEvent.click(screen.getByRole('button', { name: '평가 자료 초안으로 가져오기' }))
    expect((await screen.findByRole('alert')).textContent).toContain('보존 기간')
    expect(screen.getByRole('button', { name: '목록 다시 불러오기' })).toBeTruthy()
  })
})

describe('관리자 평가 자료 등록', () => {
  it('자료를 불러오는 동안 0개나 빈 목록으로 오해하지 않게 표시한다', async () => {
    let resolveRequest: (response: Response) => void = () => { throw new Error('조회가 시작되지 않았습니다.') }
    const pending = new Promise<Response>((resolve) => { resolveRequest = resolve })
    const fetch = vi.fn<typeof globalThis.fetch>(() => pending)
    vi.stubGlobal('fetch', fetch)
    open()

    expect(screen.getByText('자료 목록을 불러오고 있습니다.')).toBeTruthy()
    expect(screen.queryByText('아직 직접 만든 자료가 없습니다.')).toBeNull()
    expect(screen.getByRole('button', { name: '새 평가 자료 만들기' })).toHaveProperty('disabled', true)

    resolveRequest(json({ datasets: [], builtin_count: 10 }))
    expect(await screen.findByText('아직 직접 만든 자료가 없습니다.')).toBeTruthy()
    expect(screen.getByText('아직 직접 만든 자료가 없습니다.')).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('공고와 질문의 등록 필수 항목 및 선택 항목을 구분한다', async () => {
    const fetch = setup(); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    expect(screen.queryByText('‘필수’ 항목은 평가 자료를 등록할 때 입력해 주세요. 임시 저장에는 자료 이름만 필요합니다.')).toBeNull()

    for (const name of ['자료 이름 · 필수', '공고 1 제목 · 필수', '공고 1 내용 1 · 필수']) {
      const input = screen.getByRole('textbox', { name })
      expect(input.closest('label')?.textContent).toContain('필수')
    }
    expect(screen.getByText('자료 설명 추가 · 선택')).toBeTruthy()
    expect(screen.getByText('공고 주소 추가 · 선택')).toBeTruthy()
    fireEvent.click(screen.getByText('공고 주소 추가 · 선택'))
    expect(screen.getByRole('textbox', { name: '공고 1 주소' })).toHaveProperty('required', false)
    fireEvent.click(screen.getByText('공고나 내용을 더 넣기 · 선택'))
    fireEvent.click(screen.getByRole('button', { name: '다른 공고 추가' }))

    showQuestions()
    expect(screen.queryByText('‘필수’ 항목은 평가 자료를 등록할 때 입력해 주세요. 임시 저장에는 자료 이름만 필요합니다.')).toBeNull()
    expect(screen.getByRole('combobox', { name: '질문 1 제공할 공고' }).closest('label')?.textContent).toContain('필수')
    for (const name of ['질문 1 내용 · 필수', '질문 1 직접 작성한 비교용 답변 · 필수']) {
      const input = screen.getByRole('textbox', { name })
      expect(input.closest('label')?.textContent).toContain('필수')
    }
    const optionalReview = screen.getByText('사람이 확인할 내용 추가 · 선택')
    expect(optionalReview.closest('details')?.open).toBe(false)
    fireEvent.click(optionalReview)
    expect(screen.getByRole('textbox', { name: '질문 1 답변을 확인할 때 살펴볼 내용 · 선택 · 한 줄에 하나' })).toBeTruthy()
    expect(screen.getByText(/사람이 답변을 검토할 때 참고하는 메모/)).toBeTruthy()
    expect(screen.getByText('잘못된 답변 예시 추가 · 선택')).toBeTruthy()
    const source = screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })
    expect(source).toHaveProperty('disabled', false)

    fireEvent.change(screen.getByRole('textbox', { name: '질문 1 직접 작성한 비교용 답변 · 필수' }), { target: { value: '확인한 답변입니다.' } })
    expect(screen.queryByRole('checkbox', { name: '질문 1 공고에 답이 없어 비교용 답변을 보류했어요' })).toBeNull()
    const citation = within(source).getByRole('checkbox')
    if (!(citation as HTMLInputElement).checked) fireEvent.click(citation)
    expect(citation).toHaveProperty('checked', true)
    const answerability = screen.getByRole('checkbox', { name: '질문 1 공고 내용으로 답할 수 있어요' })
    expect(answerability).toHaveProperty('checked', true)
    fireEvent.click(answerability)
    expect(answerability).toHaveProperty('checked', false)
    expect(source).toHaveProperty('disabled', true)
    expect(answerability).toHaveProperty('checked', false)
    fireEvent.click(answerability)
    expect(answerability).toHaveProperty('checked', true)
    expect(source).toHaveProperty('disabled', false)
    expect(citation).toHaveProperty('checked', false)
    expect(writes(fetch)).toHaveLength(0)
  })

  it('질문 작성에서 공통 출처와 비교 답변을 선택 항목보다 먼저 표시한다', async () => {
    const fetch = setup([saved]); open(); await selectSaved(); showQuestions()
    const answer = screen.getByRole('textbox', { name: '질문 1 직접 작성한 비교용 답변 · 필수' })
    fireEvent.change(answer, { target: { value: '창업 3년 이내 기업이 신청할 수 있습니다.' } })
    const source = screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })
    const notes = screen.getByText('사람이 확인할 내용 추가 · 선택 · 입력됨')
    const forbidden = screen.getByText('잘못된 답변 예시 추가 · 선택')
    expect(source.compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(answer.compareDocumentPosition(notes) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(notes.compareDocumentPosition(forbidden) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    fireEvent.click(notes)
    expect(screen.getByRole('textbox', { name: '질문 1 답변을 확인할 때 살펴볼 내용 · 선택 · 한 줄에 하나' })).toHaveProperty('value', '창업 3년 이내 기업')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('자료 조회가 실패해도 빈 목록으로 표시하지 않고 새로고침으로 다시 불러온다', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(json({ detail: '조회 실패' }, 503))
      .mockResolvedValueOnce(json({ datasets: [saved], builtin_count: 10 }))
    vi.stubGlobal('fetch', fetch)
    open()

    expect(await screen.findByText('자료를 불러오지 못했습니다. 목록 새로고침을 눌러 다시 시도해 주세요.')).toBeTruthy()
    expect(screen.queryByText('아직 직접 만든 자료가 없습니다.')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '목록 새로고침' }))
    expect(await screen.findByRole('button', { name: '신청 조건 확인' })).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('선택한 공고를 확인 후 비우고 다른 공고를 다시 선택한다', async () => {
    const first = catalogProgram({ id: 'first', title: '첫 공고', summary: '첫 공고 요약' })
    const second = catalogProgram({ id: 'second', title: '다른 공고', summary: '다른 공고 요약', sourceUrl: 'https://www.bizinfo.go.kr/notice/2' })
    browseMock.mockResolvedValue(catalogPage({ programs: [first, second], total: 2, totalPages: 1 }))
    const fetch = setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    expect(screen.queryByRole('button', { name: '공고 1 비우고 다시 선택' })).toBeNull()
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 첫 공고' }))
    expect(await screen.findByRole('link', { name: '선택한 공고의 공식 원문 보기' })).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: '공고 1 비우고 다시 선택' }))
    const confirm = screen.getByRole('region', { name: '공고 1 내용 비우기 확인' })
    expect(within(confirm).getByText(/제목·내용·주소가 지워집니다/)).toBeTruthy()
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '첫 공고')
    fireEvent.click(within(confirm).getByRole('button', { name: '비우기' }))

    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '')
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '')
    expect(screen.queryByRole('link', { name: '선택한 공고의 공식 원문 보기' })).toBeNull()
    expect(document.activeElement).toBe(screen.getByRole('heading', { name: '공고 1' }))
    fireEvent.click(screen.getByText('공고 주소 추가 · 선택'))
    expect(screen.getByRole('textbox', { name: '공고 1 주소' })).toHaveProperty('value', '')
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 다른 공고' }))
    await waitFor(() => expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '다른 공고'))
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '다른 공고 요약')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('공고를 선택 해제하면 미완료로 표시하고 다시 선택하거나 직접 입력하면 완료된다', async () => {
    const first = catalogProgram({ id: 'first', title: '첫 공고', summary: '첫 공고 요약' })
    const second = catalogProgram({ id: 'second', title: '다른 공고', summary: '다른 공고 요약' })
    browseMock.mockResolvedValue(catalogPage({ programs: [first, second], total: 2, totalPages: 1 }))
    const fetch = setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    showQuestions()
    expect(screen.getByText('공고를 먼저 입력하거나 선택해 주세요.')).toBeTruthy()
    showDocuments()
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 첫 공고' }))
    await screen.findByRole('link', { name: '선택한 공고의 공식 원문 보기' })
    showPublish()
    let questions = screen.getByRole('region', { name: '질문·비교 답변 확인' })
    expect(within(questions).getByText('질문 1 공고 선택').closest('li')?.textContent).toContain('입력 완료')
    expect(within(questions).getByText('질문 1 답변의 출처로 사용할 공고 내용을 선택하세요.').closest('li')?.textContent).toContain('입력 필요')
    fireEvent.click(within(questions).getByRole('button', { name: '질문 1 공고 선택 수정하러 가기' }))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '1. 공고 내용을 알려주세요' })))
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '첫 공고')

    showDocuments()
    fireEvent.click(screen.getByRole('button', { name: '공고 1 비우고 다시 선택' }))
    fireEvent.click(within(screen.getByRole('region', { name: '공고 1 내용 비우기 확인' })).getByRole('button', { name: '비우기' }))
    showPublish()
    questions = screen.getByRole('region', { name: '질문·비교 답변 확인' })
    expect(within(questions).getByText('질문 1 공고를 입력하거나 선택하세요.').closest('li')?.textContent).toContain('입력 필요')
    expect(within(questions).queryByText('질문 1 공고 선택')).toBeNull()
    fireEvent.click(within(questions).getByRole('button', { name: '질문 1 공고를 입력하거나 선택하세요. 입력하러 가기' }))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '1. 공고 내용을 알려주세요' })))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 다른 공고' }))
    await screen.findByRole('link', { name: '선택한 공고의 공식 원문 보기' })
    showPublish()
    questions = screen.getByRole('region', { name: '질문·비교 답변 확인' })
    expect(within(questions).getByText('질문 1 공고 선택').closest('li')?.textContent).toContain('입력 완료')
    expect(within(questions).getByText('질문 1 답변의 출처로 사용할 공고 내용을 선택하세요.').closest('li')?.textContent).toContain('입력 필요')

    showDocuments()
    fireEvent.click(screen.getByRole('button', { name: '공고 1 비우고 다시 선택' }))
    fireEvent.click(within(screen.getByRole('region', { name: '공고 1 내용 비우기 확인' })).getByRole('button', { name: '비우기' }))
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' }), { target: { value: '직접 입력한 공고' } })
    showPublish()
    questions = screen.getByRole('region', { name: '질문·비교 답변 확인' })
    expect(within(questions).getByText('질문 1 공고 선택').closest('li')?.textContent).toContain('입력 완료')
    expect(within(questions).getByText('질문 1 답변의 출처로 사용할 공고 내용을 선택하세요.').closest('li')?.textContent).toContain('입력 필요')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('수정한 공고는 확인을 취소하면 보존하고 비워도 다른 공고는 유지한다', async () => {
    const program = catalogProgram({ title: '첫 공고', summary: '원래 요약' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    const fetch = setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 첫 공고' }))
    await screen.findByRole('link', { name: '선택한 공고의 공식 원문 보기' })
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '작성 중인 자료' } })
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' }), { target: { value: '직접 수정한 내용' } })
    fireEvent.click(screen.getByText('공고나 내용을 더 넣기 · 선택'))
    fireEvent.click(screen.getByRole('button', { name: '공고 1에 내용 나눠 추가' }))
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 내용 2 · 필수' }), { target: { value: '추가한 내용' } })
    fireEvent.click(screen.getByRole('button', { name: '다른 공고 추가' }))
    fireEvent.change(screen.getByRole('textbox', { name: '공고 2 제목 · 필수' }), { target: { value: '유지할 다른 공고' } })
    showQuestions()
    showDocuments()

    const clear = screen.getByRole('button', { name: '공고 1 비우고 다시 선택' })
    fireEvent.click(clear)
    const confirm = screen.getByRole('region', { name: '공고 1 내용 비우기 확인' })
    fireEvent.click(within(confirm).getByRole('button', { name: '계속 작성' }))
    expect(document.activeElement).toBe(clear)
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '직접 수정한 내용')
    expect(screen.getByRole('textbox', { name: '공고 1 내용 2 · 필수' })).toHaveProperty('value', '추가한 내용')

    fireEvent.click(clear)
    fireEvent.click(within(screen.getByRole('region', { name: '공고 1 내용 비우기 확인' })).getByRole('button', { name: '비우기' }))
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toHaveProperty('value', '작성 중인 자료')
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '')
    expect(screen.queryByRole('textbox', { name: '공고 1 내용 2 · 필수' })).toBeNull()
    expect(screen.getByRole('textbox', { name: '공고 2 제목 · 필수' })).toHaveProperty('value', '유지할 다른 공고')
    fireEvent.click(screen.getByRole('button', { name: '자료 목록으로' }))
    expect(screen.getByRole('region', { name: '작성 내용 이동 확인' })).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it.each([
    ['질문', { question: '누가 신청할 수 있나요?' }],
    ['답변 불가 설정', { expected_status: 'INSUFFICIENT_EVIDENCE' as const }],
    ['확인 기준', { reference_facts: ['청년 기업'] }],
    ['잘못된 답변 예시', { forbidden_claims: ['모든 기업'] }],
    ['AI 출처', { expected_citation_orders: [0] }],
    ['비교 답변', { answer: { text: '직접 쓴 답변', status: 'ANSWERED' as const, citation_orders: [] } }],
    ['비교 답변 출처', { answer: { text: '', status: 'ANSWERED' as const, citation_orders: [0] } }],
  ])('공고에 연결된 %s이 있으면 공고 내용을 비우지 못한다', async (_label, patch) => {
    const emptyQuestion = { ...content.cases[0], question: '', expected_status: 'ANSWERED' as const, expected_citation_orders: [], reference_facts: [], forbidden_claims: [], answer: null }
    const linked = { ...saved, content: { ...content, cases: [{ ...emptyQuestion, ...patch }] } }
    const fetch = setup([linked]); open(); await selectSaved()
    const clear = screen.getByRole('button', { name: '공고 1 비우고 다시 선택' })
    expect(clear).toHaveProperty('disabled', true)
    expect(screen.getByText('연결된 질문에서 작성한 내용을 먼저 정리해 주세요.')).toBeTruthy()
    fireEvent.click(clear)
    expect(screen.queryByRole('region', { name: '공고 1 내용 비우기 확인' })).toBeNull()
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '공식 공고')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('보류된 비교 답변의 이전 출처는 자동 변경하지 않고 공통 출처를 직접 변경할 때 정리한다', async () => {
    const initial = { ...saved, content: { ...content, cases: [{ ...content.cases[0], expected_citation_orders: [0], answer: { text: '답변을 보류합니다', status: 'INSUFFICIENT_EVIDENCE' as const, citation_orders: [1] } }] } }
    const fetch = setup([initial]); open(); await selectSaved(); showQuestions()
    expect(screen.getByText(/기존에 저장된 출처가 서로 다릅니다/)).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
    const source = screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })
    fireEvent.click(within(source).getByRole('checkbox', { name: /공고 내용 2/ }))
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(JSON.parse(writes(fetch)[0][1]!.body as string).content.cases[0]).toMatchObject({
      expected_citation_orders: [0, 1], answer: { status: 'INSUFFICIENT_EVIDENCE', citation_orders: [] },
    })
  })

  it('다른 공고의 질문은 보존하면서 저장된 공고를 비운다', async () => {
    const secondDoc = { id: 'doc-2', title: '유지할 공고', source_url: '', chunks: ['유지할 내용'] }
    const linked = { ...saved, content: { ...content, documents: [...content.documents, secondDoc], cases: [{ ...content.cases[0], document_id: 'doc-2' }] } }
    const fetch = setup([linked]); open(); await selectSaved()
    expect(screen.getByRole('button', { name: '공고 1 비우고 다시 선택' })).toHaveProperty('disabled', false)
    fireEvent.click(screen.getByRole('button', { name: '공고 1 비우고 다시 선택' }))
    fireEvent.click(within(screen.getByRole('region', { name: '공고 1 내용 비우기 확인' })).getByRole('button', { name: '비우기' }))
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '')
    expect(screen.getByRole('textbox', { name: '공고 2 제목 · 필수' })).toHaveProperty('value', '유지할 공고')
    showQuestions()
    expect(screen.getByRole('textbox', { name: '질문 1 내용 · 필수' })).toHaveProperty('value', '지원 대상은 누구인가요?')
    expect(screen.getByRole('combobox', { name: '질문 1 제공할 공고' })).toHaveProperty('value', 'doc-2')
    expect(writes(fetch)).toHaveLength(0)
    showDocuments()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    const body = JSON.parse(writes(fetch)[0][1]!.body as string)
    expect(body.content.documents.map((doc: { id: string }) => doc.id)).toEqual(['doc-1', 'doc-2'])
    expect(body.content.cases[0].document_id).toBe('doc-2')
  })
  it('기존 공고의 공식 본문과 신청 기간을 편집 가능한 자료로 가져온다', async () => {
    const program = catalogProgram({ sourceCode: 'BIZINFO', id: 'notice-1', title: '창업 지원사업', sourceName: '기업마당', sourceUrl: 'https://www.bizinfo.go.kr/notice/1', organization: '서울시', summary: '요약', applicationPeriod: '2026-09-03 ~ 2026-09-21' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], page: 1, pageSize: 10, total: 1, totalPages: 1 }))
    sourceMock.mockResolvedValueOnce('제공처 공식 본문 전체')
    const fetch = setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    expect(browseMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    const pick = await screen.findByRole('button', { name: '공고 선택: 창업 지원사업' })
    expect(browseMock).toHaveBeenCalledWith(expect.objectContaining({ keyword: '', page: 1 }), expect.any(AbortSignal))
    expect(screen.getByText(/첨부파일은 포함되지 않으니/)).toBeTruthy()
    fireEvent.click(pick)
    await screen.findByRole('link', { name: '선택한 공고의 공식 원문 보기' })
    expect(screen.getByText('기존 공고에서 찾기').closest('details')?.open).toBe(false)
    expect(document.activeElement).toBe(screen.getByText('기존 공고에서 찾기'))
    expect(screen.getByRole('link', { name: '선택한 공고의 공식 원문 보기' }).getAttribute('href')).toBe('https://www.bizinfo.go.kr/notice/1')
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '창업 지원사업')
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '신청 기간: 2026-09-03 ~ 2026-09-21\n\n제공처 공식 본문 전체')
    expect(sourceMock).toHaveBeenCalledWith('BIZINFO', 'notice-1', expect.any(AbortSignal))
    fireEvent.click(screen.getByText('공고 주소 추가 · 선택'))
    expect(screen.getByRole('textbox', { name: '공고 1 주소' })).toHaveProperty('value', 'https://www.bizinfo.go.kr/notice/1')
    expect(screen.getByText(/공식 공고 본문을 가져왔습니다/)).toBeTruthy()
    expect(pick).toHaveProperty('disabled', false)
    expect(writes(fetch)).toHaveLength(0)
  })

  it('긴 본문은 공백과 이모지를 보존하며 여러 내용으로 나눈다', async () => {
    const program = catalogProgram({ title: '긴 공고' })
    const text = `  ${'가'.repeat(11997)}😀\n${'나'.repeat(12000)}  `
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    sourceMock.mockResolvedValueOnce(text)
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 긴 공고' }))
    await screen.findByRole('link', { name: '선택한 공고의 공식 원문 보기' })
    const inputs = screen.getAllByRole('textbox', { name: /공고 1 내용 \d+ · 필수/ }) as HTMLTextAreaElement[]
    expect(inputs.length).toBeGreaterThan(1)
    expect(inputs.map((input) => input.value).join('')).toBe(text)
    expect(inputs.every((input) => input.value.length <= 12000)).toBe(true)
  })

  it('문단 경계는 공백에서 나누고 기간 정보가 없으면 본문에 덧붙이지 않는다', async () => {
    const program = catalogProgram({ title: '긴 공고', applicationPeriod: '정보 없음' })
    const text = '지원 내용과 신청 조건을 확인하세요. '.repeat(1200)
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    sourceMock.mockResolvedValueOnce(text)
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 긴 공고' }))
    await screen.findByRole('link', { name: '선택한 공고의 공식 원문 보기' })
    const inputs = screen.getAllByRole('textbox', { name: /공고 1 내용 \d+ · 필수/ }) as HTMLTextAreaElement[]
    expect(inputs.length).toBeGreaterThan(1)
    expect(inputs.map((input) => input.value.trim()).join(' ')).toBe(text.trim())
  })

  it('길이 제한을 넘으면 내용을 자르지 않고 직접 입력을 안내한다', async () => {
    const program = catalogProgram({ title: '아주 긴 공고' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    sourceMock.mockResolvedValueOnce('가'.repeat(60001))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 아주 긴 공고' }))
    expect(await screen.findByText(/공고 내용이 너무 길어 가져올 수 없습니다/)).toBeTruthy()
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '')
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '')
  })

  it('본문을 가져오는 동안 직접 입력하면 요청을 취소하고 입력을 보존한다', async () => {
    const program = catalogProgram({ title: '공고' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    let finish: (value: string) => void = () => { throw new Error('조회가 시작되지 않았습니다.') }
    sourceMock.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 공고' }))
    expect(screen.getByText('공고 본문을 가져오고 있습니다.')).toBeTruthy()
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' }), { target: { value: '직접 입력한 내용' } })
    await waitFor(() => expect(sourceMock.mock.calls[0][2].aborted).toBe(true))
    await act(async () => { finish('늦게 도착한 본문') })
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '직접 입력한 내용')
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '')
  })

  it('본문을 가져오는 중에 취소할 수 있다', async () => {
    const program = catalogProgram({ title: '공고' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    let finish: (value: string) => void = () => { throw new Error('조회가 시작되지 않았습니다.') }
    sourceMock.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 공고' }))
    fireEvent.click(screen.getByRole('button', { name: '가져오기 취소' }))
    expect(sourceMock.mock.calls[0][2].aborted).toBe(true)
    await act(async () => { finish('늦게 도착한 본문') })
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '')
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '')
  })

  it('본문 조회 실패 후 다시 시도할 수 있다', async () => {
    const program = catalogProgram({ title: '공고' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    sourceMock.mockRejectedValueOnce(new Error('연결 오류')).mockResolvedValueOnce('공식 본문')
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 공고' }))
    fireEvent.click(await screen.findByRole('button', { name: '공고 본문 다시 가져오기' }))
    await screen.findByRole('link', { name: '선택한 공고의 공식 원문 보기' })
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '공식 본문')
  })

  it.each([
    [new SupportProgramSourceDocumentError(404), '공고 또는 공고 본문 조회 기능을 찾을 수 없습니다. 서버 상태를 확인해 주세요.'],
    [new SupportProgramSourceDocumentError(429), '요청이 많습니다. 잠시 후 다시 시도해 주세요.'],
    [new Error('서버 내부 비밀 오류'), '공고 본문을 가져오지 못했습니다. 다시 시도하거나 공식 공고를 확인하고 직접 입력해 주세요.'],
  ])('원문 조회 오류에 맞는 안전한 안내를 표시한다', async (error, message) => {
    const program = catalogProgram({ title: '오류 공고' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    sourceMock.mockRejectedValueOnce(error)
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 오류 공고' }))
    expect(await screen.findByText(message)).toBeTruthy()
    expect(screen.queryByText('서버 내부 비밀 오류')).toBeNull()
    expect(screen.getByRole('button', { name: '공고 본문 다시 가져오기' })).toBeTruthy()
  })

  it('원문 자동 조회를 지원하지 않는 제공처는 직접 입력하도록 안내한다', async () => {
    const program = catalogProgram({ sourceCode: 'MSIT', title: '미지원 공고', sourceUrl: 'https://www.msit.go.kr/bbs/view.do' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 미지원 공고' }))
    expect(screen.getByText(/이 제공처는 공고 본문을 자동으로 가져올 수 없습니다/)).toBeTruthy()
    expect(sourceMock).not.toHaveBeenCalled()
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '')
  })

  it('입력된 공고의 교체를 취소하면 기존 내용과 출처를 유지한다', async () => {
    const program = catalogProgram({ sourceCode: 'BIZINFO', id: 'notice-1', title: '다른 공고', sourceName: '기업마당', sourceUrl: 'https://www.bizinfo.go.kr/notice/1', organization: '서울시', summary: '변경 요약', targetDescription: '' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], page: 1, pageSize: 10, total: 1, totalPages: 1 }))
    const fetch = setup([saved]); open(); await selectSaved()
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    const pick = await screen.findByRole('button', { name: '공고 선택: 다른 공고' })
    expect(pick).toHaveProperty('disabled', false)
    fireEvent.click(pick)
    expect(within(screen.getByRole('region', { name: '공고 교체 확인' })).getByText(/출처 선택이 초기화됩니다/)).toBeTruthy()
    fireEvent.click(within(screen.getByRole('region', { name: '공고 교체 확인' })).getByRole('button', { name: '취소' }))
    expect(sourceMock).not.toHaveBeenCalled()
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '공식 공고')
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '창업 3년 이내 기업을 지원합니다.')
    showQuestions()
    expect(within(screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })).getAllByRole('checkbox')[0]).toHaveProperty('checked', true)
    expect(writes(fetch)).toHaveLength(0)
  })

  it('공고 교체를 확인하면 연결된 질문의 내용은 보존하고 출처만 초기화한다', async () => {
    const program = catalogProgram({ sourceCode: 'BIZINFO', id: 'notice-1', title: '새 공고', sourceName: '기업마당', sourceUrl: 'https://www.bizinfo.go.kr/notice/1', organization: '서울시', summary: '새 내용', targetDescription: '' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], page: 1, pageSize: 10, total: 1, totalPages: 1 }))
    const cited = { ...saved, content: { ...content, documents: [{ id: 'doc-1', title: '', source_url: '', chunks: [''] }, { id: 'doc-2', title: '유지할 공고', source_url: '', chunks: ['유지할 본문'] }], cases: [{ ...content.cases[0], expected_citation_orders: [0], answer: { text: '기존 비교 답변', status: 'ANSWERED' as const, citation_orders: [0] } }, { ...content.cases[0], id: 'Q02', document_id: 'doc-2', question: '다른 공고 질문' }] } }
    const fetch = setup([cited]); open(); await selectSaved()
    fireEvent.click(within(screen.getByRole('article', { name: '공고 1 입력' })).getByText('기존 공고에서 찾기'))
    const pick = await screen.findByRole('button', { name: '공고 선택: 새 공고' })
    fireEvent.click(pick)
    fireEvent.click(within(screen.getByRole('region', { name: '공고 교체 확인' })).getByRole('button', { name: '공고 교체' }))
    await screen.findByText(/질문·비교 답변과 사람이 확인할 내용, 잘못된 답변 기준을 새 공고에 맞게 직접 검토/)
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '새 공고')
    expect(screen.getByRole('textbox', { name: '공고 2 제목 · 필수' })).toHaveProperty('value', '유지할 공고')
    showQuestions()
    expect(screen.getByText(/공고가 교체되었습니다. 이 질문과 비교 답변/)).toBeTruthy()
    expect(within(screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })).getByRole('checkbox')).toHaveProperty('checked', false)
    expect(screen.getByRole('textbox', { name: '질문 1 내용 · 필수' })).toHaveProperty('value', '지원 대상은 누구인가요?')
    expect(screen.getByRole('textbox', { name: '질문 1 직접 작성한 비교용 답변 · 필수' })).toHaveProperty('value', '기존 비교 답변')
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await waitFor(() => expect(writes(fetch)).toHaveLength(1))
    const cases = JSON.parse(writes(fetch)[0][1]!.body as string).content.cases
    expect(cases[0]).toMatchObject({ expected_citation_orders: [], reference_facts: ['창업 3년 이내 기업'], forbidden_claims: ['모든 기업이 신청 가능'], answer: { text: '기존 비교 답변', citation_orders: [] } })
    expect(cases[1]).toMatchObject({ question: '다른 공고 질문', expected_citation_orders: [0] })
  })

  it('공고 교체 본문 조회가 실패하면 기존 공고와 질문 출처를 유지한다', async () => {
    const program = catalogProgram({ title: '새 공고' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    sourceMock.mockRejectedValueOnce(new Error('조회 실패'))
    const fetch = setup([saved]); open(); await selectSaved()
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 새 공고' }))
    fireEvent.click(within(screen.getByRole('region', { name: '공고 교체 확인' })).getByRole('button', { name: '공고 교체' }))
    expect((await screen.findByRole('alert')).textContent).toContain('공고 본문을 가져오지 못했습니다.')
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '공식 공고')
    showQuestions()
    expect(within(screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })).getAllByRole('checkbox')[0]).toHaveProperty('checked', true)
    expect(writes(fetch)).toHaveLength(0)
  })

  it('교체할 공고를 가져오는 동안 기존 내용을 수정하면 늦은 응답을 반영하지 않는다', async () => {
    const program = catalogProgram({ title: '새 공고' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], total: 1, totalPages: 1 }))
    let finish: (value: string) => void = () => { throw new Error('조회가 시작되지 않았습니다.') }
    sourceMock.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    setup([saved]); open(); await selectSaved()
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 새 공고' }))
    fireEvent.click(within(screen.getByRole('region', { name: '공고 교체 확인' })).getByRole('button', { name: '공고 교체' }))
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' }), { target: { value: '조회 중 수정한 내용' } })
    await waitFor(() => expect(sourceMock.mock.calls[0][2].aborted).toBe(true))
    await act(async () => { finish('늦게 도착한 새 공고 본문') })
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '공식 공고')
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '조회 중 수정한 내용')
    showQuestions()
    expect(within(screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })).getAllByRole('checkbox')[0]).toHaveProperty('checked', true)
  })

  it('공식 제공처와 다른 주소는 원문 링크로 열지 않는다', async () => {
    const program = catalogProgram({ sourceCode: 'BIZINFO', id: 'notice-1', title: '주소 확인 공고', sourceName: '기업마당', sourceUrl: 'https://invalid.example/notice/1', organization: '서울시', summary: '공고 요약', targetDescription: '' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], page: 1, pageSize: 10, total: 1, totalPages: 1 }))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    const pick = await screen.findByRole('button', { name: '공고 선택: 주소 확인 공고' })
    expect(screen.queryByRole('link', { name: '공식 공고 보기' })).toBeNull()
    fireEvent.click(pick)
    expect(screen.queryByRole('link', { name: '선택한 공고의 공식 원문 보기' })).toBeNull()
    expect(screen.getByText(/공고 제목이나 주소를 확인할 수 없습니다/)).toBeTruthy()
    fireEvent.click(screen.getByText('공고 주소 추가 · 선택'))
    expect(screen.getByRole('textbox', { name: '공고 1 주소' })).toHaveProperty('value', '')
  })

  it('목록 설명은 도움말을 열 때만 확인할 수 있다', async () => {
    const fetch = setup(); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    const help = screen.getByLabelText('평가 자료 관리 도움말')
    const details = help.closest('details')
    const explanation = screen.getByText('공고에 대한 AI 답변을 확인할 자료를 관리합니다.')
    expect(details?.open).toBe(false)
    expect(explanation.closest('details')).toBe(details)
    fireEvent.click(help)
    expect(details?.open).toBe(true)
    fireEvent.click(help)
    expect(details?.open).toBe(false)
    expect(screen.getByRole('button', { name: '새 평가 자료 만들기' })).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('공고 검색어와 페이지를 바꾸고 결과가 없으면 안내한다', async () => {
    const program = catalogProgram({ sourceCode: 'BIZINFO', id: 'notice-1', title: '첫 공고', sourceName: '기업마당', sourceUrl: 'https://www.bizinfo.go.kr/notice/1', organization: '서울시', summary: '요약', targetDescription: '' })
    browseMock.mockResolvedValueOnce(catalogPage({ programs: [program], page: 1, pageSize: 10, total: 11, totalPages: 2 }))
      .mockResolvedValueOnce(catalogPage({ programs: [program], page: 2, pageSize: 10, total: 11, totalPages: 2 }))
      .mockResolvedValueOnce(catalogPage({ programs: [], page: 1, pageSize: 10, total: 0, totalPages: 0 }))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    await screen.findByRole('button', { name: '공고 선택: 첫 공고' })
    fireEvent.click(screen.getByRole('button', { name: '다음 결과' }))
    await waitFor(() => expect(browseMock).toHaveBeenLastCalledWith(expect.objectContaining({ keyword: '', page: 2 }), expect.any(AbortSignal)))
    await screen.findByText('2 / 2 페이지 · 총 11개')
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 검색어' }), { target: { value: '  청년  ' } })
    fireEvent.click(screen.getByRole('button', { name: '공고 검색' }))
    expect(await screen.findByText('검색 결과가 없습니다. 다른 검색어를 입력해 주세요.')).toBeTruthy()
    expect(browseMock).toHaveBeenLastCalledWith(expect.objectContaining({ keyword: '청년', page: 1 }), expect.any(AbortSignal))
  })

  it('공고 조회가 잠시 실패하면 자동 재시도해 결과를 보여준다', async () => {
    browseMock.mockRejectedValueOnce(new Error('연결 오류')).mockResolvedValueOnce(catalogPage({ programs: [], page: 1, pageSize: 10, total: 0, totalPages: 0 }))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    vi.useFakeTimers()
    await act(async () => { fireEvent.click(screen.getByText('기존 공고에서 찾기')); await vi.advanceTimersByTimeAsync(0) })
    expect(browseMock).toHaveBeenCalledTimes(1)
    expect(screen.getByText(/연결을 다시 확인하고 있습니다/)).toBeTruthy()
    expect(screen.queryByText('공고를 불러오지 못했습니다. 다시 시도해 주세요.')).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(screen.getByText('검색 결과가 없습니다. 다른 검색어를 입력해 주세요.')).toBeTruthy()
    expect(browseMock).toHaveBeenCalledTimes(2)
  })

  it('자동 재시도도 실패하면 오류를 보이고 수동으로 다시 시도할 수 있다', async () => {
    browseMock.mockRejectedValueOnce(new Error('연결 오류')).mockRejectedValueOnce(new Error('연결 오류'))
      .mockRejectedValueOnce(new Error('연결 오류')).mockResolvedValueOnce(catalogPage({ programs: [], page: 1, pageSize: 10, total: 0, totalPages: 0 }))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    vi.useFakeTimers()
    await act(async () => { fireEvent.click(screen.getByText('기존 공고에서 찾기')); await vi.advanceTimersByTimeAsync(0) })
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(browseMock).toHaveBeenCalledTimes(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(8000) })
    expect(browseMock).toHaveBeenCalledTimes(3)
    expect(screen.getByText('공고를 불러오지 못했습니다. 다시 시도해 주세요.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '다시 시도' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByText('검색 결과가 없습니다. 다른 검색어를 입력해 주세요.')).toBeTruthy()
    expect(browseMock).toHaveBeenCalledTimes(4)
  })

  it('공고 선택을 닫으면 대기 중인 자동 재시도를 취소한다', async () => {
    browseMock.mockRejectedValue(new Error('연결 오류'))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    vi.useFakeTimers()
    await act(async () => { fireEvent.click(screen.getByText('기존 공고에서 찾기')); await vi.advanceTimersByTimeAsync(0) })
    const firstSignal = browseMock.mock.calls[0][1]!
    await act(async () => { fireEvent.click(screen.getByText('기존 공고에서 찾기')); await vi.advanceTimersByTimeAsync(0) })
    expect(firstSignal.aborted).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(browseMock).toHaveBeenCalledTimes(1)
  })

  it('검색어를 바꾸면 이전 요청의 자동 재시도를 취소한다', async () => {
    browseMock.mockRejectedValueOnce(new Error('연결 오류')).mockResolvedValue(catalogPage({ programs: [], page: 1, pageSize: 10, total: 0, totalPages: 0 }))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    vi.useFakeTimers()
    await act(async () => { fireEvent.click(screen.getByText('기존 공고에서 찾기')); await vi.advanceTimersByTimeAsync(0) })
    const firstSignal = browseMock.mock.calls[0][1]!
    const search = screen.getByRole('textbox', { name: '공고 1 검색어' })
    await act(async () => {
      fireEvent.change(search, { target: { value: '창업' } })
      fireEvent.keyDown(search, { key: 'Enter' })
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(firstSignal.aborted).toBe(true)
    expect(browseMock).toHaveBeenLastCalledWith(expect.objectContaining({ keyword: '창업' }), expect.any(AbortSignal))
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(browseMock).toHaveBeenCalledTimes(2)
  })

  it('공식 본문 조회에 실패하면 직접 입력하도록 안내한다', async () => {
    const program = catalogProgram({ sourceCode: 'BIZINFO', id: 'notice-1', title: '내용 없는 공고', sourceName: '기업마당', sourceUrl: 'https://www.bizinfo.go.kr/notice/1', organization: '서울시', summary: '', targetDescription: '' })
    browseMock.mockResolvedValue(catalogPage({ programs: [program], page: 1, pageSize: 10, total: 1, totalPages: 1 }))
    sourceMock.mockRejectedValueOnce(new Error('원문 없음'))
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('기존 공고에서 찾기'))
    fireEvent.click(await screen.findByRole('button', { name: '공고 선택: 내용 없는 공고' }))
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '')
    expect(await screen.findByText(/공고 본문을 가져오지 못했습니다/)).toBeTruthy()
  })

  it('새 자료를 만들 때 실제 입력 예시를 안내한다', async () => {
    const fetch = setup(); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    expect(screen.queryByRole('link', { name: '기본 제공 자료로 시작하기' })).toBeNull()
    expect(screen.getAllByRole('button', { name: '새 평가 자료 만들기' })).toHaveLength(1)
    expect(screen.queryByRole('textbox', { name: '자료 이름 · 필수' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    const help = screen.getByLabelText('공고 입력 도움말')
    const details = help.closest('details')
    expect(help.tagName).toBe('SUMMARY')
    expect(details?.open).toBe(false)
    help.focus()
    expect(document.activeElement).toBe(help)
    fireEvent.click(help)
    expect(details?.open).toBe(true)
    expect(screen.getByText('공고 내용: 창업 3년 이내 기업이 신청할 수 있습니다.')).toBeTruthy()
    fireEvent.click(help)
    expect(details?.open).toBe(false)
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toBeTruthy()
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('단계별 도움말은 접혀 있고 중요한 안내와 필수 항목은 계속 보인다', async () => {
    const fetch = setup([saved]); open(); await selectSaved()
    const notice = screen.getByText('공고를 고르고 질문을 만들어 보세요')
    expect(notice.closest('details:not([open])')).toBe(screen.getByLabelText('공고 입력 도움말').closest('details'))
    const addressOptions = screen.getByText('공고 주소 추가 · 선택')
    expect(addressOptions.closest('details')?.open).toBe(false)
    fireEvent.click(addressOptions)
    expect(screen.getByText(/주소만으로 공고 내용이나 첨부파일을 가져오지 않습니다/).closest('details')?.open).toBe(true)
    const documentHelp = screen.getByLabelText('공고 입력 도움말')
    expect(documentHelp.closest('details')?.open).toBe(false)
    fireEvent.click(documentHelp)
    expect(notice.closest('details')?.open).toBe(true)
    expect(screen.queryByText(/자료를 저장하거나 등록할 때는 AI가 실행되지 않습니다/)).toBeNull()
    expect(screen.getByText('공고를 고르고 질문을 만들어 보세요').closest('details')?.open).toBe(true)
    expect(screen.getByText('질문: 누가 신청할 수 있나요?').closest('details')?.open).toBe(true)
    expect(screen.getByText(/여러 공고를 넣으면 질문마다 사용할 공고 하나를 고릅니다/).closest('details')?.open).toBe(true)
    showQuestions()
    const help = screen.getByLabelText('질문 작성 도움말')
    const details = help.closest('details')
    expect(details?.open).toBe(false)
    expect(screen.getByRole('textbox', { name: '질문 1 내용 · 필수' })).toBeTruthy()
    expect(screen.getByRole('textbox', { name: '질문 1 직접 작성한 비교용 답변 · 필수' })).toBeTruthy()
    const explanation = screen.getByText('AI에게 낼 질문과 비교할 답변을 준비합니다')
    expect(explanation.closest('details:not([open])')).toBe(details)
    help.focus()
    expect(document.activeElement).toBe(help)
    fireEvent.click(help)
    expect(details?.open).toBe(true)
    expect(screen.getByText(/질문: 누가 신청할 수 있나요/).closest('details')?.open).toBe(true)
    expect(screen.getByText(/사람이 따로 확인할 내용이 있다면 선택 항목에 적을 수 있습니다/).closest('details')?.open).toBe(true)
    expect(screen.getByText(/선택한 공고 내용은 AI가 표시해야 할 출처와 직접 쓴 비교 답변의 출처로 함께 사용합니다/).closest('details')?.open).toBe(true)
    expect(screen.getByText(/출처 선택은 비교 기준이며 AI에게 전달할 내용을 고르는 기능은 아닙니다/).closest('details')?.open).toBe(true)
    const noAnswer = screen.getByText('공고에 답이 없다면?')
    fireEvent.click(noAnswer)
    expect(screen.getByText(/공고 내용으로 답할 수 있어요.*체크를 해제하세요/).closest('details')?.open).toBe(true)
    fireEvent.click(help)
    expect(details?.open).toBe(false)
    showPublish()
    const publishHelpButton = screen.getByLabelText('평가 준비 도움말')
    const publishHelp = publishHelpButton.closest('details')
    expect(publishHelp?.open).toBe(false)
    publishHelpButton.focus()
    expect(document.activeElement).toBe(publishHelpButton)
    fireEvent.click(publishHelpButton)
    expect(publishHelp?.open).toBe(true)
    expect(within(publishHelp!).getByText(/지금까지 입력한 내용을 저장합니다/)).toBeTruthy()
    expect(within(publishHelp!).getByText(/필수 항목을 채우고 임시 저장한 다음 등록을 확인하세요/)).toBeTruthy()
    expect(within(publishHelp!).getByText(/등록한 자료는 새 평가에서 선택할 수 있습니다/)).toBeTruthy()
    expect(within(publishHelp!).getByText(/고친 내용을 다시 등록해야 변경된 내용이 새 평가에 반영됩니다/)).toBeTruthy()
    expect(within(publishHelp!).getByText(/이전 버전과 평가 결과는 그대로 남습니다/)).toBeTruthy()
    expect(within(publishHelp!).getByText(/저장이나 등록만으로 AI가 실행되지 않습니다/)).toBeTruthy()
    fireEvent.click(publishHelpButton)
    expect(publishHelp?.open).toBe(false)
    expect(screen.getByText('질문 1 직접 작성한 비교용 답변을 입력하세요.')).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('기본 입력은 공고 하나이며 선택 메뉴에서 내용을 나누거나 다른 공고를 추가한다', async () => {
    const fetch = setup(); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' }), { target: { value: '창업 지원' } })
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' }), { target: { value: '창업 3년 이내' } })
    const extra = screen.getByText('공고나 내용을 더 넣기 · 선택')
    expect(extra.closest('details')?.open).toBe(false)
    const options = extra.closest('details')
    expect(screen.getByRole('button', { name: '다른 공고 추가' }).closest('details')).toBe(options)
    expect(screen.getByRole('button', { name: '공고 1에 내용 나눠 추가' }).closest('details')).toBe(options)
    fireEvent.click(extra)
    expect(extra.closest('details')?.open).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: '공고 1에 내용 나눠 추가' }))
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 내용 2 · 필수' }), { target: { value: '신청 기간 3월' } })
    fireEvent.click(screen.getByRole('button', { name: '다른 공고 추가' }))
    fireEvent.change(screen.getByRole('textbox', { name: '공고 2 제목 · 필수' }), { target: { value: '청년 지원' } })
    fireEvent.click(extra)
    expect(extra.closest('details')?.open).toBe(false)
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '창업 지원')
    expect(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' })).toHaveProperty('value', '창업 3년 이내')
    expect(screen.getByRole('textbox', { name: '공고 1 내용 2 · 필수' })).toHaveProperty('value', '신청 기간 3월')
    expect(screen.getByRole('textbox', { name: '공고 2 제목 · 필수' })).toHaveProperty('value', '청년 지원')
    showQuestions(); showDocuments()
    expect(screen.getByRole('textbox', { name: '공고 1 내용 2 · 필수' })).toHaveProperty('value', '신청 기간 3월')
    expect(screen.getByRole('textbox', { name: '공고 2 제목 · 필수' })).toHaveProperty('value', '청년 지원')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('공고는 세 개, 공고 내용은 다섯 개까지만 추가할 수 있다', async () => {
    setup(); open(); await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByText('공고나 내용을 더 넣기 · 선택'))
    expect(screen.queryByText('공고 1의 내용은 최대 5개까지 추가할 수 있습니다.')).toBeNull()
    expect(screen.queryByText('공고는 최대 3개까지 추가할 수 있습니다.')).toBeNull()
    for (let n = 0; n < 4; n += 1) fireEvent.click(screen.getByRole('button', { name: '공고 1에 내용 나눠 추가' }))
    expect(screen.getByRole('textbox', { name: '공고 1 내용 5 · 필수' })).toBeTruthy()
    expect(screen.getByRole('button', { name: '공고 1에 내용 나눠 추가' })).toHaveProperty('disabled', true)
    expect(screen.getByText('공고 1의 내용은 최대 5개까지 추가할 수 있습니다.')).toBeTruthy()
    for (let n = 0; n < 2; n += 1) fireEvent.click(screen.getByRole('button', { name: '다른 공고 추가' }))
    expect(screen.getByRole('textbox', { name: '공고 3 제목 · 필수' })).toBeTruthy()
    expect(screen.getByRole('button', { name: '다른 공고 추가' })).toHaveProperty('disabled', true)
    expect(screen.getByText('공고는 최대 3개까지 추가할 수 있습니다.')).toBeTruthy()
  })

  it('처음 불러올 때 포커스를 빼앗지 않고 화면 전환 후 해당 제목에 포커스를 둔다', async () => {
    const other = document.createElement('button')
    other.textContent = '화면 밖 작업'
    document.body.appendChild(other)
    other.focus()
    try {
      const fetch = setup(); open()
      await screen.findByText('아직 직접 만든 자료가 없습니다.')
      expect(document.activeElement).toBe(other)
      fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
      await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '새 자료 작성' })))
      fireEvent.click(screen.getByRole('button', { name: '자료 목록으로' }))
      await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '평가 자료 만들기' })))
      expect(writes(fetch)).toHaveLength(0)
    } finally {
      other.remove()
    }
  })

  it('단계 사이를 이동해도 작성 중인 내용을 보존하고 자동 저장하지 않는다', async () => {
    const fetch = setup([saved]); open(); await selectSaved()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '편집 중인 자료' } })
    showQuestions()
    fireEvent.change(screen.getByRole('textbox', { name: '질문 1 내용 · 필수' }), { target: { value: '신청할 수 있나요?' } })
    showDocuments()
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toHaveProperty('value', '편집 중인 자료')
    showQuestions()
    expect(screen.getByRole('textbox', { name: '질문 1 내용 · 필수' })).toHaveProperty('value', '신청할 수 있나요?')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('공고와 질문 누락 항목을 나누고 각 입력 단계로 이동한다', async () => {
    const incomplete = { ...saved, content: { ...content, documents: [{ ...content.documents[0], title: '' }] } }
    const fetch = setup([incomplete]); open(); await selectSaved(); showPublish()
    expect(screen.getByRole('heading', { name: '3. 입력 내용 확인' })).toBeTruthy()
    expect(screen.getByText(/필수 항목 [0-9]+개가 빠져 있어 현재 내용을 등록할 수 없습니다\./)).toBeTruthy()
    expect(screen.getByText('‘입력하러 가기’를 눌러 빠진 항목을 채워 주세요. 임시 저장에도 자료 이름이 필요합니다.')).toBeTruthy()
    const documents = screen.getByRole('region', { name: '공고 입력 확인' })
    const questions = screen.getByRole('region', { name: '질문·비교 답변 확인' })
    expect(within(documents).getByText('공고 1의 제목을 입력하세요.')).toBeTruthy()
    expect(within(questions).getByText('질문 1 직접 작성한 비교용 답변을 입력하세요.')).toBeTruthy()
    fireEvent.click(within(documents).getByRole('button', { name: '공고 1의 제목을 입력하세요. 입력하러 가기' }))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '1. 공고 내용을 알려주세요' })))
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toBeTruthy()
    showPublish()
    fireEvent.click(within(screen.getByRole('region', { name: '질문·비교 답변 확인' })).getByRole('button', { name: '질문 1 직접 작성한 비교용 답변을 입력하세요. 입력하러 가기' }))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '2. 질문과 비교 답변을 적어주세요' })))
    expect(screen.getByRole('textbox', { name: '질문 1 직접 작성한 비교용 답변 · 필수' })).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('필수 항목을 입력하면 미완료에서 완료로 바뀌고 목록에 계속 남는다', async () => {
    const incomplete = { ...saved, content: { ...content, documents: [{ ...content.documents[0], title: '' }] } }
    const fetch = setup([incomplete]); open(); await selectSaved(); showPublish()
    const documents = screen.getByRole('region', { name: '공고 입력 확인' })
    const missingTitle = within(documents).getByText('공고 1의 제목을 입력하세요.').closest('li')
    expect(missingTitle?.textContent).toContain('입력 필요')
    expect(within(documents).getByText('자료 이름').closest('li')?.textContent).toContain('입력 완료')
    expect(screen.getByRole('region', { name: '질문·비교 답변 확인' })).toBeTruthy()
    fireEvent.click(within(documents).getByRole('button', { name: '공고 1의 제목을 입력하세요. 입력하러 가기' }))
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' }), { target: { value: '공식 공고' } })
    showPublish()
    const updated = screen.getByRole('region', { name: '공고 입력 확인' })
    expect(within(updated).getByText('공고 1 제목').closest('li')?.textContent).toContain('입력 완료')
    expect(within(updated).queryByRole('button', { name: '공고 1의 제목을 입력하세요. 입력하러 가기' })).toBeNull()
    expect(screen.getByRole('region', { name: '질문·비교 답변 확인' }).textContent).toContain('입력 필요')
    fireEvent.click(within(updated).getByRole('button', { name: '공고 1 제목 수정하러 가기' }))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '1. 공고 내용을 알려주세요' })))
    const titleInput = screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })
    expect(titleInput).toHaveProperty('value', '공식 공고')
    fireEvent.change(titleInput, { target: { value: '다시 수정한 공고' } })
    showPublish()
    expect(within(screen.getByRole('region', { name: '공고 입력 확인' })).getByText('공고 1 제목').closest('li')?.textContent).toContain('입력 완료')
    showDocuments()
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toHaveProperty('value', '다시 수정한 공고')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('필수 입력을 모두 마쳐도 공고와 질문별 완료 상태를 계속 보여준다', async () => {
    const complete = { ...saved, content: { ...content, cases: [{ ...content.cases[0], answer: { text: '창업 3년 이내 기업', status: 'ANSWERED' as const, citation_orders: [0] } }] } }
    const fetch = setup([complete]); open(); await selectSaved(); showPublish()
    const documents = screen.getByRole('region', { name: '공고 입력 확인' })
    const questions = screen.getByRole('region', { name: '질문·비교 답변 확인' })
    expect(within(documents).getByText('공고 1 제목').closest('li')?.textContent).toContain('입력 완료')
    expect(within(questions).getByText('질문 1 답변 출처').closest('li')?.textContent).toContain('입력 완료')
    expect(within(documents).queryByText('입력 필요')).toBeNull()
    expect(within(questions).queryByText('입력 필요')).toBeNull()
    expect(screen.getByRole('button', { name: '평가 자료 등록 내용 확인' })).toHaveProperty('disabled', false)
    expect(writes(fetch)).toHaveLength(0)
  })

  it('공고가 여러 개일 때 완료된 공고 선택은 질문 단계에서 수정한다', async () => {
    const secondDocument = { ...content.documents[0], id: 'doc-2', title: '두 번째 공고' }
    const fetch = setup([{ ...saved, content: { ...content, documents: [content.documents[0], secondDocument] } }])
    open(); await selectSaved(); showPublish()
    const questions = screen.getByRole('region', { name: '질문·비교 답변 확인' })
    fireEvent.click(within(questions).getByRole('button', { name: '질문 1 공고 선택 수정하러 가기' }))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '2. 질문과 비교 답변을 적어주세요' })))
    const select = screen.getByRole('combobox', { name: '질문 1 제공할 공고' })
    expect(select).toHaveProperty('value', 'doc-1')
    fireEvent.change(select, { target: { value: 'doc-2' } })
    expect(select).toHaveProperty('value', 'doc-2')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('공고에 답이 없는 질문은 선택하지 않는 출처를 누락으로 표시하지 않는다', async () => {
    const noAnswer = { ...saved, content: { ...content, cases: [{ ...content.cases[0], expected_status: 'INSUFFICIENT_EVIDENCE' as const, expected_citation_orders: [], answer: { text: '공고에 답이 없습니다.', status: 'INSUFFICIENT_EVIDENCE' as const, citation_orders: [] } }] } }
    const fetch = setup([noAnswer]); open(); await selectSaved(); showPublish()
    const questions = screen.getByRole('region', { name: '질문·비교 답변 확인' })
    expect(within(questions).getByText('질문 1 직접 작성한 비교용 답변').closest('li')?.textContent).toContain('입력 완료')
    expect(within(questions).queryByText('입력 필요')).toBeNull()
    expect(within(questions).queryByText('질문 1 답변 출처')).toBeNull()
    expect(screen.getByRole('button', { name: '평가 자료 등록 내용 확인' })).toHaveProperty('disabled', false)
    expect(writes(fetch)).toHaveLength(0)
  })

  it('완료된 두 번째 질문도 수정하러 이동하고 입력을 보존한다', async () => {
    const second = { ...content.cases[0], id: 'Q02', question: '두 번째 질문' }
    const fetch = setup([{ ...saved, content: { ...content, cases: [content.cases[0], second] } }])
    open(); await selectSaved(); showPublish()
    const questions = screen.getByRole('region', { name: '질문·비교 답변 확인' })
    fireEvent.click(within(questions).getByRole('button', { name: '질문 2 내용 수정하러 가기' }))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '2. 질문과 비교 답변을 적어주세요' })))
    const question = screen.getByRole('textbox', { name: '질문 2 내용 · 필수' })
    expect(question).toHaveProperty('value', '두 번째 질문')
    fireEvent.change(question, { target: { value: '수정한 두 번째 질문' } })
    showPublish(); showQuestions()
    expect(screen.getByRole('textbox', { name: '질문 2 내용 · 필수' })).toHaveProperty('value', '수정한 두 번째 질문')
    expect(screen.getByRole('textbox', { name: '질문 1 내용 · 필수' })).toHaveProperty('value', content.cases[0].question)
    expect(writes(fetch)).toHaveLength(0)
  })

  it('게시 전 누락 항목에서 두 번째 질문의 입력 위치로 바로 이동한다', async () => {
    const second = { ...content.cases[0], id: 'Q02', question: '두 번째 질문' }
    const fetch = setup([{ ...saved, content: { ...content, cases: [content.cases[0], second] } }])
    open(); await selectSaved(); showPublish()
    expect(screen.getByText('질문 2 직접 작성한 비교용 답변을 입력하세요.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '질문 2 직접 작성한 비교용 답변을 입력하세요. 입력하러 가기' }))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '2. 질문과 비교 답변을 적어주세요' })))
    expect(screen.getByRole('textbox', { name: '질문 2 직접 작성한 비교용 답변 · 필수' })).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('질문을 추가하면 새 질문이 펼쳐져 바로 입력할 수 있다', async () => {
    const fetch = setup([saved]); open(); await selectSaved(); showQuestions()
    fireEvent.click(screen.getByRole('button', { name: '질문 추가' }))
    expect(screen.getByRole('textbox', { name: '질문 2 내용 · 필수' })).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('사람 검토 메모 없이 비교 답변만으로 저장하고 등록을 준비할 수 있다', async () => {
    const complete = { ...saved, content: { ...content, cases: [{ ...content.cases[0], reference_facts: [], answer: { text: '창업 3년 이내 기업입니다.', status: 'ANSWERED' as const, citation_orders: [0] } }] } }
    const fetch = setup([complete]); open(); await selectSaved(); showQuestions()
    fireEvent.click(screen.getByText('사람이 확인할 내용 추가 · 선택'))
    fireEvent.change(screen.getByRole('textbox', { name: '질문 1 답변을 확인할 때 살펴볼 내용 · 선택 · 한 줄에 하나' }), { target: { value: '  \n ' } })
    showPublish()
    expect(screen.queryByText('질문 1 답변을 확인할 때 살펴볼 내용을 입력하세요.')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(JSON.parse(writes(fetch)[0][1]!.body as string).content.cases[0].reference_facts).toEqual([])
    expect(screen.getByRole('button', { name: '평가 자료 등록 내용 확인' })).toHaveProperty('disabled', false)
    expect(writes(fetch)).toHaveLength(1)
  })

  it('기존 사람이 작성한 검토 메모는 비교 답변만 수정해도 보존한다', async () => {
    const complete = { ...saved, content: { ...content, cases: [{ ...content.cases[0], answer: { text: '기존 답변', status: 'ANSWERED' as const, citation_orders: [0] } }] } }
    const fetch = setup([complete]); open(); await selectSaved(); showQuestions()
    fireEvent.click(screen.getByText('사람이 확인할 내용 추가 · 선택 · 입력됨'))
    expect(screen.getByRole('textbox', { name: '질문 1 답변을 확인할 때 살펴볼 내용 · 선택 · 한 줄에 하나' })).toHaveProperty('value', '창업 3년 이내 기업')
    fireEvent.change(screen.getByRole('textbox', { name: '질문 1 직접 작성한 비교용 답변 · 필수' }), { target: { value: '수정한 비교 답변' } })
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(JSON.parse(writes(fetch)[0][1]!.body as string).content.cases[0].reference_facts).toEqual(['창업 3년 이내 기업'])
  })

  it('금지 주장은 선택이며 빈 줄을 제거해 저장하고 게시할 수 있다', async () => {
    const complete = { ...saved, content: { ...content, cases: [{ ...content.cases[0], answer: { text: '창업 3년 이내 기업', status: 'ANSWERED' as const, citation_orders: [0] } }] } }
    const fetch = setup([complete]); open(); await selectSaved(); showQuestions()
    expect(screen.queryByRole('combobox', { name: '질문 1 제공할 공고' })).toBeNull()
    expect(screen.getByText(/제공할 공고: 공식 공고/)).toBeTruthy()
    fireEvent.click(screen.getByText('잘못된 답변 예시 추가 · 선택'))
    fireEvent.change(screen.getByRole('textbox', { name: /질문 1 답변에 들어가면 안 되는 내용/ }), { target: { value: '  \n  ' } })
    showPublish()
    expect(screen.queryByText(/하면 안 되는 주장을 입력하세요/)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    const submitted = JSON.parse(writes(fetch)[0][1]!.body as string)
    expect(submitted.content.cases[0].forbidden_claims).toEqual([])
    expect(submitted.content.cases[0].reference_facts).toEqual(['창업 3년 이내 기업'])
    expect(screen.getByRole('button', { name: '평가 자료 등록 내용 확인' })).toHaveProperty('disabled', false)
  })

  it('조회와 입력만으로 실행하거나 저장하지 않고 답변 없는 초안을 저장한다', async () => {
    const fetch = setup(); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.click(screen.getByLabelText('공고 입력 도움말'))
    expect(screen.getByText('공고 내용: 창업 3년 이내 기업이 신청할 수 있습니다.')).toBeTruthy()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: content.title } })
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' }), { target: { value: '공식 공고' } })
    fireEvent.change(screen.getByRole('textbox', { name: '공고 1 내용 1 · 필수' }), { target: { value: '원문 내용' } })
    showQuestions()
    fireEvent.change(screen.getByRole('textbox', { name: '질문 1 내용 · 필수' }), { target: { value: '지원 대상은?' } })
    expect(writes(fetch)).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(writes(fetch)).toHaveLength(1)
    const [url, options] = writes(fetch)[0]
    expect(url).toBe('/api/v1/ops/datasets')
    expect(options?.headers).toEqual({ 'Content-Type': 'application/json', 'X-CSRFToken': 'csrf-test' })
    expect(JSON.parse(options!.body as string)).toMatchObject({ expected_version: 0, request_id: expect.any(String), content: { title: content.title, cases: [{ answer: null }] } })
    showPublish()
    expect(screen.getByText(/필수 항목 [0-9]+개가 빠져 있어 현재 내용을 등록할 수 없습니다\./)).toBeTruthy()
    expect(screen.getByText('‘입력하러 가기’를 눌러 빠진 항목을 채워 주세요. 임시 저장에도 자료 이름이 필요합니다.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: '평가 자료 등록 내용 확인' })).toBeNull()
    expect(screen.getByRole('button', { name: '빠진 항목 입력하기' })).toBeTruthy()
    expect(screen.getByText('질문 1 직접 작성한 비교용 답변을 입력하세요.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '질문 1 직접 작성한 비교용 답변을 입력하세요. 입력하러 가기' }))
    expect(screen.getByRole('textbox', { name: '질문 1 직접 작성한 비교용 답변 · 필수' })).toBeTruthy()
    expect(fetch.mock.calls.every(([url]) => String(url).startsWith('/api/v1/ops/datasets') || url === '/api/v1/ops/session')).toBe(true)
  })

  it('필수 내용이 빠져도 자료 이름을 입력하면 초안을 임시 저장할 수 있다', async () => {
    const fetch = setup(); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    showPublish()
    const registration = screen.getByRole('region', { name: '자료 버전 게시와 보관' })
    expect(within(registration).getByText('임시 저장하려면 자료 이름이 필요합니다.')).toBeTruthy()
    const progress = within(registration).getByRole('list', { name: '평가 자료 준비 상태' })
    expect(within(progress).getByText('저장 전')).toBeTruthy()
    expect(within(progress).getByText('등록된 버전 없음')).toBeTruthy()
    expect(within(registration).getByRole('button', { name: '빠진 항목 입력하기' })).toBeTruthy()
    expect(within(registration).getByRole('button', { name: '임시 저장' })).toHaveProperty('disabled', true)
    expect(screen.queryByRole('button', { name: '평가 자료 등록 내용 확인' })).toBeNull()
    expect(writes(fetch)).toHaveLength(0)
    showDocuments()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '나중에 완성할 자료' } })
    showPublish()
    expect(screen.getAllByRole('button', { name: '임시 저장' })).toHaveLength(1)
    expect(within(screen.getByRole('region', { name: '자료 버전 게시와 보관' })).getByRole('button', { name: '임시 저장' })).toHaveProperty('disabled', false)
    expect(screen.getByText(/필수 항목 [0-9]+개가 빠져 있어 현재 내용을 등록할 수 없습니다\./)).toBeTruthy()
    expect(screen.getByText('‘입력하러 가기’를 눌러 빠진 항목을 채워 주세요. 임시 저장에도 자료 이름이 필요합니다.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(writes(fetch)).toHaveLength(1)
    expect(screen.queryByRole('button', { name: '평가 자료 등록 내용 확인' })).toBeNull()
    expect(screen.getByRole('button', { name: '빠진 항목 입력하기' })).toBeTruthy()
    expect(within(screen.getByRole('list', { name: '평가 자료 준비 상태' })).getByText('저장됨')).toBeTruthy()
  })

  it('등록 준비에서 빠진 항목을 누르면 해당 입력 단계로 이동하고 저장하지 않는다', async () => {
    const fetch = setup(); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    showPublish()
    const progress = screen.getByRole('list', { name: '평가 자료 준비 상태' })
    expect(within(progress).getByText(/입력 필요/)).toBeTruthy()
    expect(within(progress).getByText('저장 전')).toBeTruthy()
    expect(within(progress).getByText('등록된 버전 없음')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '빠진 항목 입력하기' }))
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('저장 답변을 입력한 뒤 초안 저장과 명시적 게시를 분리한다', async () => {
    const fetch = setup([saved]); open(); await selectSaved()
    showQuestions()
    fireEvent.change(screen.getByRole('textbox', { name: '질문 1 직접 작성한 비교용 답변 · 필수' }), { target: { value: '창업 3년 이내 기업이 대상입니다.' } })
    expect(within(screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })).getByRole('checkbox', { name: /공고 내용 1/ })).toHaveProperty('checked', true)
    showPublish()
    expect(screen.getByText('입력을 마쳤습니다. 아래에서 임시 저장해 주세요.')).toBeTruthy()
    expect(screen.queryByText(/필수 항목 [0-9]+개가 빠져 있어 현재 내용을 등록할 수 없습니다\./)).toBeNull()
    expect(screen.queryByRole('button', { name: '평가 자료 등록 내용 확인' })).toBeNull()
    expect(screen.getAllByRole('button', { name: '임시 저장' })).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(screen.getByText('입력을 마쳤습니다. 아래에서 평가 자료 등록 내용을 확인해 주세요.')).toBeTruthy()
    expect(writes(fetch)[0][1]?.method).toBe('PUT')
    fireEvent.click(screen.getByRole('button', { name: '평가 자료 등록 내용 확인' }))
    expect(screen.getByText('아래에서 등록할 내용을 확인해 주세요.')).toBeTruthy()
    expect(writes(fetch)).toHaveLength(1)
    expect(within(screen.getByRole('region', { name: '게시 최종 확인' })).getByText(/등록만으로 AI 답변이 생성되거나 평가 결과가 승인되지는 않습니다/ )).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '확인하고 평가 자료로 등록' }))
    await screen.findByText(/새 평가에서 선택할 자료 버전을 게시했습니다/)
    expect(writes(fetch)[1][0]).toBe(`/api/v1/ops/datasets/${id}/publish`)
    expect(JSON.parse(writes(fetch)[1][1]!.body as string)).toMatchObject({ expected_version: 2 })
  })

  it.each(['출처 먼저', '답변 먼저'])('%s 작성해도 선택한 출처가 두 답변에 저장된다', async (order) => {
    const initial = { ...saved, content: { ...content, cases: [{ ...content.cases[0], expected_citation_orders: [], answer: null }] } }
    const fetch = setup([initial]); open(); await selectSaved(); showQuestions()
    const source = screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })
    const checkbox = within(source).getByRole('checkbox', { name: /공고 내용 2/ })
    const answer = screen.getByRole('textbox', { name: '질문 1 직접 작성한 비교용 답변 · 필수' })
    const chooseSource = () => fireEvent.click(checkbox)
    const enterAnswer = () => fireEvent.change(answer, { target: { value: '비교할 답변' } })
    if (order === '출처 먼저') { chooseSource(); enterAnswer() } else { enterAnswer(); chooseSource() }
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(JSON.parse(writes(fetch)[0][1]!.body as string).content.cases[0]).toMatchObject({
      expected_citation_orders: [1], answer: { text: '비교할 답변', status: 'ANSWERED', citation_orders: [1] },
    })
  })

  it.each(['답변 작성 전', '답변 작성 후'])('%s 답변 불가를 선택하면 두 답변 상태와 출처를 함께 저장한다', async (order) => {
    const initial = { ...saved, content: { ...content, cases: [{ ...content.cases[0], expected_citation_orders: [0], answer: null }] } }
    const fetch = setup([initial]); open(); await selectSaved(); showQuestions()
    const answerability = screen.getByRole('checkbox', { name: '질문 1 공고 내용으로 답할 수 있어요' })
    const answer = screen.getByRole('textbox', { name: '질문 1 직접 작성한 비교용 답변 · 필수' })
    const enterAnswer = () => fireEvent.change(answer, { target: { value: '공고에서 확인할 수 없습니다.' } })
    if (order === '답변 작성 전') { fireEvent.click(answerability); enterAnswer() }
    else { enterAnswer(); fireEvent.click(answerability) }
    expect(screen.queryByRole('checkbox', { name: '질문 1 공고에 답이 없어 비교용 답변을 보류했어요' })).toBeNull()
    expect(screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })).toHaveProperty('disabled', true)
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(JSON.parse(writes(fetch)[0][1]!.body as string).content.cases[0]).toMatchObject({
      expected_status: 'INSUFFICIENT_EVIDENCE', expected_citation_orders: [],
      answer: { status: 'INSUFFICIENT_EVIDENCE', citation_orders: [] },
    })
    showQuestions()
    fireEvent.click(screen.getByRole('checkbox', { name: '질문 1 공고 내용으로 답할 수 있어요' }))
    const source = screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })
    expect(source).toHaveProperty('disabled', false)
    expect(within(source).getByRole('checkbox', { name: /공고 내용 1/ })).toHaveProperty('checked', false)
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await waitFor(() => expect(writes(fetch)).toHaveLength(2))
    expect(JSON.parse(writes(fetch)[1][1]!.body as string).content.cases[0]).toMatchObject({
      expected_status: 'ANSWERED', expected_citation_orders: [], answer: { status: 'ANSWERED', citation_orders: [] },
    })
  })

  it('이전에 다른 출처로 저장한 자료는 열기와 다른 항목 수정만으로 바뀌지 않고, 명시적으로 합칠 수 있다', async () => {
    const initial = { ...saved, content: { ...content, cases: [{ ...content.cases[0], expected_citation_orders: [0], answer: { text: '기존 답변', status: 'ANSWERED' as const, citation_orders: [1] } }] } }
    const fetch = setup([initial]); open(); await selectSaved(); showQuestions()
    expect(screen.getByText(/기존에 저장된 출처가 서로 다릅니다/)).toBeTruthy()
    expect(screen.getByText(/AI 답변 출처: 공고 내용 1/)).toBeTruthy()
    expect(screen.getByText(/비교 답변 출처: 공고 내용 2/)).toBeTruthy()
    fireEvent.change(screen.getByRole('textbox', { name: '질문 1 내용 · 필수' }), { target: { value: '질문만 수정' } })
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(JSON.parse(writes(fetch)[0][1]!.body as string).content.cases[0]).toMatchObject({
      expected_citation_orders: [0], answer: { text: '기존 답변', citation_orders: [1] },
    })
    showQuestions()
    fireEvent.click(screen.getByRole('button', { name: 'AI 답변 출처를 함께 적용' }))
    expect(screen.queryByText(/기존에 저장된 출처가 서로 다릅니다/)).toBeNull()
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await waitFor(() => expect(writes(fetch)).toHaveLength(2))
    expect(JSON.parse(writes(fetch)[1][1]!.body as string).content.cases[0]).toMatchObject({
      expected_citation_orders: [0], answer: { text: '기존 답변', citation_orders: [0] },
    })
  })

  it.each([
    ['ANSWERED', 'INSUFFICIENT_EVIDENCE'],
    ['INSUFFICIENT_EVIDENCE', 'ANSWERED'],
  ] as const)('기존 답변 가능 여부가 다른 %s / %s 자료는 명시적으로 맞추기 전까지 보존한다', async (expectedStatus, answerStatus) => {
    const expectedOrders = expectedStatus === 'ANSWERED' ? [0] : []
    const answerOrders = answerStatus === 'ANSWERED' ? [1] : []
    const initial = { ...saved, content: { ...content, cases: [{ ...content.cases[0], expected_status: expectedStatus, expected_citation_orders: expectedOrders, answer: { text: '기존 비교 답변', status: answerStatus, citation_orders: answerOrders } }] } }
    const fetch = setup([initial]); open(); await selectSaved(); showQuestions()
    const statusNotice = screen.getByText('기존에 저장된 답변 가능 여부가 서로 다릅니다.').parentElement!
    expect(statusNotice.textContent).toContain(`AI 답변: ${expectedStatus === 'ANSWERED' ? '답변 가능' : '답변 보류'}`)
    expect(statusNotice.textContent).toContain(`비교 답변: ${answerStatus === 'ANSWERED' ? '답변 가능' : '답변 보류'}`)
    fireEvent.change(screen.getByRole('textbox', { name: '질문 1 내용 · 필수' }), { target: { value: '질문 내용만 수정' } })
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(JSON.parse(writes(fetch)[0][1]!.body as string).content.cases[0]).toMatchObject({
      expected_status: expectedStatus, expected_citation_orders: expectedOrders,
      answer: { status: answerStatus, citation_orders: answerOrders },
    })
    showQuestions()
    fireEvent.click(screen.getByRole('button', { name: '답변 가능 여부에 맞추기' }))
    expect(screen.queryByText('기존에 저장된 답변 가능 여부가 서로 다릅니다.')).toBeNull()
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await waitFor(() => expect(writes(fetch)).toHaveLength(2))
    expect(JSON.parse(writes(fetch)[1][1]!.body as string).content.cases[0]).toMatchObject({
      expected_status: expectedStatus, expected_citation_orders: expectedOrders,
      answer: { status: expectedStatus, citation_orders: expectedOrders },
    })
  })

  it.each([
    ['AI만 보류', 'INSUFFICIENT_EVIDENCE', 'ANSWERED'],
    ['비교 답변만 보류', 'ANSWERED', 'INSUFFICIENT_EVIDENCE'],
  ] as const)('%s인 경우 출처를 선택해도 보류한 쪽은 비워 둔다', async (_label, expectedStatus, answerStatus) => {
    const initial = { ...saved, content: { ...content, cases: [{ ...content.cases[0], expected_status: expectedStatus, expected_citation_orders: [], answer: { text: '비교 답변', status: answerStatus, citation_orders: [] } }] } }
    const fetch = setup([initial]); open(); await selectSaved(); showQuestions()
    const source = screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })
    expect(source).toHaveProperty('disabled', false)
    fireEvent.click(within(source).getByRole('checkbox', { name: /공고 내용 2/ }))
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(JSON.parse(writes(fetch)[0][1]!.body as string).content.cases[0]).toMatchObject({
      expected_status: expectedStatus,
      expected_citation_orders: expectedStatus === 'ANSWERED' ? [1] : [],
      answer: { status: answerStatus, citation_orders: answerStatus === 'ANSWERED' ? [1] : [] },
    })
  })

  it('한 질문의 공통 출처를 바꿔도 다른 질문의 출처는 바뀌지 않는다', async () => {
    const first = { ...content.cases[0], answer: { text: '첫 답변', status: 'ANSWERED' as const, citation_orders: [0] } }
    const second = { ...content.cases[0], id: 'Q02', question: '둘째 질문', expected_citation_orders: [1], answer: { text: '둘째 답변', status: 'ANSWERED' as const, citation_orders: [1] } }
    const fetch = setup([{ ...saved, content: { ...content, cases: [first, second] } }]); open(); await selectSaved(); showQuestions()
    const source = screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })
    fireEvent.click(within(source).getByRole('checkbox', { name: /공고 내용 2/ }))
    showPublish()
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    const cases = JSON.parse(writes(fetch)[0][1]!.body as string).content.cases
    expect(cases[0]).toMatchObject({ expected_citation_orders: [0, 1], answer: { citation_orders: [0, 1] } })
    expect(cases[1]).toMatchObject({ expected_citation_orders: [1], answer: { citation_orders: [1] } })
  })

  it('이전 등록 버전이 있어도 수정본은 저장과 별도 등록 확인을 거쳐야 한다', async () => {
    const published = { ...saved, revisions: [{ id: 'managed-example-v1', number: 1, created_at: at, label: '신청 조건 확인 v1' }], content: { ...content, cases: [{ ...content.cases[0], answer: { text: '창업 3년 이내 기업', status: 'ANSWERED' as const, citation_orders: [0] } }] } }
    const fetch = setup([published]); open(); await selectSaved()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '바뀐 평가 자료' } })
    showPublish()
    const progress = screen.getByRole('list', { name: '평가 자료 준비 상태' })
    expect(within(progress).getByText('수정 내용 미저장')).toBeTruthy()
    expect(within(progress).getByText('등록된 버전 1개')).toBeTruthy()
    expect(screen.getByRole('link', { name: '게시한 자료로 평가하기' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: '평가 자료 등록 내용 확인' })).toBeNull()
    expect(writes(fetch)).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(writes(fetch)).toHaveLength(1)
    expect(writes(fetch)[0][0]).toBe(`/api/v1/ops/datasets/${id}`)
    expect(screen.getByRole('link', { name: '게시한 자료로 평가하기' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '평가 자료 등록 내용 확인' }))
    expect(writes(fetch)).toHaveLength(1)
    expect(screen.getByRole('button', { name: '확인하고 평가 자료로 등록' })).toBeTruthy()
  })

  it('근거 인용이 있으면 삭제를 막고 문서 변경 시 인용을 비운다', async () => {
    setup([{ ...saved, content: { ...content, cases: [{ ...content.cases[0], expected_citation_orders: [1], answer: { text: '답변', status: 'ANSWERED', citation_orders: [1] } }] } }]); open(); await selectSaved()
    expect(screen.getByRole('button', { name: '마지막 내용 삭제' }).hasAttribute('disabled')).toBe(true)
    expect(screen.getByText('질문이나 비교 답변에서 마지막 내용을 출처로 사용 중입니다. 먼저 출처 선택을 해제해 주세요.')).toBeTruthy()
    fireEvent.click(screen.getByText('공고나 내용을 더 넣기 · 선택'))
    fireEvent.click(screen.getByRole('button', { name: '다른 공고 추가' }))
    expect(screen.getByText('질문에서 이 공고를 사용 중입니다. 질문의 공고 선택을 바꾼 뒤 삭제해 주세요.')).toBeTruthy()
    showQuestions()
    fireEvent.change(screen.getByRole('combobox', { name: '질문 1 제공할 공고' }), { target: { value: 'doc-2' } })
    expect(within(screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' })).getByRole('checkbox')).toHaveProperty('checked', false)
    const answerability = screen.getByRole('checkbox', { name: '질문 1 공고 내용으로 답할 수 있어요' })
    expect(answerability).toHaveProperty('checked', true)
    fireEvent.click(answerability)
    expect(answerability).toHaveProperty('checked', false)
    expect(screen.getByRole('group', { name: '질문 1 답변의 출처로 사용할 공고 내용' }).hasAttribute('disabled')).toBe(true)
    showDocuments()
    expect(screen.getAllByRole('button', { name: '마지막 내용 삭제' })[0].hasAttribute('disabled')).toBe(false)
    expect(screen.queryByText('질문이나 비교 답변에서 마지막 내용을 출처로 사용 중입니다. 먼저 출처 선택을 해제해 주세요.')).toBeNull()
  })

  it('게시한 자료로 평가하러 이동할 때 미저장 내용을 보호한다', async () => {
    const published = { ...saved, revisions: [{ id: 'managed-example-v1', number: 1, created_at: at, label: '신청 조건 확인 v1' }] }
    const fetch = setup([published]); open(); await selectSaved()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '아직 작성 중' } })
    showPublish()
    fireEvent.click(screen.getByRole('link', { name: '게시한 자료로 평가하기' }))
    expect(screen.getByRole('region', { name: '작성 내용 이동 확인' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '계속 작성' }))
    showDocuments()
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toHaveProperty('value', '아직 작성 중')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('목록으로 돌아갈 때 미저장 입력 폐기는 명시적 확인이 필요하다', async () => {
    const fetch = setup([saved]); open(); await selectSaved()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '보존할 입력' } })
    fireEvent.click(screen.getByRole('button', { name: '자료 목록으로' }))
    expect(screen.getByRole('region', { name: '작성 내용 이동 확인' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '계속 작성' }))
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toHaveProperty('value', '보존할 입력')
    fireEvent.click(screen.getByRole('button', { name: '자료 목록으로' }))
    fireEvent.click(screen.getByRole('button', { name: '입력 버리고 이동' }))
    expect(screen.queryByRole('textbox', { name: '자료 이름 · 필수' })).toBeNull()
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '평가 자료 만들기' })))
    expect(screen.getByRole('button', { name: '신청 조건 확인' })).toBeTruthy()
    expect(writes(fetch)).toHaveLength(0)
  })

  it('다음과 이전 버튼으로 단계를 옮기면 새 단계 제목에 포커스를 둔다', async () => {
    const fetch = setup([saved]); open(); await selectSaved()
    const nextQuestion = screen.getByRole('button', { name: '다음: 질문 작성' })
    nextQuestion.focus(); fireEvent.click(nextQuestion)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '2. 질문과 비교 답변을 적어주세요' })))
    const nextReview = screen.getByRole('button', { name: '다음: 평가 준비 확인' })
    nextReview.focus(); fireEvent.click(nextReview)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '3. 입력 내용 확인' })))
    const previousQuestion = screen.getByRole('button', { name: '이전: 질문·비교 답변' })
    previousQuestion.focus(); fireEvent.click(previousQuestion)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '2. 질문과 비교 답변을 적어주세요' })))
    const previousDocument = screen.getByRole('button', { name: '이전: 자료·공고' })
    previousDocument.focus(); fireEvent.click(previousDocument)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '1. 공고 내용을 알려주세요' })))
    expect(writes(fetch)).toHaveLength(0)
  })

  it('단계 탭을 직접 선택하면 포커스를 선택한 탭에 유지한다', async () => {
    const fetch = setup([saved]); open(); await selectSaved()
    const questionsTab = screen.getByRole('button', { name: '2. 질문·비교 답변' })
    expect(questionsTab.getAttribute('aria-current')).toBeNull()
    questionsTab.focus(); fireEvent.click(questionsTab)
    expect(questionsTab.getAttribute('aria-current')).toBe('step')
    expect(screen.getAllByRole('button').filter((button) => button.getAttribute('aria-current') === 'step')).toHaveLength(1)
    expect(screen.getByRole('heading', { name: '2. 질문과 비교 답변을 적어주세요' })).toBeTruthy()
    expect(document.activeElement).toBe(questionsTab)
    const reviewTab = screen.getByRole('button', { name: '3. 평가 준비 확인' })
    reviewTab.focus(); fireEvent.click(reviewTab)
    expect(questionsTab.getAttribute('aria-current')).toBeNull()
    expect(reviewTab.getAttribute('aria-current')).toBe('step')
    expect(screen.getAllByRole('button').filter((button) => button.getAttribute('aria-current') === 'step')).toHaveLength(1)
    expect(screen.getByRole('heading', { name: '3. 입력 내용 확인' })).toBeTruthy()
    expect(document.activeElement).toBe(reviewTab)
    expect(writes(fetch)).toHaveLength(0)
  })

  it('각 단계에서 다음 할 일을 하나씩 보여주고 입력은 유지한다', async () => {
    const fetch = setup([saved]); open(); await selectSaved()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '임시 입력' } })
    expect(screen.getAllByRole('button', { name: /^다음:/ })).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '다음: 질문 작성' }))
    expect(screen.getAllByRole('button', { name: /^다음:/ })).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '다음: 평가 준비 확인' }))
    expect(screen.queryByRole('button', { name: /^다음:/ })).toBeNull()
    expect(screen.getByRole('button', { name: '임시 저장' })).toBeTruthy()
    showDocuments()
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toHaveProperty('value', '임시 입력')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('목록으로 이동하다 계속 작성하면 입력을 보존한다', async () => {
    const fetch = setup([saved]); open(); await selectSaved()
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: '신청 조건 확인 수정' })))
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '수정 중' } })
    fireEvent.click(screen.getByRole('button', { name: '자료 목록으로' }))
    expect(screen.getByRole('region', { name: '작성 내용 이동 확인' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '계속 작성' }))
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toHaveProperty('value', '수정 중')
    expect(writes(fetch)).toHaveLength(0)
  })

  it('randomUUID가 없는 환경에서도 임시 저장과 동일 요청 재시도를 지원한다', async () => {
    const getRandomValues = crypto.getRandomValues.bind(crypto)
    vi.stubGlobal('crypto', { getRandomValues })
    let attempts = 0
    const fetch = setup([], async (_url, data) => {
      if (++attempts === 1) throw new TypeError('network')
      return json({ ...saved, version: 1, content: data.content })
    })
    open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '다른 기기에서 작성한 자료' } })
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByRole('button', { name: '같은 저장 요청으로 재확인' })
    fireEvent.click(screen.getByRole('button', { name: '같은 저장 요청으로 재확인' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(writes(fetch)).toHaveLength(2)
    const first = writes(fetch)[0][1]!.body as string
    expect(writes(fetch)[1][1]!.body).toBe(first)
    expect(JSON.parse(first).request_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/)
    expect(JSON.parse(first).content.title).toBe('다른 기기에서 작성한 자료')
  })

  it('안전한 난수를 만들 수 없다면 입력을 유지하고 저장하지 않으며 원인을 안내한다', async () => {
    vi.stubGlobal('crypto', {})
    const fetch = setup(); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '보존해야 하는 자료' } })
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    expect((await screen.findByRole('alert')).textContent).toContain('안전한 요청 ID를 만들 수 없습니다. HTTPS 또는 localhost로 접속해 주세요.')
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toHaveProperty('value', '보존해야 하는 자료')
    expect(screen.getByRole('button', { name: '임시 저장' })).toHaveProperty('disabled', false)
    expect(writes(fetch)).toHaveLength(0)
  })

  it('저장 응답 유실은 같은 UUID와 본문으로 재확인한다', async () => {
    let attempts = 0
    const fetch = setup([saved], async (_url, data) => { if (++attempts === 1) throw new TypeError('network'); return json({ ...saved, version: 2, content: data.content }) })
    open(); await selectSaved()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '수정한 자료' } })
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByRole('button', { name: '같은 저장 요청으로 재확인' })
    fireEvent.click(screen.getByRole('button', { name: '같은 저장 요청으로 재확인' }))
    await screen.findByText(/초안을 저장했습니다/)
    expect(writes(fetch)).toHaveLength(2)
    expect(writes(fetch)[0][1]?.body).toBe(writes(fetch)[1][1]?.body)
  })

  it('버전 충돌 시 입력을 보존하고 게시와 재저장을 막는다', async () => {
    setup([saved], () => json({ code: 'DATASET_CONFLICT', detail: '자료가 변경되었습니다.' }, 409)); open(); await selectSaved()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '내 입력 보존' } })
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByRole('alert')
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toHaveProperty('value', '내 입력 보존')
    showPublish()
    expect(screen.getByText('위 안내를 확인한 뒤 빠진 항목을 채워 주세요.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: '평가 자료 등록 내용 확인' })).toBeNull()
    expect(screen.getByRole('button', { name: '임시 저장' })).toHaveProperty('disabled', true)
    expect(screen.queryByRole('button', { name: '같은 저장 요청으로 재확인' })).toBeNull()
  })

  it('보관과 복원은 기존 자료에만 적용하고 평가를 접수하지 않는다', async () => {
    const fetch = setup([saved]); open(); await selectSaved()
    showPublish()
    fireEvent.click(screen.getByText('자료 보관하기'))
    fireEvent.click(screen.getByRole('button', { name: '자료 보관' }))
    await screen.findByText(/자료를 보관했습니다/)
    expect(screen.queryByRole('button', { name: '평가 자료 등록 내용 확인' })).toBeNull()
    expect(screen.getByText('보관된 자료입니다. 복원하면 다시 사용할 수 있습니다.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '자료 복원' }))
    await screen.findByText(/자료를 복원했습니다/)
    expect(writes(fetch).map(([, options]) => JSON.parse(options!.body as string).archived)).toEqual([true, false])
    expect(writes(fetch).every(([url]) => String(url).endsWith('/archive'))).toBe(true)
  })

  it('수정한 내용이 있으면 저장 전에 보관할 수 없으며 이유를 안내한다', async () => {
    const fetch = setup([saved]); open(); await selectSaved()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '저장 전 수정 내용' } })
    showPublish()
    fireEvent.click(screen.getByText('자료 보관하기'))
    expect(screen.getByText('변경한 내용을 먼저 임시 저장해 주세요.')).toBeTruthy()
    expect(screen.getByRole('button', { name: '자료 보관' })).toHaveProperty('disabled', true)
    expect(screen.queryByRole('button', { name: '평가 자료 등록 내용 확인' })).toBeNull()
    expect(screen.getByRole('button', { name: '임시 저장' })).toHaveProperty('disabled', false)
    expect(writes(fetch)).toHaveLength(0)
    showDocuments()
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toHaveProperty('value', '저장 전 수정 내용')
  })

  it('쓰기 전 계정이 달라지면 자료 저장을 전송하지 않는다', async () => {
    const fetch = setup([saved]); const original = fetch.getMockImplementation()!
    fetch.mockImplementation((url, options) => url === '/api/v1/ops/session' ? Promise.resolve(json({ ...session, user: { id: 'core:other', username: '다른 관리자' } })) : original(url, options))
    const expired = vi.fn(); open(expired); await selectSaved()
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '새 이름' } })
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await waitFor(() => expect(expired).toHaveBeenCalledOnce())
    expect(writes(fetch)).toHaveLength(0)
  })
  it('다른 관리자 도구에서 만든 문서 없는 초안을 열어도 새 공고를 추가할 수 있다', async () => {
    setup([{ ...saved, content: { ...content, documents: [], cases: [] } }]); open(); await selectSaved()
    showQuestions()
    expect(screen.getByRole('button', { name: '질문 추가' }).hasAttribute('disabled')).toBe(true)
    showDocuments()
    fireEvent.click(screen.getByRole('button', { name: '첫 공고 추가' }))
    expect(screen.getByRole('textbox', { name: '공고 1 제목 · 필수' })).toBeTruthy()
    showQuestions()
    fireEvent.click(screen.getByRole('button', { name: '질문 추가' }))
    expect(screen.getByRole('textbox', { name: '질문 1 내용 · 필수' })).toBeTruthy()
  })

  it('신규 저장 응답이 불확실할 때 목록 재조회는 입력을 버리고 자동 재접수하지 않는다', async () => {
    const fetch = setup([], async () => { throw new TypeError('network') }); open()
    await screen.findByText('아직 직접 만든 자료가 없습니다.')
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    fireEvent.change(screen.getByRole('textbox', { name: '자료 이름 · 필수' }), { target: { value: '접수 확인 중 자료' } })
    fireEvent.click(screen.getByRole('button', { name: '임시 저장' }))
    await screen.findByRole('button', { name: '같은 저장 요청으로 재확인' })
    fireEvent.click(screen.getByRole('button', { name: '자료 목록으로' }))
    fireEvent.click(screen.getByRole('button', { name: '입력 버리고 이동' }))
    fireEvent.click(screen.getByRole('button', { name: '목록 새로고침' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '목록 새로고침' }).hasAttribute('disabled')).toBe(false))
    fireEvent.click(screen.getByRole('button', { name: '새 평가 자료 만들기' }))
    expect(screen.getByRole('textbox', { name: '자료 이름 · 필수' })).toHaveProperty('value', '')
    expect(writes(fetch)).toHaveLength(1)
  })

})
