import { useEffect, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router'

import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { JobMetricsPanel } from './JobMetricsPanel'
import { ModelTraceMetricsPanel } from './ModelTraceMetricsPanel'
import { useMonitoringDemo } from './MonitoringDemoContext'
import { RequestMetricsPanel } from './RequestMetricsPanel'
import { ServerErrorPanel } from './ServerErrorPanel'
import { TraceCoveragePanel } from './TraceCoveragePanel'
import { TraceMetricsPanel } from './TraceMetricsPanel'

export type MonitoringSection = 'requests' | 'jobs' | 'models' | 'traces'

const detailTitles: Record<MonitoringSection, string> = {
  requests: '요청 통계',
  jobs: '완료된 작업과 정상 응답',
  models: '모델 실행',
  traces: '추적 수집과 연결',
}

/** 각 상세는 기존 집계 API를 사용하고, 선택된 예시 모드를 그대로 따릅니다. */
export function MonitoringDetailPage({ section, onExpired, modeBanner }: { section: MonitoringSection; onExpired: () => void; modeBanner?: ReactNode }) {
  const { isExample } = useMonitoringDemo()
  const overviewPath = isExample ? '/ops/usage?example=1' : '/ops/usage'
  const [params] = useSearchParams()
  const serverErrorsOnly = section === 'requests' && params.get('view') === 'server-errors'
  const [days, setDays] = useState(section === 'jobs' ? '1' : '7')
  const [asOf, setAsOf] = useState(() => new Date())
  const [refreshRevision, setRefreshRevision] = useState(0)
  const hasTimeRange = section === 'requests' || section === 'jobs'
  useEffect(() => { setDays(section === 'jobs' ? '1' : '7'); setAsOf(new Date()) }, [section])
  const timeRangeControls = <div className="flex flex-wrap items-end justify-end gap-2"><label className="grid gap-1 text-xs font-semibold text-ink-muted"><span className={section === 'requests' && !serverErrorsOnly ? 'sr-only' : undefined}>{section === 'requests' && !serverErrorsOnly ? '요청 조회 기간 (UTC)' : '조회 기간 (UTC)'}</span><select value={days} onChange={(event) => { setDays(event.target.value); setAsOf(new Date()) }} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink focus-visible:outline-2 focus-visible:outline-brand-primary"><option value="1">오늘</option><option value="7">최근 7일</option><option value="30">최근 30일</option></select></label><button type="button" className={styles.secondaryButton} onClick={() => { setAsOf(new Date()); setRefreshRevision((value) => value + 1) }}>{section === 'requests' && !serverErrorsOnly ? '요청 새로고침' : '새로고침'}</button></div>

  return <>
    <WorkspacePageHeader title={serverErrorsOnly ? '서버 오류 응답' : detailTitles[section]} parent={{ to: overviewPath, label: '실사용 모니터링' }} />
    <div className={styles.content}>
      {modeBanner}
      {section !== 'requests' && section !== 'jobs' && <div className="flex justify-end">
        <Link to={overviewPath} className={styles.secondaryButton}>전체 현황으로 돌아가기</Link>
      </div>}
      {hasTimeRange && section !== 'jobs' && serverErrorsOnly && timeRangeControls}
      {section === 'requests' && (serverErrorsOnly ? <ServerErrorPanel onExpired={onExpired} days={days} asOf={asOf} revision={refreshRevision} /> : <RequestMetricsPanel onExpired={onExpired} detailPage sharedDays={days} sharedAsOf={asOf} sharedRevision={refreshRevision} headerActions={timeRangeControls} traceMetrics={(features) => <TraceMetricsPanel onExpired={onExpired} embedded requestFeatures={features} />} />)}
      {section === 'requests' && !serverErrorsOnly && <>
        <TraceCoveragePanel onExpired={onExpired} />
        {!isExample && <p className="m-0 text-sm leading-6 text-ink-muted">특정 실행의 처리 단계나 오류는 <Link to="/ops/traces" className="font-semibold text-brand-primary underline underline-offset-4">AI 실행 추적</Link>에서 확인하세요.</p>}
      </>}
      {section === 'jobs' && <JobMetricsPanel onExpired={onExpired} detailPage sharedDays={days} sharedAsOf={asOf} sharedRevision={refreshRevision} headerActions={<div className="flex flex-wrap items-end justify-end gap-3"><Link to={overviewPath} className={styles.secondaryButton}>전체 현황으로 돌아가기</Link>{timeRangeControls}</div>} />}
      {section === 'models' && <ModelTraceMetricsPanel onExpired={onExpired} detailPage />}
      {section === 'traces' && <><TraceMetricsPanel onExpired={onExpired} /><TraceCoveragePanel onExpired={onExpired} /></>}
      {section === 'traces' && !isExample && <p className="m-0 text-sm leading-6 text-ink-muted">특정 실행의 처리 단계나 오류는 <Link to="/ops/traces" className="font-semibold text-brand-primary underline underline-offset-4">AI 실행 추적</Link>에서 확인하세요.</p>}
    </div>
  </>
}
