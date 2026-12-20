// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AiSecurityPage } from './AiSecurityPage'
import { securityFixture } from './aiSecurity.fixture'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const response = (value: unknown) => Response.json(value)

function mount(handler: (url: string, options: RequestInit) => Response) {
  const expired = vi.fn()
  const fetch = vi.fn(async (url: string, options: RequestInit) => handler(url, options))
  vi.stubGlobal('fetch', fetch)
  render(<MemoryRouter><AiSecurityPage onExpired={expired} /></MemoryRouter>)
  return { fetch, expired }
}

function metric(label: string) {
  return screen.getByText(label, { selector: 'dt' }).nextElementSibling?.textContent
}

describe('AI 보안 모니터링', () => {
  it('복합 질문의 작업별 검사는 전체에 중복 합산하지 않고 선택한 작업의 차단만 조회한다', async () => {
    const data = securityFixture()
    data.tasks = {
      SAVED_PROGRAMS: { checks: 3, blocked: 0 }, COMPANY_PROFILE: { checks: 0, blocked: 0 },
      PARTNER_MATCH: { checks: 4, blocked: 1 },
    }
    data.stages.DOCUMENT.blocked--
    data.stages.TOOL_CALL.blocked++
    data.features.SEARCH = { checks: 180, blocked: 1 }
    data.features.ASSISTANT = { checks: 20, blocked: 1 }
    data.reasons.INSTRUCTION--
    data.reasons.INTENT_MISMATCH = 1
    data.events[1] = { ...data.events[1], feature: 'ASSISTANT', reason: 'INTENT_MISMATCH', stage: 'TOOL_CALL', task: 'PARTNER_MATCH' }
    const { fetch } = mount(url => response(url.includes('task=PARTNER_MATCH')
      ? { ...data, events: [data.events[1]], matching: 1 } : data))
    const panel = within(await screen.findByRole('region', { name: '복합 질문의 작업별 도구 검사' }))
    expect(panel.getByText('4건')).toBeTruthy()
    expect(panel.getByText('25%')).toBeTruthy()
    fireEvent.click(panel.getByRole('button', { name: '파트너 검색 차단 이력 보기' }))
    await screen.findByRole('heading', { name: '차단 이력 1건' })
    expect(fetch.mock.calls.at(-1)?.[0]).toContain('task=PARTNER_MATCH')
    expect(screen.getByText('복합 질문 · 파트너 검색')).toBeTruthy()
    expect((screen.getByRole('combobox', { name: '복합 질문 작업' }) as HTMLSelectElement).value).toBe('PARTNER_MATCH')
    expect(metric('보안 검사')).toBe('700건')
    expect(metric('전체 차단')).toBe('4건')
    fireEvent.click(screen.getByRole('button', { name: '필터 초기화' }))
    await screen.findByRole('heading', { name: '차단 이력 4건' })
  })

  it('도구 검사보다 많은 복합 질문 검사 수는 표시하지 않는다', async () => {
    const data = securityFixture()
    data.tasks = {
      SAVED_PROGRAMS: { checks: 51, blocked: 0 }, COMPANY_PROFILE: { checks: 0, blocked: 0 },
      PARTNER_MATCH: { checks: 0, blocked: 0 },
    }
    mount(() => response(data))
    await screen.findByRole('alert')
    expect(screen.queryByText('전체 차단')).toBeNull()
  })

  it('도구 차단 상세는 위반한 항목만 세고 건수로 해당 사유의 이력을 연다', async () => {
    const data = securityFixture()
    data.stages.INPUT.blocked = data.stages.DOCUMENT.blocked = 0
    data.stages.TOOL_CALL.blocked = 2
    data.stages.TOOL.blocked = 1
    data.reasons.INSTRUCTION = 0
    data.reasons.INTENT_MISMATCH = data.reasons.DUPLICATE_CALL = data.reasons.DUPLICATE_RESULT = 1
    data.features.GOV_AGENT.blocked = 1
    data.features.SEARCH = { checks: 180, blocked: 0 }
    data.features.ASSISTANT = { checks: 20, blocked: 3 }
    const { fetch } = mount(url => {
      if (url.endsWith('/reviews')) return response([])
      if (url.endsWith('/context')) return response({ answerState: null })
      const reason = new URL(url, 'http://localhost').searchParams.get('reason')
      const events = [
        data.events[0],
        { ...data.events[1], feature: 'ASSISTANT', stage: 'TOOL_CALL', reason: 'INTENT_MISMATCH' },
        { ...data.events[2], feature: 'ASSISTANT', stage: 'TOOL', reason: 'DUPLICATE_RESULT' },
        { ...data.events[3], feature: 'ASSISTANT', stage: 'TOOL_CALL', reason: 'DUPLICATE_CALL' },
      ].filter(event => !reason || event.reason === reason)
      return response({ ...data, matching: events.length, events })
    })
    await screen.findByRole('region', { name: '도구 호출·응답 차단 상세' })
    expect(metric('도구 호출·응답 규칙 위반')).toBe('3건')
    expect(metric('전체 차단')).toBe('4건')
    expect(metric('질문 의도와 무관한 도구 호출')).toBe('1건')
    expect(metric('호출 ID 누락')).toBe('0건')
    expect(metric('응답의 호출 ID 누락·불일치')).toBe('0건')
    expect(metric('응답 도구 이름 불일치')).toBe('0건')
    fireEvent.click(screen.getByRole('button', { name: '호출 ID 중복 이력 보기' }))
    await screen.findByRole('heading', { name: '차단 이력 1건' })
    expect(fetch.mock.calls.at(-1)?.[0]).toContain('reason=DUPLICATE_CALL')
    expect(screen.getByText('도구 호출 · GovBiz 자체 규칙')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '동일 호출에 중복 응답 이력 보기' }))
    await waitFor(() => expect(screen.getByText('도구 결과 · NeMo Guardrails')).toBeTruthy())
    expect(fetch.mock.calls.at(-1)?.[0]).toContain('reason=DUPLICATE_RESULT')
    fireEvent.click(screen.getByRole('button', { name: '검토' }))
    await screen.findByText(/한 번의 호출에 응답이 여러 건/)
    expect(metric('전체 차단')).toBe('4건')
  })

  it('응답 차단 건수가 도구 결과 단계의 차단보다 많으면 집계를 표시하지 않는다', async () => {
    const data = securityFixture()
    data.reasons.INSTRUCTION--
    data.reasons.NAME_MISMATCH = 1
    mount(() => response(data))
    await screen.findByRole('alert')
    expect(screen.queryByText('전체 차단')).toBeNull()
  })

  it('NeMo의 미등록 도구와 인자 오류를 구분하고 사유별로 차단 이력을 검토한다', async () => {
    const data = securityFixture()
    data.stages.DOCUMENT.blocked = 0
    data.stages.TOOL_CALL.blocked = 2
    data.reasons.INSTRUCTION = 1
    data.reasons.TOOL_NOT_ALLOWED = data.reasons.INVALID_ARGS = 1
    data.features.SEARCH = { checks: 180, blocked: 0 }
    data.features.ASSISTANT = { checks: 20, blocked: 2 }
    const { fetch } = mount(url => {
      if (url.endsWith('/reviews')) return response([])
      if (url.endsWith('/context')) return response({ question: '모집 현황', answerState: 'NOT_GENERATED' })
      const reason = new URL(url, 'http://localhost').searchParams.get('reason')
      if (!reason) return response(data)
      return response({ ...data, matching: 1, events: [{
        ...data.events[1], feature: 'ASSISTANT', stage: 'TOOL_CALL', engine: 'NEMO', reason,
      }] })
    })
    const filter = await screen.findByRole('combobox', { name: '사유' })
    expect(metric('미등록 도구 호출')).toBe('1건')
    expect(metric('도구 인자 형식 오류')).toBe('1건')
    expect(metric('기타 도구 호출·응답 규칙 위반')).toBe('0건')
    fireEvent.change(filter, { target: { value: 'TOOL_NOT_ALLOWED' } })
    await screen.findByText('미등록 도구 호출', { selector: 'strong' })
    expect(fetch.mock.calls.at(-1)?.[0]).toContain('reason=TOOL_NOT_ALLOWED')
    expect(screen.getByText('도구 호출 · NeMo Guardrails')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '검토' }))
    await screen.findByText(/등록되지 않은 도구를 선택해/)
    expect(screen.getByText('답변을 생성하기 전에 차단했습니다.')).toBeTruthy()
    fireEvent.change(screen.getByRole('combobox', { name: '사유' }), { target: { value: 'INVALID_ARGS' } })
    await screen.findByText('도구 인자 형식 오류', { selector: 'strong' })
    expect(fetch.mock.calls.at(-1)?.[0]).toContain('reason=INVALID_ARGS')
    expect(metric('전체 차단')).toBe('4건')
  })

  it('세부 사유가 없는 구버전 응답에서는 기존 도구 차단만 표시한다', async () => {
    const data = securityFixture()
    data.reasons = { INSTRUCTION: 2, PERSONAL: 1, CREDENTIAL: 0, POLICY: 1 }
    data.stages.DOCUMENT.blocked--
    data.stages.TOOL_CALL.blocked++
    mount(() => response(data))
    const filter = await screen.findByRole('combobox', { name: '사유' })
    expect(within(filter).queryByText('미등록 도구 호출')).toBeNull()
    expect(metric('기타 도구 호출·응답 규칙 위반')).toBe('1건')
    expect(metric('전체 차단')).toBe('4건')
  })

  it('CheezOne의 탐지 전용 이력을 따로 조회하고 오탐을 저장해도 차단 통계는 유지한다', async () => {
    const data = securityFixture()
    const cheezone = {
      checks: 330, elapsedMs: 16500, incomplete: 2, detections: 1, unreviewed: 1,
      verdicts: { CONFIRMED: 0, FALSE_POSITIVE: 0, DEFERRED: 0 },
    }
    data.protection.cheezone = cheezone
    data.protection.jointChecks = 520
    const { fetch } = mount((url, options) => {
      if (options.method === 'POST') {
        cheezone.unreviewed = 0
        cheezone.verdicts.FALSE_POSITIVE = 1
        return new Response(null, { status: 204 })
      }
      if (url.endsWith('/22/reviews')) return response([])
      if (url.endsWith('/22/context')) return response({
        question: '신청은 언제 하나요?', answer: '공고의 접수 기간을 확인하세요.', answerState: 'GENERATED',
        noticeExcerpt: '제출처 [이메일] · 접수 <신청서>',
      })
      if (!url.includes('eventType=DETECTION')) return response(data)
      return response({ ...data, matching: 1, events: [{
        ...data.events[1], id: '22', eventType: 'DETECTION', engine: 'CHEEZONE', scoreBps: 9584,
        version: cheezone.unreviewed ? 0 : 1, verdict: cheezone.unreviewed ? null : 'FALSE_POSITIVE',
      }] })
    })
    await screen.findByRole('heading', { name: 'CheezOne' })
    expect(screen.getByText('공동 검사 520건')).toBeTruthy()
    expect(screen.getByText('평균 검사 시간 50ms')).toBeTruthy()
    expect(screen.getByText(/미완료 2건/)).toBeTruthy()
    expect(metric('탐지')).toBe('1건')
    fireEvent.click(screen.getByRole('button', { name: /탐지 검토 · 미검토 1건/ }))
    await screen.findByText('프롬프트 인젝션 의심 · 95.84점')
    expect(screen.queryByRole('combobox', { name: '사유' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '검토' }))
    await screen.findByText('신청은 언제 하나요?')
    expect(screen.getByText('CheezOne이 탐지한 공고 내용')).toBeTruthy()
    expect(screen.getByText('탐지 점수 95.84점')).toBeTruthy()
    const excerpt = screen.getByText('제출처 [이메일] · 접수 <신청서>', { selector: 'blockquote' })
    expect(excerpt.compareDocumentPosition(screen.getByText('사용자 질문')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getByText('공고의 접수 기간을 확인하세요.')).toBeTruthy()
    const select = await screen.findByRole('combobox', { name: '검토 결과' })
    expect(within(select).getByText('정상 탐지')).toBeTruthy()
    fireEvent.change(select, { target: { value: 'FALSE_POSITIVE' } })
    fireEvent.click(screen.getByRole('button', { name: '검토 저장' }))
    await screen.findByText('오탐 판정을 저장했습니다.')
    await screen.findByText(/탐지 검토 · 미검토 0건/)
    expect(fetch.mock.calls.at(-1)?.[0]).toContain('eventType=DETECTION')
    expect(metric('전체 차단')).toBe('4건')
    expect(metric('미검토 차단 이력')).toBe('2건')
    expect(metric('차단율')).toBe('0.57%')
    fireEvent.click(within(screen.getByRole('group', { name: '이력 구분' })).getByRole('button', { name: '차단' }))
    await screen.findByRole('region', { name: '차단 이력' })
    await waitFor(() => expect(screen.getAllByRole('button', { name: '검토' })).toHaveLength(4))
  })

  it('공고 발췌가 없는 이전 탐지 이력에는 대화와 발췌 누락을 구분해서 표시한다', async () => {
    const data = securityFixture()
    data.protection.cheezone = {
      checks: 1, elapsedMs: 35, incomplete: 0, detections: 1, unreviewed: 1,
      verdicts: { CONFIRMED: 0, FALSE_POSITIVE: 0, DEFERRED: 0 },
    }
    mount(url => {
      if (url.endsWith('/context')) return response({ question: '접수 방법', answer: '온라인', answerState: 'GENERATED' })
      if (url.endsWith('/reviews')) return response([])
      if (url.includes('eventType=DETECTION')) return response({ ...data, matching: 1, events: [
        { ...data.events[1], engine: 'CHEEZONE', eventType: 'DETECTION', scoreBps: 9947 },
      ] })
      return response(data)
    })
    fireEvent.click(await screen.findByRole('button', { name: 'CheezOne 탐지' }))
    await screen.findByText('프롬프트 인젝션 의심 · 99.47점')
    fireEvent.click(await screen.findByRole('button', { name: '검토' }))
    await screen.findByText('탐지 당시의 공고 발췌가 남아 있지 않습니다.')
    expect(screen.getByText('접수 방법')).toBeTruthy()
    expect(screen.getByText('온라인')).toBeTruthy()
  })

  it('검사보다 많은 모델 탐지 건수를 거부한다', async () => {
    const data = securityFixture()
    data.protection.cheezone = { checks: 0, elapsedMs: 0, incomplete: 1, detections: 1,
      unreviewed: 1, verdicts: { CONFIRMED: 0, FALSE_POSITIVE: 0, DEFERRED: 0 } }
    mount(() => response(data))
    await screen.findByText(/보안 통계를 불러오지 못했습니다/)
    expect(screen.queryByText('전체 차단')).toBeNull()
  })

  it('잘못된 기간은 요청하지 않고 하루 조회 시 전일 비교를 생략한다', async () => {
    const { fetch } = mount(url => {
      const data = securityFixture()
      if (url.includes('days=1&')) data.daily = [{ date: '2025-12-16', checks: 700, blocked: 4 }]
      return response(data)
    })
    await screen.findByText(/조회 완료/)
    const before = fetch.mock.calls.length
    const apply = screen.getByRole('button', { name: '기간 적용' })
    const start = screen.getByLabelText('시작일 (KST)')
    fireEvent.change(screen.getByLabelText('종료일 (KST)'), { target: { value: '2025-12-16' } })
    fireEvent.change(start, { target: { value: '2025-12-17' } })
    fireEvent.click(apply)
    expect(screen.getByText(/시작일은 종료일보다/)).toBeTruthy()
    fireEvent.change(start, { target: { value: '2025-11-15' } })
    fireEvent.click(apply)
    expect(screen.getByText(/최대 31일/)).toBeTruthy()
    expect(fetch).toHaveBeenCalledTimes(before)
    fireEvent.change(start, { target: { value: '2025-12-16' } })
    fireEvent.click(apply)
    await screen.findByText('12/16 700건')
    expect(screen.queryByText(/전일 대비/)).toBeNull()
  })

  it('서울 시각, 검사 기준 차단율과 일별 막대를 표시하고 기간과 필터를 서버에 전송한다', async () => {
    const { fetch } = mount(url => {
      const data = securityFixture(url.includes('days=30') ? 30 : 7)
      if (url.includes('review=PENDING')) {
        data.events = data.events.slice(0, 2)
        data.matching = 2
      }
      return response(data)
    })
    await screen.findByText(/조회 완료 .*\(한국 시간\)/)
    expect(metric('차단율')).toBe('0.57%')
    expect(metric('보안 검사')).toBe('700건')
    expect(screen.getByRole('button', { name: '보안 검사' })).toBeTruthy()
    const engines = within(screen.getByRole('region', { name: '보안 엔진별 처리 현황' }))
    expect(engines.getByText('공동 검사 200건')).toBeTruthy()
    expect(engines.getAllByText('검사 참여').map(label => label.nextElementSibling?.textContent)).toEqual(['680건', '215건'])
    expect(engines.getByRole('heading', { name: 'NeMo Guardrails' })).toBeTruthy()
    expect(engines.getByText('680건')).toBeTruthy()
    expect(engines.getByRole('heading', { name: 'Presidio' })).toBeTruthy()
    expect(engines.getByText('215건')).toBeTruthy()
    expect(metric('마스킹')).toBe('3건')
    expect(metric('입력 마스킹')).toBe('1건')
    expect(metric('도구 결과 마스킹')).toBe('2건')
    expect(metric('최종 답변 차단')).toBe('1건')
    expect(metric('이름 탐지')).toBe('2건')
    expect(metric('이메일 탐지')).toBe('3건')
    expect(metric('전화번호 탐지')).toBe('2건')
    expect(metric('주민등록번호 탐지')).toBe('0건')
    expect(metric('사업자등록번호 탐지')).toBe('1건')
    expect(screen.getByText(/질문·대화 이력·검색 조건·도구 결과/)).toBeTruthy()
    fireEvent.click(screen.getByText(/탐지 성능 비교 · 합성 문장/))
    expect(screen.getByRole('table', { name: '개인정보 탐지 성능 비교' })).toBeTruthy()
    expect(screen.getByText('최종 답변 · Presidio')).toBeTruthy()
    expect(screen.getByText('공고·신청 자료 · GovBiz 자체 규칙')).toBeTruthy()
    const trend = screen.getByRole('region', { name: '일별 추이' })
    fireEvent.click(within(trend).getByRole('button', { name: /2026-12-12 검사/ }))
    expect(within(trend).getByText(/2026-12-12.*차단 1건/)).toBeTruthy()
    const before = fetch.mock.calls.length
    fireEvent.change(screen.getByLabelText('시작일 (KST)'), { target: { value: '2025-11-17' } })
    fireEvent.change(screen.getByLabelText('종료일 (KST)'), { target: { value: '2025-12-16' } })
    expect(fetch).toHaveBeenCalledTimes(before)
    fireEvent.click(screen.getByRole('button', { name: '기간 적용' }))
    await screen.findByRole('button', { name: /2026-11-17 검사 기록 없음/ })
    fireEvent.change(screen.getByRole('combobox', { name: '검토 상태' }), { target: { value: 'PENDING' } })
    await waitFor(() => expect(screen.getAllByRole('button', { name: '검토' })).toHaveLength(2))
    expect(fetch.mock.calls.at(-1)?.[0]).toContain('days=30&page=1&end=2025-12-16&review=PENDING')
    expect(metric('전체 차단')).toBe('4건')
    expect(screen.getByRole('link', { name: /실행 추적/ }).getAttribute('href')).toBe('/ops/traces/' + 'a'.repeat(32))
  })

  it('검토 전에 이력을 읽고 오탐과 버전만 저장한 뒤 통계를 새로 읽는다', async () => {
    const data = securityFixture()
    const { fetch } = mount((url, options) => {
      if (options.method === 'POST') {
        data.events[0].version = 1
        data.events[0].verdict = 'FALSE_POSITIVE'
        data.unreviewed--
        data.verdicts.FALSE_POSITIVE++
        return new Response(null, { status: 204 })
      }
      if (url.endsWith('/14/context')) return response({
        question: '문의 방법을 알려 주세요.', answer: '문의처는 [전화번호]입니다.', answerState: 'BLOCKED',
      })
      return response(url.endsWith('/14/reviews') ? [] : data)
    })
    const open = (await screen.findAllByRole('button', { name: '검토' }))[0]
    expect(fetch.mock.calls.some(([url]) => url.endsWith('/context'))).toBe(false)
    fireEvent.click(open)
    await screen.findByText('문의 방법을 알려 주세요.')
    expect(screen.getByText('문의처는 [전화번호]입니다.')).toBeTruthy()
    expect(screen.getByText('전달 전 차단')).toBeTruthy()
    fireEvent.change(await screen.findByRole('combobox', { name: '검토 결과' }), { target: { value: 'FALSE_POSITIVE' } })
    fireEvent.click(screen.getByRole('button', { name: '검토 저장' }))
    await screen.findByText(/오탐.*저장했습니다/)
    await waitFor(() => expect(metric('미검토 차단 이력')).toBe('1건'))
    expect(metric('전체 차단')).toBe('4건')
    const saved = fetch.mock.calls.find(([, options]) => options.method === 'POST')!
    expect(saved[0]).toContain('/api/v1/admin/ai-security/events/14/reviews')
    expect(JSON.parse(String(saved[1].body))).toEqual({ expectedVersion: 0, verdict: 'FALSE_POSITIVE' })
  })

  it('입력 차단과 발췌가 없는 과거 기록을 구분하고 행을 닫으면 발췌를 제거한다', async () => {
    const data = securityFixture()
    data.events[0].stage = 'INPUT'
    mount(url => {
      if (url.endsWith('/reviews')) return response([])
      if (url.endsWith('/14/context')) return response({
        question: '사업 번호 [사업자등록번호]로 신청할 수 있나요?', answer: null, answerState: 'NOT_GENERATED',
      })
      if (url.endsWith('/13/context')) return response({ answerState: null, answer: null, question: null })
      return response(data)
    })
    fireEvent.click((await screen.findAllByRole('button', { name: '검토' }))[0])
    await screen.findByText('답변을 생성하기 전에 차단했습니다.')
    expect(screen.getByText(/사업 번호/)).toBeTruthy()
    fireEvent.click(screen.getAllByRole('button', { name: '검토' })[0])
    await screen.findByText(/이 기록에는 질문·답변 발췌가 없습니다/)
    expect(screen.queryByText(/사업 번호/)).toBeNull()
  })

  it('발췌 조회 실패는 기록 없음과 구분하고 해당 건만 다시 조회한다', async () => {
    let attempts = 0
    mount(url => {
      if (url.endsWith('/reviews')) return response([])
      if (url.endsWith('/context')) return ++attempts === 1 ? new Response(null, { status: 503 })
        : response({ answerState: 'BLOCKED', question: '담당자가 있나요?', answer: '[이메일]' })
      return response(securityFixture())
    })
    fireEvent.click((await screen.findAllByRole('button', { name: '검토' }))[0])
    fireEvent.click(await screen.findByText('다시 불러오기'))
    await screen.findByText('담당자가 있나요?')
    expect(attempts).toBe(2)
  })

  it('동시에 검토한 경우 덮어쓰지 않고 최신 이력을 다시 요청한다', async () => {
    const { fetch } = mount((url, options) => {
      if (options.method === 'POST') return new Response(null, { status: 409 })
      if (url.endsWith('/context')) return response({ answerState: null, answer: null, question: null })
      return response(url.endsWith('/12/reviews')
        ? [{ version: 1, reviewerId: '26', verdict: 'DEFERRED', reviewedAt: '2026-12-12T13:00:00+09:00' }]
        : securityFixture())
    })
    fireEvent.click((await screen.findAllByRole('button', { name: '검토' }))[2])
    await screen.findByText(/관리자 #26/)
    fireEvent.change(screen.getByRole('combobox', { name: '검토 결과' }), { target: { value: 'CONFIRMED' } })
    fireEvent.click(screen.getByRole('button', { name: '검토 저장' }))
    expect((await screen.findByRole('alert')).textContent).toContain('다른 관리자가 먼저')
    fireEvent.click(screen.getByRole('button', { name: '최신 이력 조회' }))
    await waitFor(() => expect(fetch.mock.calls.at(-1)?.[0]).toContain('/overview?'))
    expect(fetch.mock.calls.filter(([, options]) => options.method === 'POST')).toHaveLength(1)
  })

  it('기록이 없으면 차단율을 계산하지 않고 검사 기록 없음으로 안내한다', async () => {
    const data = securityFixture()
    for (const item of [...data.daily, ...Object.values(data.stages), ...Object.values(data.features)]) {
      item.checks = item.blocked = 0
    }
    data.reasons = { INSTRUCTION: 0, PERSONAL: 0, CREDENTIAL: 0, POLICY: 0 }
    data.protection = { nemoChecks: 0, presidioChecks: 0, jointChecks: 0, masked: 0, blocks: { NEMO: 0, PRESIDIO: 0, GOVBIZ: 0 } }
    data.verdicts = { CONFIRMED: 0, DEFERRED: 0, FALSE_POSITIVE: 0 }
    mount(() => response({ ...data, unreviewed: 0, lastReceivedAt: null, matching: 0, events: [] }))
    await screen.findByText(/선택한 기간에 수집된 검사 기록이 없습니다/)
    expect(metric('차단율')).toBe('—')
    expect(screen.getByText('공동 검사 0건')).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it.each([null, undefined])('공동 검사 수가 %s이면 0건으로 추정하지 않고 다른 통계를 유지한다', async jointChecks => {
    const data = securityFixture()
    data.protection.jointChecks = jointChecks
    mount(() => response(data))
    await screen.findByText('공동 검사 집계 불가')
    expect(metric('보안 검사')).toBe('700건')
    expect(metric('차단율')).toBe('0.57%')
  })

  it.each([194, 216])('참여 수와 양립할 수 없는 공동 검사 %i건을 거부한다', async jointChecks => {
    const data = securityFixture()
    data.protection.jointChecks = jointChecks
    mount(() => response(data))
    await screen.findByText(/보안 통계를 불러오지 못했습니다/)
    expect(screen.queryByText('보안 검사')).toBeNull()
  })

  it('최근 차단이 늘어난 경우 집계 근거를 표시하고 불일치하는 집계를 거부한다', async () => {
    const data = securityFixture()
    data.daily[6].blocked += 3
    data.stages.OUTPUT.blocked += 3
    data.features.GOV_AGENT.blocked += 3
    data.reasons.PERSONAL += 3
    data.protection.blocks.PRESIDIO += 3
    data.unreviewed += 3
    mount(() => response(data))
    await screen.findByText('차단 증가')
    data.unreviewed--
    fireEvent.click(screen.getByRole('button', { name: '새로고침' }))
    await screen.findByText(/보안 통계를 불러오지 못했습니다/)
    expect(screen.queryByText('전체 차단')).toBeNull()
  })

  it('이전 서버가 보내지 않은 유형은 0건과 구별한다', async () => {
    const data = securityFixture()
    data.protection.privacy = { inputMasked: 1, person: 2, address: 1, bankAccount: 0 }
    mount(() => response(data))
    await screen.findByText(/조회 완료/)
    expect(metric('이메일 탐지')).toBe('미집계')
    expect(metric('계좌번호 탐지')).toBe('0건')
  })

  it('단일 유형의 탐지 수가 Presidio 검사 수보다 많으면 거부한다', async () => {
    const data = securityFixture()
    data.protection.privacy!.email = data.protection.presidioChecks + 1
    mount(() => response(data))
    await screen.findByText(/보안 통계를 불러오지 못했습니다/)
  })

  it('마스킹 집계가 정상 처리한 도구 결과 수를 넘으면 표시하지 않는다', async () => {
    const data = securityFixture()
    data.protection.masked = data.stages.TOOL.checks + 2
    mount(() => response(data))
    await screen.findByText(/보안 통계를 불러오지 못했습니다/)
    expect(screen.queryByText('마스킹')).toBeNull()
  })

  it('권한 오류를 관리자 세션에 전달한다', async () => {
    const { expired } = mount(() => new Response(null, { status: 403 }))
    await waitFor(() => expect(expired).toHaveBeenCalledTimes(1))
  })

  it('페이지를 넘긴 뒤 단계 필터를 바꾸면 첫 페이지에서 조회한다', async () => {
    const { fetch } = mount(url => {
      const data = securityFixture()
      const page = url.includes('page=2') ? 2 : 1
      const filtered = url.includes('stage=OUTPUT')
      return response({ ...data, page, pageSize: 2, matching: filtered ? 1 : 4,
        events: filtered ? data.events.slice(0, 1) : data.events.slice((page - 1) * 2, page * 2) })
    })
    fireEvent.click(await screen.findByRole('button', { name: '다음' }))
    await screen.findByText('2026-12-12 12:32:10')
    expect(fetch.mock.calls.at(-1)?.[0]).toContain('page=2')
    fireEvent.change(screen.getByRole('combobox', { name: '단계' }), { target: { value: 'OUTPUT' } })
    await screen.findByText('2026-12-16 15:20:00')
    const params = new URL(fetch.mock.calls.at(-1)![0], 'http://localhost').searchParams
    expect(params.get('page')).toBe('1')
    expect(params.get('stage')).toBe('OUTPUT')
    expect(screen.queryByRole('button', { name: '다음' })).toBeNull()
  })
})
