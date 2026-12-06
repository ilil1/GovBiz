// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { MonitoringDemoProvider } from './MonitoringDemoContext'
import { MonitoringDetailPage } from './MonitoringDetailPage'

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('실사용 모니터링 상세 페이지', () => {
  it.each([
    ['requests', '요청 통계', 'AI 기능 HTTP 요청 집계'],
    ['jobs', '완료된 작업과 정상 응답', '작업 종류별 결과'],
    ['models', '모델 실행', '수집된 모델 실행 요약'],
    ['traces', '추적 수집과 연결', '기능별 추적 번호 기록 표'],
  ] as const)('예시 %s 상세는 해당 집계만 열고 예시 상태로 돌아간다', async (section, title, label) => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDemoProvider enabled><MonitoringDetailPage section={section} onExpired={vi.fn()} modeBanner={<p>예시 화면을 보고 있습니다</p>} /></MonitoringDemoProvider></MemoryRouter>)
    expect(screen.getByRole('heading', { level: 1, name: title })).toBeTruthy()
    expect(screen.getByText('예시 화면을 보고 있습니다')).toBeTruthy()
    expect(screen.getByRole('link', { name: '실사용 모니터링으로 돌아가기', hidden: true }).getAttribute('href')).toBe('/ops/usage?example=1')
    if (section !== 'requests') expect(screen.getByRole('link', { name: '전체 현황으로 돌아가기' }).getAttribute('href')).toBe('/ops/usage?example=1')
    expect(await screen.findByLabelText(label)).toBeTruthy()
    if (section === 'jobs') {
      const jobs = within(screen.getByRole('region', { name: '작업 결과' }))
      expect(jobs.getByRole('link', { name: '전체 현황으로 돌아가기' }).getAttribute('href')).toBe('/ops/usage?example=1')
      expect(jobs.getByLabelText('조회 기간 (UTC)')).toBeTruthy()
      expect(jobs.getByRole('button', { name: '새로고침' })).toBeTruthy()
      expect(await screen.findByRole('heading', { name: '신청 문서 만들기' })).toBeTruthy()
      expect(await screen.findByRole('heading', { name: '공고 검색' })).toBeTruthy()
      expect(screen.queryByText('저장 작업 요약')).toBeNull()
      expect(screen.getByText('기능별 완료와 정상 응답 보기').closest('details')?.open).toBe(true)
      expect(screen.getByLabelText('조회 기간 (UTC)')).toHaveProperty('value', '1')
      expect(screen.queryByRole('region', { name: 'AI 기능 HTTP 요청 집계' })).toBeNull()
    }
    if (section === 'requests') {
      expect(screen.queryByRole('region', { name: '작업 결과' })).toBeNull()
      expect(screen.getByLabelText('조회 기간 (UTC)')).toHaveProperty('value', '7')
      expect((await screen.findByText('기능별 요청과 응답 시간 보기')).closest('details')?.open).toBe(true)
      expect(await screen.findByRole('region', { name: '날짜별 요청 추세' })).toBeTruthy()
    }
    if (section === 'models') {
      expect(screen.getByText('기간과 실행 환경 바꾸기').closest('details')?.open).toBe(true)
      expect(screen.getByText('기능과 모델별 자세히 보기').closest('details')?.open).toBe(true)
    }
    expect(fetch).not.toHaveBeenCalled()
    if (section === 'traces' || section === 'requests') expect(screen.queryByRole('link', { name: 'AI 실행 추적' })).toBeNull()
  })

  it('요청 통계는 상단에서 전체 현황으로 돌아간다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 503 })))
    render(<MemoryRouter><MonitoringDetailPage section="requests" onExpired={vi.fn()} /></MemoryRouter>)
    expect(screen.getByRole('link', { name: '실사용 모니터링' }).getAttribute('href')).toBe('/ops/usage')
    expect(screen.getByRole('link', { name: '실사용 모니터링으로 돌아가기', hidden: true }).getAttribute('href')).toBe('/ops/usage')
    expect(screen.queryByRole('link', { name: '전체 현황으로 돌아가기' })).toBeNull()
    expect(screen.queryByText(/이 화면은 기록된 HTTP 요청을 집계합니다/)).toBeNull()
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2))
  })

  it.each(['requests', 'jobs'] as const)('%s 주소에서 해당 상세의 기간과 새로고침을 적용한다', async (section) => {
    const fetch = vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      const from = url.searchParams.get('from'); const to = url.searchParams.get('to')
      const body = url.pathname.endsWith('/jobs')
        ? { from, to, scope: 'stored-ai-jobs', features: [] }
        : url.pathname.endsWith('/daily')
          ? { from, to, scope: 'core-http-requests', days: [] }
          : { from, to, scope: 'core-http-requests', features: [{ feature: 'AI_SEARCH', total: 5, success: 3, accepted: 2, clientErrors: 0, serverErrors: 0, other: 0, latencySamples: 5, p50UpperMs: 100, p95UpperMs: 200 }] }
      return new Response(JSON.stringify(body), { status: 200 })
    })
    vi.stubGlobal('fetch', fetch)
    render(<MemoryRouter><MonitoringDetailPage section={section} onExpired={vi.fn()} /></MemoryRouter>)
    expect(screen.getByRole('heading', { level: 1, name: section === 'requests' ? '요청 통계' : '완료된 작업과 정상 응답' })).toBeTruthy()
    if (section === 'requests') {
      await screen.findByRole('region', { name: '날짜별 요청 추세' })
      expect(screen.queryByRole('region', { name: '작업 결과' })).toBeNull()
      expect(fetch.mock.calls.every(([input]) => !new URL(input, 'http://localhost').pathname.endsWith('/jobs'))).toBe(true)
    } else {
      await waitFor(() => expect(screen.getByRole('group', { name: '작업 종류별 결과' }).textContent).toContain('3건 정상 응답'))
      expect(screen.getByRole('group', { name: '작업 종류별 결과' }).textContent).toContain('접수 2건')
      expect(screen.queryByRole('region', { name: 'AI 기능 HTTP 요청 집계' })).toBeNull()
      expect(fetch.mock.calls.every(([input]) => !new URL(input, 'http://localhost').pathname.endsWith('/daily'))).toBe(true)
    }
    fireEvent.change(screen.getByLabelText('조회 기간 (UTC)'), { target: { value: section === 'jobs' ? '30' : '1' } })
    await waitFor(() => {
      const urls = fetch.mock.calls.map(([input]) => new URL(input, 'http://localhost'))
      const today = new Date().toISOString().slice(0, 10)
      const expectedPath = section === 'requests' ? '/daily' : '/jobs'
      const expectedFrom = section === 'jobs' ? new Date(Date.parse(`${today}T00:00:00Z`) - 29 * 86_400_000).toISOString().slice(0, 10) : today
      expect(urls.some((url) => url.pathname.endsWith(expectedPath) && url.searchParams.get('from') === expectedFrom && url.searchParams.get('to') === today)).toBe(true)
      expect(urls.some((url) => url.pathname.endsWith('/ai-request-metrics') && url.searchParams.get('from') === expectedFrom && url.searchParams.get('to') === today)).toBe(true)
    })
    const before = fetch.mock.calls.length
    const jobsDetail = section === 'jobs' ? screen.getByText('기능별 완료와 정상 응답 보기').closest('details')! : null
    if (jobsDetail) {
      fireEvent.click(screen.getByText('기능별 완료와 정상 응답 보기'))
      expect(jobsDetail.open).toBe(false)
    }
    fireEvent.click(screen.getByRole('button', { name: '새로고침' }))
    await waitFor(() => expect(fetch.mock.calls.length).toBeGreaterThanOrEqual(before + 2))
    if (jobsDetail) expect(jobsDetail.open).toBe(false)
  })

  it('실제 추적 상세는 실제 목록과 현황으로만 이동한다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 503 })))
    render(<MemoryRouter><MonitoringDetailPage section="traces" onExpired={vi.fn()} /></MemoryRouter>)
    expect(screen.getByRole('link', { name: '전체 현황으로 돌아가기' }).getAttribute('href')).toBe('/ops/usage')
    expect(screen.getByRole('link', { name: 'AI 실행 추적' }).getAttribute('href')).toBe('/ops/traces')
    expect(await screen.findAllByRole('alert')).toHaveLength(2)
  })

  it('상세 조회의 세션 만료를 상위로 전달한다', async () => {
    const onExpired = vi.fn()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 401 })))
    render(<MemoryRouter><MonitoringDetailPage section="models" onExpired={onExpired} /></MemoryRouter>)
    await waitFor(() => expect(onExpired).toHaveBeenCalledTimes(1))
  })
})
