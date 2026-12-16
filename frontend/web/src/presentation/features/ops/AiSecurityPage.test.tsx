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
  it('서울 시각, 검사 기준 차단율과 일별 막대를 표시하고 기간과 필터를 서버에 전송한다', async () => {
    const { fetch } = mount(url => {
      const data = securityFixture(url.includes('days=30') ? 30 : 7)
      if (url.includes('review=PENDING')) {
        data.events = data.events.slice(0, 2)
        data.matching = 2
      }
      return response(data)
    })
    await screen.findByText(/마지막 수집 2026-12-16 16:10:01 KST/)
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
    expect(screen.getByText('최종 답변 · Presidio')).toBeTruthy()
    expect(screen.getByText('공고·신청 자료 · GovBiz 자체 규칙')).toBeTruthy()
    const trend = screen.getByRole('region', { name: '일별 추이' })
    fireEvent.click(within(trend).getByRole('button', { name: /2026-12-12 검사/ }))
    expect(within(trend).getByText(/2026-12-12.*차단 1건/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '30일' }))
    await screen.findByRole('button', { name: /2026-11-17 검사 기록 없음/ })
    fireEvent.change(screen.getByRole('combobox', { name: '검토 상태' }), { target: { value: 'PENDING' } })
    await waitFor(() => expect(screen.getAllByRole('button', { name: '검토' })).toHaveLength(2))
    expect(fetch.mock.calls.at(-1)?.[0]).toContain('days=30&page=1&review=PENDING')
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
      return response(url.endsWith('/14/reviews') ? [] : data)
    })
    fireEvent.click((await screen.findAllByRole('button', { name: '검토' }))[0])
    fireEvent.change(await screen.findByRole('combobox', { name: '검토 결과' }), { target: { value: 'FALSE_POSITIVE' } })
    fireEvent.click(screen.getByRole('button', { name: '검토 저장' }))
    await screen.findByText(/오탐.*저장했습니다/)
    await waitFor(() => expect(metric('미검토')).toBe('1건'))
    expect(metric('전체 차단')).toBe('4건')
    const saved = fetch.mock.calls.find(([, options]) => options.method === 'POST')!
    expect(saved[0]).toContain('/api/v1/admin/ai-security/events/14/reviews')
    expect(JSON.parse(String(saved[1].body))).toEqual({ expectedVersion: 0, verdict: 'FALSE_POSITIVE' })
  })

  it('동시에 검토한 경우 덮어쓰지 않고 최신 이력을 다시 요청한다', async () => {
    const { fetch } = mount((url, options) => {
      if (options.method === 'POST') return new Response(null, { status: 409 })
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

  it('마스킹 집계가 정상 처리한 도구 결과 수를 넘으면 표시하지 않는다', async () => {
    const data = securityFixture()
    data.protection.masked = data.stages.TOOL.checks + 1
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
    expect(fetch.mock.calls.at(-1)?.[0]).toContain('page=1&stage=OUTPUT')
    expect(screen.queryByRole('button', { name: '다음' })).toBeNull()
  })
})
