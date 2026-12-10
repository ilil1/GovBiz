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
  const allResponses = section === 'requests' && params.get('view') === 'responses'
  const [days, setDays] = useState(section === 'jobs' ? '1' : '7')
  const [asOf, setAsOf] = useState(() => new Date())
  const refreshRevision = 0
  useEffect(() => { setDays(section === 'jobs' ? '1' : '7'); setAsOf(new Date()) }, [section])

  return <>
    <WorkspacePageHeader title={serverErrorsOnly ? '서버 오류 응답' : allResponses ? '요청 응답 현황' : detailTitles[section]} parent={{ to: overviewPath, label: '실사용 모니터링' }} />
    <div className={styles.content}>
      {modeBanner}
      {section !== 'requests' && section !== 'jobs' && section !== 'models' && <div className="flex justify-end">
        <Link to={overviewPath} className={styles.secondaryButton}>전체 현황으로 돌아가기</Link>
      </div>}
      {section === 'requests' && (serverErrorsOnly || allResponses ? <ServerErrorPanel onExpired={onExpired} days={days} asOf={asOf} revision={refreshRevision} detailPage showAllResponses={allResponses} /> : <RequestMetricsPanel onExpired={onExpired} detailPage sharedDays={days} sharedAsOf={asOf} sharedRevision={refreshRevision} traceMetrics={(features, dates, applyDates, filterTarget, requestStatus, reportTraceErrors) => <TraceMetricsPanel onExpired={onExpired} embedded requestFeatures={features} requestStatus={requestStatus} initialDateRange={dates} onDateRangeChange={applyDates} filterTarget={filterTarget} onErrorSummary={reportTraceErrors} />} />)}
      {section === 'requests' && !serverErrorsOnly && !allResponses && <>
        <TraceCoveragePanel onExpired={onExpired} showExampleNotice={false} />
        {!isExample && <p className="m-0 text-sm leading-6 text-ink-muted">특정 실행의 처리 단계나 오류는 <Link to="/ops/traces" className="font-semibold text-brand-primary underline underline-offset-4">AI 실행 추적</Link>에서 확인하세요.</p>}
      </>}
      {section === 'jobs' && <JobMetricsPanel onExpired={onExpired} detailPage headerActions={<Link to={overviewPath} className={styles.secondaryButton}>전체 현황으로 돌아가기</Link>} />}
      {section === 'models' && <ModelTraceMetricsPanel onExpired={onExpired} detailPage headerActions={<Link to={overviewPath} className={styles.secondaryButton}>전체 현황으로 돌아가기</Link>} />}
      {section === 'traces' && <><TraceMetricsPanel onExpired={onExpired} /><TraceCoveragePanel onExpired={onExpired} /></>}
      {section === 'traces' && !isExample && <p className="m-0 text-sm leading-6 text-ink-muted">특정 실행의 처리 단계나 오류는 <Link to="/ops/traces" className="font-semibold text-brand-primary underline underline-offset-4">AI 실행 추적</Link>에서 확인하세요.</p>}
    </div>
  </>
}
