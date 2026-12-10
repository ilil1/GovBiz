// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { getProductionQuality, getProductionSample } from '../../../data/ops/opsApi'
import { resolveLangfuseUrl } from '../../../data/ops/langfuseUrl'
import { ProductionQualityPage } from './ProductionQualityPage'

const id = '10000000-0000-4000-8000-000000000001'
const candidateId = '20000000-0000-4000-8000-000000000002'
const row = { id, captured_at: '2026-10-14T01:00:00Z', source_document_id: 'bizinfo:NOTICE-1', sample_rate_bps: 1000, checks_status: 'checked', check_codes: [], review_version: 0, review: null, regression_candidate_id: null }
const summary = { stored: 2, checked: 1, pending: 1, reviewed: 0, issues: 0, unassessable: 0 }
const page = { scope: 'support-program-evidence-answer', enabled: false, retention_days: 14, daily_limit: 100, summary, days: [{ date: '2026-10-14', samples: 2, reviewed: 0, acceptable: 0, issues: 0, unassessable: 0 }], results: [row], count: 1, next: false, page: 1 }
const detail = { ...row, scope: page.scope, material_sha256: 'a'.repeat(64), redacted: true, release: null, trace_url: 'https://langfuse.example/trace/test', material: { question: '지원 자격은? <script>bad()</script>', answer: '소상공인이 대상입니다.', answer_status: 'ANSWERED', citation_chunk_ids: ['chunk-1'], chunks: [{ id: 'chunk-1', document_id: 'bizinfo:NOTICE-1', order: 1, text: '공고 원문: 소상공인 지원' }] } }
const reviewed = { ...detail, review_version: 1, review: { id: '30000000-0000-4000-8000-000000000003', verdict: 'acceptable', grounded: 'yes', relevant: 'yes', complete: 'yes', note: '원문에 명시됨', reference_answer: '소상공인', expected_status: 'ANSWERED', expected_citation_ids: ['chunk-1'], reviewer: 'core:99', created_at: '2026-10-14T02:00:00Z' } }
const session = { user: { id: 'core:99', username: 'admin' }, csrf_token: 'csrf-test', live_enabled: false, datasets: [] }
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
const base = '/api/v1/ops/production-quality'
const detailPath = '/api/v1/support-programs/detail?'
const programDetail = (sourceCode: string, sourceProgramId: string, title: string) => ({
  sourceCode, id: sourceProgramId, title, organization: '기관', summary: '', categories: [], regions: [], targetDescription: '', applicationPeriod: '미정', applicationStartDate: null, applicationEndDate: null, status: 'UNKNOWN', sourceName: sourceCode, sourceUrl: sourceCode === 'KSTARTUP' ? 'https://www.k-startup.go.kr/' : 'https://www.bizinfo.go.kr/', evidenceQuestionSupported: true, applicationRoute: { method: null, url: null, type: 'UNKNOWN' },
})
const setup = (override?: (path: string, options?: RequestInit) => Response | Promise<Response> | undefined) => {
  const fetch = vi.fn(async (path: string, options?: RequestInit) => {
    const parsed = new URL(path, 'http://localhost')
    if (parsed.pathname === base) { parsed.searchParams.delete('from'); parsed.searchParams.delete('to') }
    const legacyPath = parsed.pathname + parsed.search
    const result = override?.(legacyPath, options)
    if (result) return result
    if (legacyPath === `${base}?page=1`) return json(page)
    if (path === `${base}/${id}`) return json(detail)
    if (path === '/api/v1/ops/session') return json(session)
    if (path.includes(detailPath)) return json({}, 404)
    throw new Error(`Unexpected path ${path}`)
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const Location = () => <output aria-label="현재 표본 경로">{useLocation().search}</output>
const mount = (onExpired = vi.fn(), path = '/ops/production-quality') => render(<MemoryRouter initialEntries={[path]}><ProductionQualityPage owner="core:99" onExpired={onExpired} /><Location /></MemoryRouter>)
const select = async () => { fireEvent.click(await screen.findByRole('button', { name: 'bizinfo:NOTICE-1 표본 검토' })); await screen.findByText(/^개인정보·민감정보가 마스킹된 표본입니다\./) }
const fillReview = () => {
  for (const label of ['근거 일치', '질문 관련성', '중요 조건 포함']) fireEvent.change(screen.getByLabelText(new RegExp(`^${label}`)), { target: { value: 'yes' } })
  fireEvent.change(screen.getByLabelText(/검토 근거 · (필수|선택)/), { target: { value: '원문에 명시됨' } })
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('Langfuse 링크 주소', () => {
  const path = '/project/example/traces?filter=traceId%3Bstring%3B%3Bequals%3Babc'

  it.each(['localhost', '127.0.0.1', '[::1]'])('현재 페이지가 로컬(%s)이면 설정된 로컬 주소를 유지한다', (pageHostname) => {
    expect(resolveLangfuseUrl(`http://localhost:13000${path}`, pageHostname)).toBe(`http://localhost:13000${path}`)
  })

  it.each(['localhost', '127.0.0.1', '[::1]'])('다른 기기에서 로컬 주소(%s)는 현재 페이지의 서버 주소로 바꾼다', (host) => {
    expect(resolveLangfuseUrl(`http://${host}:13000${path}`, '192.168.45.228')).toBe(`http://192.168.45.228:13000${path}`)
  })

  it('IPv6 주소로 접속한 기기에서도 포트와 추적 필터를 유지한다', () => {
    expect(resolveLangfuseUrl(`http://localhost:13000${path}`, '[fd00::12]')).toBe(`http://[fd00::12]:13000${path}`)
  })

  it('설정된 외부 Langfuse 주소는 현재 페이지 주소로 바꾸지 않는다', () => {
    expect(resolveLangfuseUrl(`https://langfuse.example${path}`, '192.168.45.228')).toBe(`https://langfuse.example${path}`)
  })

  it.each(['javascript:alert(1)', 'not a url', 'ftp://example.com/trace', 'https://user:password@example.com/trace'])('안전하지 않은 URL은 링크로 표시하지 않는다: %s', (url) => {
    expect(resolveLangfuseUrl(url, '192.168.45.228')).toBeNull()
  })
})

describe('운영 표본 품질', () => {
  it('UTC 최근 14일을 기본 조회하고 날짜를 바꾼 뒤 기간 적용을 눌렀을 때만 적용한다', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-12-10T07:53:51Z'))
    const fetch = setup(); mount()
    await screen.findByRole('region', { name: '운영 표본 목록' })
    expect(fetch).toHaveBeenCalledWith(`${base}?page=1&from=2026-11-27&to=2026-12-10`, expect.anything())
    expect(screen.getByText('조회 완료 2026. 12. 10. 16:53:51 (한국 시간)')).toBeTruthy()
    const form = screen.getByRole('form', { name: '운영 표본 조회 기간' })
    expect(Array.from(form.querySelectorAll('input, select, button'))).toEqual([
      within(form).getByLabelText('시작일 (UTC)'), within(form).getByLabelText('종료일 (UTC)'),
      within(form).getByLabelText('검토할 기능'), within(form).getByRole('button', { name: '기간 적용' }),
    ])
    fireEvent.change(within(form).getByLabelText('시작일 (UTC)'), { target: { value: '2026-12-01' } })
    fireEvent.change(within(form).getByLabelText('종료일 (UTC)'), { target: { value: '2026-12-05' } })
    expect(fetch).toHaveBeenCalledTimes(1)
    fireEvent.click(within(form).getByRole('button', { name: '기간 적용' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(`${base}?page=1&from=2026-12-01&to=2026-12-05`, expect.anything()))
  })

  it('역순과 31일을 초과하는 기간은 조회하지 않는다', async () => {
    const fetch = setup(); mount()
    await screen.findByRole('region', { name: '운영 표본 목록' })
    const form = screen.getByRole('form', { name: '운영 표본 조회 기간' })
    fireEvent.change(within(form).getByLabelText('시작일 (UTC)'), { target: { value: '2026-12-05' } })
    fireEvent.change(within(form).getByLabelText('종료일 (UTC)'), { target: { value: '2026-12-01' } })
    fireEvent.click(within(form).getByRole('button', { name: '기간 적용' }))
    expect(screen.getByRole('alert').textContent).toContain('최대 31일')
    expect(fetch).toHaveBeenCalledTimes(1)
    fireEvent.change(within(form).getByLabelText('시작일 (UTC)'), { target: { value: '2026-11-01' } })
    fireEvent.change(within(form).getByLabelText('종료일 (UTC)'), { target: { value: '2026-12-02' } })
    fireEvent.click(within(form).getByRole('button', { name: '기간 적용' }))
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('다시 조회하는 동안과 실패했을 때 이전 조회 완료 시각을 표시하지 않는다', async () => {
    let finish!: (value: Response) => void
    const pending = new Promise<Response>((resolve) => { finish = resolve })
    let listCalls = 0
    setup((path) => path === `${base}?page=1` ? (++listCalls === 1 ? json(page) : pending) : undefined)
    mount()
    expect(await screen.findByText(/^조회 완료 /)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '표본 목록 새로고침' }))
    await screen.findByText('운영 표본을 불러오고 있습니다.')
    expect(screen.queryByText(/^조회 완료 /)).toBeNull()
    await act(async () => { finish(json({}, 503)); await pending })
    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.queryByText(/^조회 완료 /)).toBeNull()
  })

  it.each(['', `?sample=${id}`])('기본 기간을 다시 적용하면 URL을 고정하고 표본 목록을 다시 조회한다: %s', async (query) => {
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-12-10T07:53:51Z'))
    const fetch = setup(); mount(vi.fn(), `/ops/production-quality${query}`)
    await screen.findByRole('region', { name: '운영 표본 목록' })
    if (query) await screen.findByRole('region', { name: '운영 표본 상세 검토' })
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    await waitFor(() => expect(fetch.mock.calls.filter(([path]) => path.startsWith(`${base}?`))).toHaveLength(2))
    const params = new URLSearchParams(screen.getByLabelText('현재 표본 경로').textContent!)
    expect(params.get('from')).toBe('2026-11-27')
    expect(params.get('to')).toBe('2026-12-10')
    expect(params.has('sample')).toBe(false)
  })

  it('기능 선택과 페이지 이동에 적용한 기간을 유지한다', async () => {
    const scope = 'support-program-search'
    const fetch = setup((path) => path === `${base}?page=1&scope=${scope}` ? json({ ...page, scope, results: [], next: true })
      : path === `${base}?page=2&scope=${scope}` ? json({ ...page, scope, page: 2, results: [] }) : undefined)
    mount(vi.fn(), '/ops/production-quality?from=2026-11-27&to=2026-12-10')
    await screen.findByRole('region', { name: '운영 표본 목록' })
    fireEvent.change(screen.getByLabelText('검토할 기능'), { target: { value: scope } })
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(`${base}?page=1&scope=${scope}&from=2026-11-27&to=2026-12-10`, expect.anything()))
    fireEvent.click(await screen.findByRole('button', { name: '다음' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(`${base}?page=2&scope=${scope}&from=2026-11-27&to=2026-12-10`, expect.anything()))
  })

  it('구조 검사에서 확인할 문제가 없으면 목록과 상세에 완료 상태를 표시하지 않는다', async () => {
    setup(); mount()
    const list = await screen.findByRole('region', { name: '운영 표본 목록' })
    expect(within(list).queryByText(/구조 검사/)).toBeNull()
    expect(within(list).getByText('미검토')).toBeTruthy()
    await select()
    const detailSection = screen.getByRole('region', { name: '운영 표본 상세 검토' })
    expect(within(detailSection).queryByText('구조 검사 완료')).toBeNull()
    expect(within(detailSection).queryByText('검토 시 확인할 제한')).toBeNull()
    expect(within(detailSection).getByRole('form', { name: '운영 표본 사람 검토' })).toBeTruthy()
  })

  it.each([
    ['pending', '구조 검사 대기'],
    ['error', '구조 검사 오류'],
  ])('구조 검사 %s 상태는 목록과 상세에 표시하고 사람 검토 저장을 차단한다', async (checksStatus, label) => {
    setup((path) => path === `${base}?page=1` ? json({ ...page, results: [{ ...row, checks_status: checksStatus }] })
      : path === `${base}/${id}` ? json({ ...detail, checks_status: checksStatus }) : undefined)
    mount()
    const list = await screen.findByRole('region', { name: '운영 표본 목록' })
    expect(within(list).getByText(new RegExp(label))).toBeTruthy()
    await select()
    const detailSection = screen.getByRole('region', { name: '운영 표본 상세 검토' })
    expect(within(detailSection).getByText(label)).toBeTruthy()
    expect(within(detailSection).getByText(checksStatus === 'pending' ? '구조 검사가 완료된 뒤 사람 검토를 저장할 수 있습니다.' : '구조 검사를 완료하지 못해 사람 검토를 저장할 수 없습니다.')).toBeTruthy()
    expect((within(detailSection).getByRole('group', { name: '사람 검토' }) as HTMLFieldSetElement).disabled).toBe(true)
  })

  it('구조 검사 실패는 저장 제한으로 안내하고 내부 코드와 부정확한 검토 지침을 숨긴다', async () => {
    setup((path) => path === `${base}/${id}` ? json({ ...detail, checks_status: 'error', check_codes: ['STRUCTURAL_CHECK_FAILED'] }) : undefined)
    mount(); await select()
    const detailSection = screen.getByRole('region', { name: '운영 표본 상세 검토' })
    expect(within(detailSection).getByRole('alert').textContent).toContain('구조 검사를 완료하지 못해 사람 검토를 저장할 수 없습니다.')
    expect(within(detailSection).queryByText(/STRUCTURAL_CHECK_FAILED/)).toBeNull()
    expect(within(detailSection).queryByText('검토 시 확인할 제한')).toBeNull()
    expect(within(detailSection).queryByText(/판단 불가로 검토하세요/)).toBeNull()
    expect(within(detailSection).queryByText(/문맥이 부족해 판단하기 어렵다면/)).toBeNull()
    expect((within(detailSection).getByRole('group', { name: '사람 검토' }) as HTMLFieldSetElement).disabled).toBe(true)
  })

  it('알 수 없는 검사 항목도 내부 코드 대신 일반 안내로 표시한다', async () => {
    setup((path) => path === `${base}/${id}` ? json({ ...detail, check_codes: ['UNKNOWN_INTERNAL_CODE'] }) : undefined)
    mount(); await select()
    expect(screen.getByText('확인되지 않은 검사 항목이 있습니다.')).toBeTruthy()
    expect(screen.queryByText(/UNKNOWN_INTERNAL_CODE/)).toBeNull()
  })

  it('검사를 마쳤더라도 문제가 있으면 목록에 확인 필요와 상세 사유를 표시한다', async () => {
    const checkCodes = ['ANSWER_WITHOUT_CITATION']
    setup((path) => path === `${base}?page=1` ? json({ ...page, results: [{ ...row, check_codes: checkCodes }] })
      : path === `${base}/${id}` ? json({ ...detail, check_codes: checkCodes }) : undefined)
    mount()
    const list = await screen.findByRole('region', { name: '운영 표본 목록' })
    expect(within(list).getByText(/구조 검사 확인 필요/)).toBeTruthy()
    await select()
    const detailSection = screen.getByRole('region', { name: '운영 표본 상세 검토' })
    expect(within(detailSection).queryByText('구조 검사 완료')).toBeNull()
    expect(within(detailSection).getByText('검토 시 확인할 제한')).toBeTruthy()
    expect(within(detailSection).getByText('답변에 근거 인용 없음')).toBeTruthy()
  })

  it('같은 원본 공고의 현재 제목을 한 번 조회해 표본마다 표시한다', async () => {
    const documentId = 'BIZINFO:PBLN_000000000123108'
    const fetch = setup((path) => path === `${base}?page=1` ? json({ ...page, results: [{ ...row, source_document_id: documentId }, { ...row, id: candidateId, source_document_id: documentId }], count: 2 })
      : path.includes(detailPath) ? json(programDetail('BIZINFO', 'PBLN_000000000123108', '중소기업 지원사업 공고')) : undefined)
    mount()
    expect(await screen.findAllByText('중소기업 지원사업 공고')).toHaveLength(2)
    expect(screen.getAllByText('현재 공고명')).toHaveLength(2)
    expect(screen.getAllByText('기업마당 · 공고 번호 PBLN_000000000123108')).toHaveLength(2)
    const requests = fetch.mock.calls.filter(([path]) => path.includes(detailPath))
    expect(requests).toHaveLength(1)
    expect(requests[0][0]).toContain('sourceCode=BIZINFO&sourceProgramId=PBLN_000000000123108')
    expect(requests[0][1]?.signal).toBeInstanceOf(AbortSignal)
  })

  it('제목을 찾을 수 없어도 제공처와 번호를 보여주고 빈 식별자를 구분한다', async () => {
    const fetch = setup((path) => path === `${base}?page=1` ? json({ ...page, results: [
      { ...row, source_document_id: 'KSTARTUP:12345' },
      { ...row, id: candidateId, source_document_id: 'FOO:9876' },
      { ...row, id: '30000000-0000-4000-8000-000000000003', source_document_id: '' },
      { ...row, id: '40000000-0000-4000-8000-000000000004', source_document_id: '식별 불가' },
    ], count: 4 }) : path.includes(detailPath) ? json({}, 401) : undefined)
    const expired = vi.fn(); mount(expired)
    await screen.findByText('K-Startup · 공고 번호 12345')
    expect(screen.getByText('출처 FOO · 공고 번호 9876')).toBeTruthy()
    expect(screen.queryByText('공고 정보 없음')).toBeNull()
    expect(screen.getByText('공고 식별자 식별 불가')).toBeTruthy()
    await waitFor(() => expect(fetch.mock.calls.some(([path]) => path.includes(detailPath))).toBe(true))
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByText('현재 공고명')).toBeNull()
    expect(expired).not.toHaveBeenCalled()
  })

  it('화면을 떠난 뒤 늦게 도착한 공고 제목을 반영하지 않는다', async () => {
    let resolve!: (value: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    const fetch = setup((path) => path === `${base}?page=1` ? json({ ...page, results: [{ ...row, source_document_id: 'BIZINFO:PBLN_000000000123108' }] }) : path.includes(detailPath) ? pending : undefined)
    const view = mount()
    await waitFor(() => expect(fetch.mock.calls.some(([path]) => path.includes(detailPath))).toBe(true))
    const signal = fetch.mock.calls.find(([path]) => path.includes(detailPath))![1]!.signal!
    view.unmount()
    expect(signal.aborted).toBe(true)
    await act(async () => { resolve(json(programDetail('BIZINFO', 'PBLN_000000000123108', '늦게 도착한 공고'))); await pending })
    expect(screen.queryByText('늦게 도착한 공고')).toBeNull()
  })

  it('저장 범위와 일별 결과의 해석 안내를 도움말에서 확인한다', async () => {
    setup(); mount()
    await screen.findByRole('region', { name: '일별 표본 검토' })
    expect(screen.queryByRole('button', { name: '운영 표본 품질 도움말' })).toBeNull()
    const scope = screen.getByRole('button', { name: '저장·검토 범위 도움말' })
    const daily = screen.getByRole('button', { name: '일별 표본 검토 결과 도움말' })
    expect(scope.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(scope)
    const explanation = screen.getByText(/조회 기간은 UTC 저장일 기준입니다/)
    const popup = explanation.closest('[id]')!
    expect(popup.parentElement).toBe(document.body)
    expect(scope.getAttribute('aria-expanded')).toBe('true')
    expect(scope.getAttribute('aria-controls')).toBe(popup.id)
    expect(scope.getAttribute('aria-describedby')).toBe(popup.id)
    fireEvent.pointerDown(daily)
    fireEvent.click(daily)
    expect(scope.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText(explanation.textContent!)).toBeNull()
    expect(screen.getByText('각 날짜에 저장된 표본의 현재 검토 결과입니다. 검토 건수에는 판단 보류도 포함합니다. 질문·근거·검토 대상이 달라질 수 있어 날짜별 차이를 모델 변경 효과로 단정하지 않습니다.')).toBeTruthy()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(daily.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(daily)
  })

  it('저장 표본과 미검토를 명시하고 조회만으로 모델 호출이나 쓰기를 하지 않는다', async () => {
    const fetch = setup(); mount()
    await screen.findByText(/Ops 표본 접수 비활성/)
    const scopeSection = screen.getByRole('region', { name: '운영 표본 수집 범위' })
    const filter = within(scopeSection).getByLabelText('검토할 기능')
    const heading = within(scopeSection).getByRole('heading', { name: '저장·검토 범위 · 전체 기능' })
    for (const [label, count] of [['저장 표본', '2건'], ['사람 검토', '0건'], ['문제 있음', '0건'], ['판단 보류', '0건']] as const) {
      expect(within(scopeSection).getByText(label).nextElementSibling?.textContent).toBe(count)
    }
    expect(within(scopeSection).queryByText('구조 검사 완료')).toBeNull()
    expect(within(scopeSection).queryByText('구조 검사 대기')).toBeNull()
    expect(filter).toHaveProperty('value', '')
    expect(heading.compareDocumentPosition(filter) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(scopeSection).getByText('검토할 기능').className).toContain('sr-only')
    expect(screen.queryByRole('region', { name: '운영 표본 기능 선택' })).toBeNull()
    const days = screen.getByRole('region', { name: '일별 표본 검토' })
    expect(within(days).getAllByText('미검토')).toHaveLength(3)
    expect(days.textContent).not.toContain('0%')
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining(`${base}?page=1&from=`), expect.objectContaining({ cache: 'no-store', credentials: 'same-origin' }))
    expect(fetch.mock.calls.some(([, options]) => options?.method)).toBe(false)
  })

  it('일별 적합·문제·보류를 검토 건수와 함께 표시한다', async () => {
    setup((path) => path.includes('?') ? json({ ...page, days: [{ date: '2026-10-14', samples: 20, reviewed: 4, acceptable: 2, issues: 1, unassessable: 1 }] }) : undefined)
    mount(); expect(await screen.findByText('2 / 4건 (50%)')).toBeTruthy()
    expect(screen.getAllByText('1 / 4건 (25%)')).toHaveLength(2)
  })

  it('질문과 원문 HTML은 텍스트로 표시하고 안전한 추적 링크만 제공한다', async () => {
    setup(); const view = mount(); await select()
    expect(screen.getByText(detail.material.question)).toBeTruthy()
    expect(view.container.querySelector('script')).toBeNull()
    expect(screen.getByText('공고 원문: 소상공인 지원')).toBeTruthy()
    const trace = screen.getByRole('link', { name: 'Langfuse 실행 추적 열기 ↗' })
    expect(trace.getAttribute('rel')).toBe('noopener noreferrer')
    expect(screen.getByText(/수집 당시 설정 비율 10%/)).toBeTruthy()
    expect((screen.getByRole('button', { name: '사람 검토 저장' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('표본에서 연결된 실행 추적을 새 탭으로 열어 검토 입력을 유지한다', async () => {
    const traceId = 'a'.repeat(32)
    const fetch = setup((path) => path === `${base}/${id}` ? json({ ...detail, trace_id: traceId }) : undefined)
    mount(); await select()
    fireEvent.change(screen.getByLabelText('검토 근거 · 필수'), { target: { value: '검토 중인 내용' } })
    const calls = fetch.mock.calls.length
    const link = screen.getByRole('link', { name: 'AI 실행 추적 확인 ↗' })
    const target = new URL(link.getAttribute('href')!, 'https://govbiz.test')
    expect(target.pathname).toBe(`/ops/traces/${traceId}`)
    expect(target.searchParams.get('sample')).toBe(id)
    expect(target.searchParams.get('page')).toBe('1')
    expect(target.searchParams.get('from')).toBe((screen.getByLabelText('시작일 (UTC)') as HTMLInputElement).value)
    expect(target.searchParams.get('to')).toBe((screen.getByLabelText('종료일 (UTC)') as HTMLInputElement).value)
    expect(link.getAttribute('target')).toBe('_blank')
    expect(link.getAttribute('rel')).toBe('noopener noreferrer')
    expect(screen.getByLabelText('검토 근거 · 필수')).toHaveProperty('value', '검토 중인 내용')
    expect(fetch).toHaveBeenCalledTimes(calls)
  })

  it('추적 ID가 없는 기존 표본은 연결할 수 없음을 표시한다', async () => {
    setup(); mount(); await select()
    expect(screen.getByText('이 표본에 연결된 실행 추적 ID가 없습니다. 추적이 수집되지 않았을 수 있습니다.')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'AI 실행 추적 확인 ↗' })).toBeNull()
  })

  it('올바르지 않은 표본 추적 ID는 상세 응답에서 거부한다', async () => {
    setup((path) => path === `${base}/${id}` ? json({ ...detail, trace_id: '../other' }) : undefined)
    await expect(getProductionSample(id)).rejects.toThrow()
  })

  it('모든 항목을 예로 검토하면 근거 없이 저장할 수 있다', async () => {
    const fetch = setup((path, options) => path.endsWith('/review') && options?.method === 'POST'
      ? json({ ...reviewed, review: { ...reviewed.review, note: '' } }) : undefined)
    mount(); await select()
    const button = screen.getByRole('button', { name: '사람 검토 저장' })
    expect(button).toHaveProperty('disabled', true)
    expect(screen.getByLabelText('검토 근거 · 필수')).toHaveProperty('required', true)
    for (const label of ['근거 일치', '질문 관련성', '중요 조건 포함']) fireEvent.change(screen.getByLabelText(new RegExp(`^${label}`)), { target: { value: 'yes' } })
    const note = screen.getByLabelText('검토 근거 · 선택')
    expect(note).toHaveProperty('required', false)
    fireEvent.change(note, { target: { value: '   ' } })
    expect(button).toHaveProperty('disabled', false)
    fireEvent.click(button)
    const savedBadge = await screen.findByText('저장 완료')
    expect(savedBadge.getAttribute('role')).toBe('status')
    expect(savedBadge.parentElement?.contains(screen.getByRole('heading', { name: '입력·결과 검토' }))).toBe(true)
    expect(screen.queryByText('사람 검토를 저장했습니다.')).toBeNull()
    const save = fetch.mock.calls.find(([path]) => path.endsWith('/review'))!
    expect(JSON.parse(save[1]!.body as string)).toMatchObject({ grounded: 'yes', relevant: 'yes', complete: 'yes', note: '' })
    fireEvent.change(screen.getByLabelText('검토 근거 · 선택'), { target: { value: '추가로 확인한 내용' } })
    expect(screen.queryByText('저장 완료')).toBeNull()
  })

  it.each(['no', 'unknown'])('판정에 %s가 있으면 공백이 아닌 근거를 요구한다', async (decision) => {
    const fetch = setup(); mount(); await select()
    for (const label of ['근거 일치', '질문 관련성', '중요 조건 포함']) fireEvent.change(screen.getByLabelText(new RegExp(`^${label}`)), { target: { value: 'yes' } })
    fireEvent.change(screen.getByLabelText(/^근거 일치/), { target: { value: decision } })
    const note = screen.getByLabelText('검토 근거 · 필수')
    expect(note).toHaveProperty('required', true)
    const button = screen.getByRole('button', { name: '사람 검토 저장' })
    fireEvent.change(note, { target: { value: ' \n ' } })
    expect(button).toHaveProperty('disabled', true)
    expect(fetch.mock.calls.some(([path]) => path.endsWith('/review'))).toBe(false)
    fireEvent.change(note, { target: { value: '확인이 필요한 부분' } })
    expect(button).toHaveProperty('disabled', false)
  })

  it('이전 서버가 빈 근거를 거절하면 오류를 표시하고 검토를 저장했다고 알리지 않는다', async () => {
    setup((path) => path.endsWith('/review') ? json({ code: 'INVALID_TEXT' }, 400) : undefined)
    mount(); await select()
    for (const label of ['근거 일치', '질문 관련성', '중요 조건 포함']) fireEvent.change(screen.getByLabelText(new RegExp(`^${label}`)), { target: { value: 'yes' } })
    fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.queryByText('저장 완료')).toBeNull()
    expect(screen.getByRole('button', { name: '사람 검토 저장' })).toHaveProperty('disabled', false)
  })

  it('근거 없이 저장된 검토 이력은 빈 근거 단락을 만들지 않는다', async () => {
    const entry = { ...reviewed.review, note: '' }
    setup((path) => path === `${base}/${id}` ? json({ ...reviewed, review: entry, review_history: [entry] }) : undefined)
    mount(); await select()
    fireEvent.click(screen.getByText('사람 검토 이력 · 1건'))
    const item = screen.getByText('사람 검토 이력 · 1건').closest('details')!.querySelector('li')!
    expect(item.querySelectorAll('p')).toHaveLength(2)
  })

  it('회귀 후보의 활용과 보관 안내를 간결하게 표시한다', async () => {
    setup(); mount(); await select()
    const candidate = within(screen.getByRole('region', { name: '회귀 평가 후보' }))
    expect(candidate.getByText('검토한 답변을 이후 평가에 활용할 후보로 보관합니다.')).toBeTruthy()
    expect(candidate.getByText('보관 안내')).toBeTruthy()
    expect(candidate.getByText('보존 기간이 지나면 후보가 삭제될 수 있어요.')).toBeTruthy()
    expect(candidate.getByText('저장 시점의 내용이며 이후 검토 변경은 반영되지 않아요.')).toBeTruthy()
    expect(candidate.getByText('평가 자료에 자동으로 추가되지 않아요.')).toBeTruthy()
    expect(candidate.getByRole('button', { name: '회귀 후보 저장' })).toHaveProperty('disabled', true)
    expect(candidate.queryByRole('button', { name: '회귀 후보 JSON 다운로드' })).toBeNull()
  })

  it('최신 세션과 CSRF를 사용해 사람 검토와 참조 정답을 저장하고 회귀 후보를 명시적으로 만든다', async () => {
    const fetch = setup((path, options) => {
      if (path.endsWith('/review') && options?.method === 'POST') return json(reviewed)
      if (path.endsWith('/regression-candidate') && options?.method === 'POST') return json({ ...reviewed, regression_candidate_id: candidateId })
      return undefined
    })
    mount(); await select(); fillReview()
    fireEvent.click(screen.getByText('회귀 후보용 정답 작성 · 선택'))
    fireEvent.change(screen.getByLabelText('검토한 참조 답변'), { target: { value: '소상공인' } })
    fireEvent.change(screen.getByLabelText('기대 답변 상태'), { target: { value: 'ANSWERED' } })
    fireEvent.click(screen.getByRole('checkbox', { name: 'chunk-1' }))
    fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    await screen.findByText('저장 완료')
    const save = fetch.mock.calls.find(([path]) => path.endsWith('/review'))!
    expect(save[1]).toMatchObject({ method: 'POST', headers: { 'X-CSRFToken': 'csrf-test' } })
    expect(JSON.parse(save[1]!.body as string)).toMatchObject({ version: 0, material_sha256: detail.material_sha256, grounded: 'yes', relevant: 'yes', complete: 'yes', note: '원문에 명시됨', reference_answer: '소상공인', expected_status: 'ANSWERED', expected_citation_ids: ['chunk-1'] })
    expect(fetch.mock.calls.filter(([path]) => path.endsWith('/regression-candidate'))).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: '회귀 후보 저장' }))
    const candidateBadge = await screen.findByText('회귀 후보 저장 완료')
    expect(candidateBadge.getAttribute('role')).toBe('status')
    expect(candidateBadge.parentElement?.contains(screen.getByRole('heading', { name: '입력·결과 검토' }))).toBe(true)
    expect(screen.queryByText('회귀 후보를 저장했습니다. 현재 고정 평가에 자동으로 편입되지 않습니다.')).toBeNull()
    const candidate = fetch.mock.calls.find(([path]) => path.endsWith('/regression-candidate'))!
    expect(JSON.parse(candidate[1]!.body as string)).toMatchObject({ version: 1, material_sha256: detail.material_sha256 })
    expect(screen.queryByRole('button', { name: '회귀 후보 JSON 다운로드' })).toBeNull()
    expect((screen.getByRole('button', { name: '회귀 후보 저장' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('적합 검토의 저장 답변을 회귀 기준으로 불러와 검토 재저장 없이 후보를 저장한다', async () => {
    const approved = { ...reviewed, review: { ...reviewed.review, reference_answer: '', expected_status: null, expected_citation_ids: [] } }
    const fetch = setup((path, options) => path === `${base}/${id}` ? json(approved)
      : path.endsWith('/regression-candidate') && options?.method === 'POST' ? json({ ...approved, regression_candidate_id: candidateId }) : undefined)
    mount(); await select()
    expect(screen.getByLabelText('회귀 후보 참조 답변')).toHaveProperty('value', detail.material.answer)
    expect(screen.getByLabelText('회귀 후보 기대 답변 상태')).toHaveProperty('value', 'ANSWERED')
    expect(screen.getByRole('checkbox', { name: /공고 내용 2/ })).toHaveProperty('checked', true)
    expect(screen.queryByText('회귀 후보용 정답 작성 · 선택')).toBeNull()
    expect(screen.queryByText('수정한 회귀 기준은 후보를 저장하면 반영됩니다.')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '회귀 후보 저장' }))
    await screen.findByText('회귀 후보 저장 완료')
    const calls = fetch.mock.calls.filter(([path]) => path.endsWith('/regression-candidate'))
    expect(calls).toHaveLength(1)
    expect(JSON.parse(calls[0][1]!.body as string)).toMatchObject({ version: 1, reference_answer: detail.material.answer, expected_status: 'ANSWERED', expected_citation_ids: ['chunk-1'] })
    expect(fetch.mock.calls.some(([path]) => path.endsWith('/review'))).toBe(false)
  })

  it('저장된 수동 기준을 우선 표시하고 후보의 답변과 출처를 수정할 수 있다', async () => {
    const twoChunks = { ...reviewed, material: { ...detail.material, chunks: [...detail.material.chunks, { id: 'chunk-2', document_id: 'bizinfo:NOTICE-1', order: 2, text: '추가 공고 내용' }] } }
    const fetch = setup((path, options) => path === `${base}/${id}` ? json(twoChunks)
      : path.endsWith('/regression-candidate') && options?.method === 'POST' ? json({ ...twoChunks, regression_candidate_id: candidateId }) : undefined)
    mount(); await select()
    expect(screen.getByLabelText('회귀 후보 참조 답변')).toHaveProperty('value', '소상공인')
    fireEvent.change(screen.getByLabelText('회귀 후보 참조 답변'), { target: { value: '검토 후 수정한 답변' } })
    expect(screen.getByText('수정한 회귀 기준은 후보를 저장하면 반영됩니다.')).toBeTruthy()
    fireEvent.click(screen.getByRole('checkbox', { name: /공고 내용 2/ }))
    expect(screen.getByRole('button', { name: '회귀 후보 저장' })).toHaveProperty('disabled', true)
    fireEvent.click(screen.getByRole('checkbox', { name: /공고 내용 3/ }))
    fireEvent.click(screen.getByRole('button', { name: '회귀 후보 저장' }))
    await screen.findByText('회귀 후보 저장 완료')
    const request = fetch.mock.calls.find(([path]) => path.endsWith('/regression-candidate'))!
    expect(JSON.parse(request[1]!.body as string)).toMatchObject({ reference_answer: '검토 후 수정한 답변', expected_status: 'ANSWERED', expected_citation_ids: ['chunk-2'] })
  })

  it('근거 부족으로 검토한 답변은 인용 없이 후보로 저장한다', async () => {
    const approved = { ...reviewed, material: { ...detail.material, answer_status: 'INSUFFICIENT_EVIDENCE', citation_chunk_ids: [] }, review: { ...reviewed.review, reference_answer: '', expected_status: null, expected_citation_ids: [] } }
    const fetch = setup((path, options) => path === `${base}/${id}` ? json(approved)
      : path.endsWith('/regression-candidate') && options?.method === 'POST' ? json({ ...approved, regression_candidate_id: candidateId }) : undefined)
    mount(); await select()
    expect(screen.getByLabelText('회귀 후보 기대 답변 상태')).toHaveProperty('value', 'INSUFFICIENT_EVIDENCE')
    expect(screen.getByRole('group', { name: '회귀 평가에 필요한 출처' })).toHaveProperty('disabled', true)
    fireEvent.click(screen.getByRole('button', { name: '회귀 후보 저장' }))
    await screen.findByText('회귀 후보 저장 완료')
    const request = fetch.mock.calls.find(([path]) => path.endsWith('/regression-candidate'))!
    expect(JSON.parse(request[1]!.body as string)).toMatchObject({ expected_status: 'INSUFFICIENT_EVIDENCE', expected_citation_ids: [] })
  })

  it('검토 변경을 저장해도 수정 중인 후보 기준을 보존한다', async () => {
    const approved = { ...reviewed, review: { ...reviewed.review, reference_answer: '', expected_status: null, expected_citation_ids: [] } }
    const fetch = setup((path, options) => path === `${base}/${id}` ? json(approved)
      : path.endsWith('/review') && options?.method === 'POST' ? json({ ...approved, review_version: 2, review: { ...approved.review, note: '검토 내용 수정' } }) : undefined)
    mount(); await select()
    fireEvent.change(screen.getByLabelText('회귀 후보 참조 답변'), { target: { value: '수정 중인 후보 답변' } })
    fireEvent.change(screen.getByLabelText('검토 근거 · 선택'), { target: { value: '검토 내용 수정' } })
    expect(screen.getByRole('button', { name: '회귀 후보 저장' })).toHaveProperty('disabled', true)
    fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    await screen.findByText('저장 완료')
    expect(screen.getByLabelText('회귀 후보 참조 답변')).toHaveProperty('value', '수정 중인 후보 답변')
    const request = fetch.mock.calls.find(([path]) => path.endsWith('/review'))!
    expect(JSON.parse(request[1]!.body as string)).toMatchObject({ reference_answer: '', note: '검토 내용 수정' })
  })

  it('후보 저장 응답을 확인할 수 없으면 동일 기준의 재시도에 같은 요청 ID를 쓴다', async () => {
    const approved = { ...reviewed, review: { ...reviewed.review, reference_answer: '', expected_status: null, expected_citation_ids: [] } }
    let attempts = 0
    const fetch = setup((path) => path === `${base}/${id}` ? json(approved) : path.endsWith('/regression-candidate')
      ? (++attempts === 1 ? json({}, 503) : json({ ...approved, regression_candidate_id: candidateId })) : undefined)
    mount(); await select(); fireEvent.click(screen.getByRole('button', { name: '회귀 후보 저장' }))
    await screen.findByRole('alert')
    fireEvent.click(screen.getByRole('button', { name: '회귀 후보 저장' }))
    await screen.findByText('회귀 후보 저장 완료')
    const calls = fetch.mock.calls.filter(([path]) => path.endsWith('/regression-candidate'))
    expect(calls).toHaveLength(2)
    expect(JSON.parse(calls[0][1]!.body as string)).toEqual(JSON.parse(calls[1][1]!.body as string))
  })

  it('기존 회귀 후보를 유지하고 다운로드 버튼이나 추가 요청이 없다', async () => {
    const fetch = setup((path) => path === `${base}/${id}` ? json({ ...reviewed, regression_candidate_id: candidateId })
      : undefined)
    mount(); await select()
    expect(screen.queryByRole('button', { name: '회귀 후보 JSON 다운로드' })).toBeNull()
    expect(screen.getByRole('button', { name: '회귀 후보 저장' })).toHaveProperty('disabled', true)
    expect(fetch.mock.calls.some(([path]) => path.endsWith('/regression-candidate'))).toBe(false)
    expect(fetch.mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false)
  })

  it('검토 충돌 뒤 재저장을 차단하고 새로고침한 버전으로만 다시 입력한다', async () => {
    const fetch = setup((path) => path.endsWith('/review') ? json({}, 409) : undefined)
    mount(); await select(); fillReview(); fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    await screen.findByText('검토 기록이 변경되었습니다. 상세 새로고침 후 다시 검토하세요.')
    expect((screen.getByRole('button', { name: '회귀 후보 저장' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    expect(fetch.mock.calls.filter(([path]) => path.endsWith('/review'))).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '입력 초기화하고 상세 새로고침' }))
    await waitFor(() => expect((screen.getByLabelText(/검토 근거 · (필수|선택)/) as HTMLTextAreaElement).value).toBe(''))
    expect(screen.queryByText('검토 기록이 변경되었습니다. 상세 새로고침 후 다시 검토하세요.')).toBeNull()
  })

  it('불확실한 저장 응답의 동일 입력 재시도는 같은 요청 ID를 사용한다', async () => {
    let attempts = 0
    const fetch = setup((path) => path.endsWith('/review') ? (++attempts === 1 ? json({}, 503) : json(reviewed)) : undefined)
    mount(); await select(); fillReview(); fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    await screen.findByRole('alert'); fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    await screen.findByText('저장 완료')
    const calls = fetch.mock.calls.filter(([path]) => path.endsWith('/review'))
    expect(JSON.parse(calls[0][1]!.body as string).request_id).toBe(JSON.parse(calls[1][1]!.body as string).request_id)
  })

  it.each(['pending', 'error'])('구조 검사 %s 상태에는 사람 검토 저장을 차단한다', async (checks_status) => {
    setup((path) => path === `${base}/${id}` ? json({ ...detail, checks_status }) : undefined)
    mount(); await select(); expect(screen.getByText(checks_status === 'pending' ? '구조 검사가 완료된 뒤 사람 검토를 저장할 수 있습니다.' : '구조 검사를 완료하지 못해 사람 검토를 저장할 수 없습니다.')).toBeTruthy()
    expect((screen.getByRole('group', { name: '사람 검토' }) as HTMLFieldSetElement).disabled).toBe(true)
  })

  it.each([401, 403])('상세 인증 오류 %s는 상위 세션을 재확인한다', async (status) => {
    setup((path) => path === `${base}/${id}` ? json({}, status) : undefined)
    const expired = vi.fn(); mount(expired, `/ops/production-quality?sample=${id}`)
    await waitFor(() => expect(expired).toHaveBeenCalledOnce())
    expect(screen.queryByRole('form', { name: '운영 표본 사람 검토' })).toBeNull()
  })

  it('저장 전 계정이 바뀌면 다른 계정으로 검토를 기록하지 않는다', async () => {
    const fetch = setup((path) => path === '/api/v1/ops/session' ? json({ ...session, user: { id: 'core:100', username: 'other' } }) : undefined)
    const expired = vi.fn(); mount(expired); await select(); fillReview(); fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    await waitFor(() => expect(expired).toHaveBeenCalledOnce())
    expect(fetch.mock.calls.some(([path]) => path.endsWith('/review'))).toBe(false)
    expect(screen.queryByText(detail.material.question)).toBeNull()
  })

  it('목록 장애를 빈 표본으로 숨기지 않는다', async () => {
    setup((path) => path.includes('?') ? json({}, 503) : undefined)
    mount(); await screen.findByRole('alert')
    expect(screen.queryByText('아직 저장된 운영 표본이 없습니다.')).toBeNull()
    const scopeSection = screen.getByRole('region', { name: '운영 표본 수집 범위' })
    const filter = within(scopeSection).getByLabelText('검토할 기능')
    expect(filter).toHaveProperty('disabled', false)
    fireEvent.change(filter, { target: { value: 'support-program-search' } })
    const params = new URLSearchParams(screen.getByLabelText('현재 표본 경로').textContent!)
    expect(params.get('page')).toBe('1')
    expect(params.get('scope')).toBe('support-program-search')
    expect(params.get('from')).toBe((screen.getByLabelText('시작일 (UTC)') as HTMLInputElement).value)
    expect(params.get('to')).toBe((screen.getByLabelText('종료일 (UTC)') as HTMLInputElement).value)
  })

  it('다음 페이지는 해당 페이지 번호로 읽고 이전 표본 선택을 지운다', async () => {
    const fetch = setup((path) => path === `${base}?page=1` ? json({ ...page, next: true }) : path === `${base}?page=2` ? json({ ...page, page: 2, results: [] }) : undefined)
    mount(); await select(); fireEvent.click(screen.getByRole('button', { name: '다음' }))
    await screen.findByText('2페이지')
    expect(screen.queryByRole('region', { name: '운영 표본 상세 검토' })).toBeNull()
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining(`${base}?page=2&from=`), expect.anything())
  })

  it('판단 보류인 사람 검토는 참조 답변이 있어도 회귀 후보로 저장하지 못한다', async () => {
    setup((path) => path === `${base}/${id}` ? json({ ...reviewed, review: { ...reviewed.review, grounded: 'unknown', verdict: 'unassessable' } }) : undefined)
    mount(); await select()
    expect(screen.getByText(/최근 사람 검토: 판단 보류/)).toBeTruthy()
    expect((screen.getByRole('button', { name: '회귀 후보 저장' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('문제 있음 검토는 기존에 직접 저장한 기준으로 후보를 만들고 답변을 자동 채우지 않는다', async () => {
    const issue = { ...reviewed, review: { ...reviewed.review, verdict: 'issue', grounded: 'no' } }
    const fetch = setup((path, options) => path === `${base}/${id}` ? json(issue)
      : path.endsWith('/regression-candidate') && options?.method === 'POST' ? json({ ...issue, regression_candidate_id: candidateId }) : undefined)
    mount(); await select()
    expect(screen.queryByRole('group', { name: '회귀 기준 확인' })).toBeNull()
    expect(screen.getByText('회귀 후보용 정답 작성 · 선택')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '회귀 후보 저장' }))
    await screen.findByText('회귀 후보 저장 완료')
    const request = fetch.mock.calls.find(([path]) => path.endsWith('/regression-candidate'))!
    expect(JSON.parse(request[1]!.body as string)).not.toHaveProperty('reference_answer')
  })

  it('이미 검토한 표본도 편집 중이면 이전 검토로 후보를 만드는 버튼을 잠근다', async () => {
    setup((path) => path === `${base}/${id}` ? json(reviewed) : undefined)
    mount(); await select()
    expect((screen.getByRole('button', { name: '회귀 후보 저장' }) as HTMLButtonElement).disabled).toBe(false)
    fireEvent.change(screen.getByLabelText(/검토 근거 · (필수|선택)/), { target: { value: '수정 중인 판단' } })
    expect((screen.getByRole('button', { name: '회귀 후보 저장' }) as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText('변경한 검토 입력을 먼저 저장해야 회귀 후보를 만들 수 있습니다.')).toBeTruthy()
  })

  it.each([{ checks_status: 'pending', check_codes: [] }, { checks_status: 'error', check_codes: [] }, { checks_status: 'checked', check_codes: ['ANSWER_WITHOUT_CITATION'] }])('적합 검토 이후에도 구조 검사 문제 $checks_status 상태에는 자동 기준의 후보 저장을 막는다', async (checks) => {
    setup((path) => path === `${base}/${id}` ? json({ ...reviewed, ...checks }) : undefined)
    mount(); await select()
    expect(screen.getByText('구조 검사가 완료되고 확인할 문제가 없어야 적합 검토를 회귀 후보로 저장할 수 있습니다.')).toBeTruthy()
    expect(screen.getByRole('button', { name: '회귀 후보 저장' })).toHaveProperty('disabled', true)
  })

  it('검토 이력은 각 작성자와 근거를 텍스트로 보존해 표시한다', async () => {
    setup((path) => path === `${base}/${id}` ? json({ ...reviewed, review_history: [{ ...reviewed.review, note: '<script>검토 근거</script>' }] }) : undefined)
    const view = mount(); await select(); fireEvent.click(screen.getByText('사람 검토 이력 · 1건'))
    expect(screen.getByText('<script>검토 근거</script>')).toBeTruthy()
    expect(screen.getByText('근거 일치: 예 · 질문 관련성: 예 · 중요 조건 포함: 예')).toBeTruthy()
    expect(view.container.querySelector('script')).toBeNull()
  })

  it('다른 표본·페이지·위험 URL 응답은 거절한다', async () => {
    setup((path) => path.includes('?') ? json({ ...page, page: 2 }) : json({ ...detail, id: candidateId }))
    await expect(getProductionQuality(1)).rejects.toThrow()
    await expect(getProductionSample(id)).rejects.toThrow()
    setup(() => json({ ...detail, trace_url: 'javascript:alert(1)' }))
    await expect(getProductionSample(id)).rejects.toThrow()
    setup(() => json({ ...page, days: [{ date: '2026-10-14', samples: 1, reviewed: 0, acceptable: 1, issues: 0, unassessable: 0 }] }))
    await expect(getProductionQuality(1)).rejects.toThrow()
    setup(() => json({ ...reviewed, review: { ...reviewed.review, grounded: 'unknown' } }))
    await expect(getProductionSample(id)).rejects.toThrow()
  })

  it('떠난 화면에 늦게 도착한 인증 오류를 반영하지 않는다', async () => {
    let resolve!: (response: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    setup((path) => path === `${base}/${id}` ? pending : undefined)
    const expired = vi.fn(); const view = mount(expired, `/ops/production-quality?sample=${id}`); view.unmount()
    await act(async () => { resolve(json({}, 401)); await pending })
    expect(expired).not.toHaveBeenCalled()
  })
})


const featureCases = [
  ['assistant-agent', '통합 도우미', ['도구 근거 일치', '요청 해결', '중요 안내 포함']],
  ['support-program-search', '공고 검색', ['검색 조건 일치', '검색 관련성', '결과 설명 충분']],
  ['application-document-generation', '신청 문서 생성', ['제공 자료 일치', '작성 요청 충족', '필수 항목 포함']],
  ['combination-review', '중복 검토', ['공고 조건 일치', '검토 요청 충족', '제한 조건 포함']],
] as const
const featureDetail = (feature: typeof featureCases[number]) => ({
  ...detail, scope: feature[0], regression_supported: false,
  review_criteria: ['grounded', 'relevant', 'complete'].map((key, index) => ({ key, label: feature[2][index], description: `${feature[1]} 검토 기준 ${index + 1}` })),
  material: { question: '저장된 요청 <script>실행 금지</script>', contexts: [{ id: 'context-1', label: '선택 공고 조건', text: '지역: 서울\n대상: 소상공인' }], output: '저장된 결과 <img src=x onerror="bad()">', output_status: 'COMPLETED', context_truncated: false, output_truncated: false },
})

describe('기능별 운영 표본 품질', () => {
  it('기능 변경 후 늦게 도착한 이전 공고 제목을 새 목록에 반영하지 않는다', async () => {
    let resolve!: (value: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    const next = { ...featureDetail(featureCases[1]), source_document_id: 'BIZINFO:PBLN_NEW' }
    const fetch = setup((path) => path === `${base}?page=1` ? json({ ...page, results: [{ ...row, source_document_id: 'BIZINFO:PBLN_OLD' }] })
      : path === `${base}?page=1&scope=support-program-search` ? json({ ...page, scope: 'support-program-search', results: [next] })
        : path.includes('sourceProgramId=PBLN_OLD') ? pending
          : path.includes('sourceProgramId=PBLN_NEW') ? json(programDetail('BIZINFO', 'PBLN_NEW', '새 공고 제목')) : undefined)
    mount()
    await waitFor(() => expect(fetch.mock.calls.some(([path]) => path.includes('sourceProgramId=PBLN_OLD'))).toBe(true))
    const oldSignal = fetch.mock.calls.find(([path]) => path.includes('sourceProgramId=PBLN_OLD'))![1]!.signal!
    fireEvent.change(screen.getByLabelText('검토할 기능'), { target: { value: 'support-program-search' } })
    expect(await screen.findByText('새 공고 제목')).toBeTruthy()
    expect(oldSignal.aborted).toBe(true)
    await act(async () => { resolve(json(programDetail('BIZINFO', 'PBLN_OLD', '이전 공고 제목'))); await pending })
    expect(screen.queryByText('이전 공고 제목')).toBeNull()
    expect(screen.getByText('새 공고 제목')).toBeTruthy()
  })

  it.each(featureCases)('%s의 입력·결과와 서버 검토 기준을 표시하고 검토를 저장한다', async (scope, label, labels) => {
    const value = featureDetail([scope, label, labels] as typeof featureCases[number])
    const fetch = setup((path) => {
      if (path === `${base}?page=1&scope=${scope}`) return json({ ...page, scope, results: [value] })
      if (path === `${base}/${id}`) return json(value)
      if (path.endsWith('/review')) return json({ ...value, review_version: 1, review: { ...reviewed.review, note: '저장 자료와 결과를 대조했습니다.', reference_answer: '', expected_status: null, expected_citation_ids: [] } })
      return undefined
    })
    const view = mount(vi.fn(), `/ops/production-quality?scope=${scope}&sample=${id}`)
    await screen.findByText(value.material.output)
    expect(screen.getByRole('heading', { name: `저장·검토 범위 · ${label}` })).toBeTruthy()
    expect(screen.getByText('선택 공고 조건')).toBeTruthy()
    expect(screen.getByText('지역: 서울 대상: 소상공인')).toBeTruthy()
    expect(screen.getByText(value.material.question)).toBeTruthy()
    expect(view.container.querySelector('script, img')).toBeNull()
    expect(screen.queryByRole('button', { name: '회귀 후보 저장' })).toBeNull()
    expect(screen.queryByRole('button', { name: '회귀 후보 JSON 다운로드' })).toBeNull()
    expect(screen.queryByText('회귀 후보용 정답 작성 · 선택')).toBeNull()
    expect(screen.getByText('이 기능은 검토 결과를 저장할 수 있지만 회귀 평가 후보는 아직 지원하지 않습니다.')).toBeTruthy()
    for (const criterion of labels) fireEvent.change(screen.getByLabelText(new RegExp(`^${criterion}`)), { target: { value: 'yes' } })
    fireEvent.change(screen.getByLabelText(/검토 근거 · (필수|선택)/), { target: { value: '저장 자료와 결과를 대조했습니다.' } })
    fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    await screen.findByText('저장 완료')
    const save = fetch.mock.calls.find(([path]) => path.endsWith('/review'))!
    expect(JSON.parse(save[1]!.body as string)).toMatchObject({ grounded: 'yes', relevant: 'yes', complete: 'yes', reference_answer: '', expected_status: null, expected_citation_ids: [] })
    expect(fetch.mock.calls.some(([path]) => path.endsWith('/regression-candidate'))).toBe(false)
  })

  it('기능 변경은 1페이지에서 선택을 지우고 이후 표본 선택·페이지 이동에 기능을 유지한다', async () => {
    const value = featureDetail(featureCases[1])
    const scope = value.scope
    const fetch = setup((path) => {
      if (path === `${base}?page=2`) return json({ ...page, scope: 'all', page: 2 })
      if (path === `${base}?page=1&scope=${scope}`) return json({ ...page, scope, results: [value], next: true })
      if (path === `${base}?page=2&scope=${scope}`) return json({ ...page, scope, page: 2, results: [] })
      if (path === `${base}/${id}`) return json(value)
      return undefined
    })
    mount(vi.fn(), `/ops/production-quality?page=2&sample=${id}`)
    await screen.findByText(value.material.output)
    fireEvent.change(screen.getByLabelText('검토할 기능'), { target: { value: scope } })
    await screen.findByRole('heading', { name: '저장·검토 범위 · 공고 검색' })
    expect(screen.queryByRole('region', { name: '운영 표본 상세 검토' })).toBeNull()
    expect(new URLSearchParams(screen.getByLabelText('현재 표본 경로').textContent!).get('scope')).toBe(scope)
    fireEvent.click(await screen.findByRole('button', { name: 'bizinfo:NOTICE-1 표본 검토' }))
    await screen.findByText(value.material.output)
    expect(new URLSearchParams(screen.getByLabelText('현재 표본 경로').textContent!).get('sample')).toBe(id)
    fireEvent.click(screen.getByRole('button', { name: '다음' }))
    await screen.findByText('2페이지')
    expect(new URLSearchParams(screen.getByLabelText('현재 표본 경로').textContent!).get('page')).toBe('2')
    expect(screen.queryByRole('region', { name: '운영 표본 상세 검토' })).toBeNull()
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining(`${base}?page=2&scope=${scope}&from=`), expect.anything())
  })

  it('전체 기능은 서로 다른 표본을 함께 표시하고 신규 결과없음을 오류로 표시하지 않는다', async () => {
    const value = featureDetail(featureCases[1])
    const search = { ...value, id: candidateId, source_document_id: '검색 요청', material: { ...value.material, contexts: [], output: '', output_status: 'NO_RESULTS' } }
    setup((path) => path === `${base}?page=1` ? json({ ...page, scope: 'all', results: [row, search], count: 2 }) : path === `${base}/${candidateId}` ? json(search) : undefined)
    mount()
    expect((await screen.findByRole('region', { name: '운영 표본 목록' })).textContent).toContain('공고 검색')
    fireEvent.click(screen.getByRole('button', { name: '검색 요청 표본 검토' }))
    await screen.findByRole('heading', { name: '저장 결과 · 결과 없음' })
    expect(screen.getByText(/저장된 입력·근거가 없습니다/)).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it.each([[true, false], [false, true], [true, true]])('잘린 입력(%s)·결과(%s)는 판정 제한을 안내한다', async (context_truncated, output_truncated) => {
    const value = featureDetail(featureCases[2])
    setup((path) => path === `${base}/${id}` ? json({ ...value, material: { ...value.material, context_truncated, output_truncated } }) : undefined)
    mount(vi.fn(), `/ops/production-quality?sample=${id}`)
    expect((await screen.findByRole('note')).textContent).toContain('저장 용량 제한')
    expect(screen.getByRole('note').textContent).toContain('판단 불가')
  })

  it('검사 오류와 잘림이 겹쳐도 저장할 수 없는 판단을 안내하지 않는다', async () => {
    const value = featureDetail(featureCases[1])
    setup((path) => path === `${base}/${id}` ? json({ ...value, checks_status: 'error', check_codes: ['STRUCTURAL_CHECK_FAILED'], material: { ...value.material, context_truncated: true } }) : undefined)
    mount(vi.fn(), `/ops/production-quality?sample=${id}`)
    expect((await screen.findByRole('note')).textContent).toContain('입력·근거의 일부가 생략된 표본입니다.')
    expect(screen.getByRole('note').textContent).not.toContain('판단 불가')
    expect(screen.getByRole('alert').textContent).toContain('사람 검토를 저장할 수 없습니다.')
  })

  it('다른 기능 목록·잘못된 자료 형식·중복 검토 기준과 신규 기능 회귀 지원 응답을 거절한다', async () => {
    const value = featureDetail(featureCases[0])
    setup(() => json({ ...page, scope: 'all', results: [value] }))
    await expect(getProductionQuality(1, undefined, value.scope)).rejects.toThrow()
    setup(() => json({ ...page, scope: value.scope, results: [row] }))
    await expect(getProductionQuality(1, undefined, value.scope)).rejects.toThrow()
    for (const invalid of [
      { ...value, material: detail.material },
      { ...detail, material: value.material },
      { ...value, review_criteria: [value.review_criteria[0], value.review_criteria[0], value.review_criteria[0]] },
      { ...value, regression_supported: true },
      { ...value, regression_candidate_id: candidateId },
    ]) {
      setup(() => json(invalid))
      await expect(getProductionSample(id)).rejects.toThrow()
    }
  })
  it('입력 미수집과 잘림 코드를 한글로 안내하고 전부 예인 적합 저장을 차단한다', async () => {
    const value = { ...featureDetail(featureCases[2]), check_codes: ['CONTEXT_NOT_CAPTURED', 'CONTEXT_TRUNCATED', 'OUTPUT_TRUNCATED'] }
    const fetch = setup((path) => path === `${base}/${id}` ? json(value) : undefined)
    mount(vi.fn(), `/ops/production-quality?sample=${id}`)
    await screen.findByText('검토할 입력·근거가 저장되지 않음')
    expect(screen.getByText('저장 용량 제한으로 입력·근거 일부 생략')).toBeTruthy()
    expect(screen.getByText('저장 용량 제한으로 결과 일부 생략')).toBeTruthy()
    const form = screen.getByRole('form', { name: '운영 표본 사람 검토' })
    for (const criterion of value.review_criteria) fireEvent.change(within(form).getByLabelText(new RegExp(`^${criterion.label}`)), { target: { value: 'yes' } })
    fireEvent.change(within(form).getByLabelText(/검토 근거 · (필수|선택)/), { target: { value: '잘린 부분은 확인할 수 없습니다.' } })
    expect((within(form).getByRole('button', { name: '사람 검토 저장' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.submit(form)
    expect(fetch.mock.calls.some(([path]) => path.endsWith('/review'))).toBe(false)
  })

  it('자료가 부족한 표본도 판단 불가 검토와 근거는 저장할 수 있다', async () => {
    const value = { ...featureDetail(featureCases[2]), check_codes: ['CONTEXT_NOT_CAPTURED'] }
    setup((path) => path === `${base}/${id}` ? json(value) : path.endsWith('/review') ? json({ ...value, review_version: 1, review: { ...reviewed.review, verdict: 'unassessable', grounded: 'unknown', relevant: 'unknown', complete: 'unknown', reference_answer: '', expected_status: null, expected_citation_ids: [] } }) : undefined)
    mount(vi.fn(), `/ops/production-quality?sample=${id}`)
    await screen.findByText('검토할 입력·근거가 저장되지 않음')
    fireEvent.change(screen.getByLabelText(/검토 근거 · (필수|선택)/), { target: { value: '저장 자료가 부족해 판단하지 않았습니다.' } })
    fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    await screen.findByText('저장 완료')
    expect(screen.getByText(/최근 사람 검토: 판단 보류/)).toBeTruthy()
  })

  it.each([
    ['STRUCTURAL_ISSUES_REQUIRE_REVIEW', '구조 오류나 저장 자료의 누락·잘림이 있는 표본은 적합으로 저장할 수 없습니다.'],
    ['REGRESSION_SCOPE_UNSUPPORTED', '이 기능은 사람 검토만 저장할 수 있으며 회귀 후보용 정답과 인용은 지원하지 않습니다.'],
  ])('%s 저장 거절은 구체적인 원인을 알리고 입력을 보존한다', async (code, message) => {
    const value = featureDetail(featureCases[0])
    setup((path) => path === `${base}/${id}` ? json(value) : path.endsWith('/review') ? json({ code }, 400) : undefined)
    mount(vi.fn(), `/ops/production-quality?sample=${id}`)
    await screen.findByText(value.material.output)
    for (const criterion of value.review_criteria) fireEvent.change(screen.getByLabelText(new RegExp(`^${criterion.label}`)), { target: { value: 'yes' } })
    fireEvent.change(screen.getByLabelText(/검토 근거 · (필수|선택)/), { target: { value: '검토 근거 보존' } })
    fireEvent.click(screen.getByRole('button', { name: '사람 검토 저장' }))
    expect((await screen.findByRole('alert')).textContent).toContain(message)
    expect((screen.getByLabelText(/검토 근거 · (필수|선택)/) as HTMLTextAreaElement).value).toBe('검토 근거 보존')
  })

  it.each([200, 401])('기능 변경 후 늦게 도착한 이전 목록 응답(%s)은 목록·세션을 바꾸지 않는다', async (status) => {
    let resolve!: (response: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    const value = featureDetail(featureCases[1])
    setup((path) => path === `${base}?page=1` ? pending : path === `${base}?page=1&scope=${value.scope}` ? json({ ...page, scope: value.scope, results: [value] }) : undefined)
    const expired = vi.fn(); mount(expired)
    expect(screen.getByText('운영 표본을 불러오고 있습니다.').getAttribute('role')).toBe('status')
    const scopeSection = screen.getByRole('region', { name: '운영 표본 수집 범위' })
    fireEvent.change(within(scopeSection).getByLabelText('검토할 기능'), { target: { value: value.scope } })
    await screen.findByRole('button', { name: 'bizinfo:NOTICE-1 표본 검토' })
    await act(async () => { resolve(json({ ...page, scope: 'all' }, status)); await pending })
    expect(screen.getByRole('heading', { name: '저장·검토 범위 · 공고 검색' })).toBeTruthy()
    expect(screen.queryByRole('heading', { name: '저장·검토 범위 · 전체 기능' })).toBeNull()
    expect(expired).not.toHaveBeenCalled()
  })

})
