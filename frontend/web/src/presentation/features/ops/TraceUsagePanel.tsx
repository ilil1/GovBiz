import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { useTraceUsage, type Totals } from './useTraceUsage'

function estimate(data: Totals) {
  if (!data.calls) return '연결된 앱 사용량 기록이 없습니다. 0원이나 모델 미호출을 의미하지 않습니다.'
  if (data.unpricedCalls >= data.calls) return '비용 미확정'
  return `${data.unpricedCalls || data.incompleteUsageCalls ? '확인된 호출의 ' : ''}추정 비용 $${data.estimatedUsd}`
}

export function TraceCost({ traceId, usage }: { traceId: string; usage: ReturnType<typeof useTraceUsage> }) {
  const { data, loading, error } = usage.results[traceId] ?? {}
  return <>
    {data && <span className="block">{estimate(data)}</span>}
    {error && <span role="alert">비용 조회 실패</span>}
    <button type="button" className="text-brand-primary underline" disabled={loading} onClick={() => usage.load(traceId)}>
      {loading ? '조회 중…' : data || error ? '다시 조회' : '앱 비용 조회'}
    </button>
  </>
}

export function TraceUsagePanel({ traceId, onExpired }: { traceId: string; onExpired: () => void }) {
  const usage = useTraceUsage(onExpired, traceId)
  const { data, error, loading } = usage.results[traceId] ?? {}
  return <section className={styles.card} aria-label="연결된 앱 사용량">
    <h2 className={styles.cardTitle}>연결된 앱 사용량</h2>
    <p className="text-sm text-ink-muted">동일한 추적 ID에 연결된 모든 호출을 앱 가격표로 계산합니다. Langfuse 기록 비용이나 실제 청구액과는 다를 수 있습니다.</p>
    <button className={styles.secondaryButton} disabled={loading} onClick={() => usage.load(traceId)}>{loading ? '조회 중…' : '앱 사용량 조회'}</button>
    {error && <p role="alert">앱 사용량을 조회하지 못했습니다. 추적 상세는 계속 확인할 수 있습니다.</p>}
    {data && (data.calls === 0 ? <p>{estimate(data)}</p> : <>
      <p>모델 호출 {data.calls.toLocaleString('ko-KR')}건 · 입력 {data.inputTokens.toLocaleString('ko-KR')}토큰 · 출력 {data.outputTokens.toLocaleString('ko-KR')}토큰</p>
      {data.unpricedCalls < data.calls && <p>{estimate(data)}</p>}
      {(data.unpricedCalls > 0 || data.incompleteUsageCalls > 0) && <div role="status" className="text-sm font-semibold text-warning">
        {data.unpricedCalls > 0 && <p>모델 호출 {data.unpricedCalls.toLocaleString('ko-KR')}건의 비용을 계산하지 못했습니다.</p>}
        {data.incompleteUsageCalls > 0 && <p>모델 호출 {data.incompleteUsageCalls.toLocaleString('ko-KR')}건의 캐시 쓰기 토큰 정보가 누락됐습니다.</p>}
      </div>}
    </>)}
  </section>
}
