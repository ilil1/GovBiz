import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import {
  getSecurityReviews, saveSecurityReview, SecurityApiError,
  type SecurityEvent, type SecurityFilters, type SecurityOverview, type SecurityReview, type SecurityVerdict,
} from '../../../data/api/aiSecurityApi'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { engineNames, featureNames, number, reasonNames, reviewNames, seoulTime, stageNames, verdictNames } from './aiSecurityLabels'

type ReviewProps = {
  onExpired: () => void
  onReload: (message: string) => void
  saving: boolean
  setSaving: (value: boolean) => void
}

const fields = [
  ['feature', '기능', featureNames], ['stage', '단계', stageNames],
  ['reason', '사유', reasonNames], ['review', '검토 상태', reviewNames],
] as const

export function AiSecurityEvents({ data, filters, onFilter, onPage, saved, ...props }: ReviewProps & {
  data: SecurityOverview
  saved: string
  filters: SecurityFilters
  onFilter: (filters: SecurityFilters) => void
  onPage: (page: number) => void
}) {
  const [selected, setSelected] = useState<string>()
  const pages = Math.ceil(data.matching / data.pageSize)
  const filtered = Object.values(filters).some(Boolean)
  return <section className={styles.card + ' sec-events'} aria-label="차단 이력">
    <div className="sec-row">
      <h2>차단 이력 <span>{number(data.matching)}건</span></h2>
      <p className="sec-note">필터는 이력에만 적용됩니다. 모든 시각은 서울 기준입니다.</p>
    </div>
    <div className="sec-filters">
      {fields.map(([key, title, options]) => <select key={key} aria-label={title} value={filters[key] ?? ''}
        disabled={props.saving} onChange={e => {
          setSelected(undefined)
          onFilter({ ...filters, [key]: e.target.value || undefined })
        }}>
        <option value="">{title} 전체</option>
        {Object.entries(options).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
      </select>)}
      {filtered && <button className="sec-link" disabled={props.saving}
        onClick={() => { setSelected(undefined); onFilter({}) }}>필터 초기화</button>}
    </div>
    {saved && <p className="sec-saved" role="status">{saved}</p>}
    {!data.events.length ? <p className="sec-empty">{filtered
      ? '조건에 맞는 차단 이력이 없습니다.' : '조회 기간에 기록된 차단 이력이 없습니다.'}</p>
      : <ul className="sec-list">
        {data.events.map(event => {
          const expanded = selected === event.id
          return <li key={event.id}>
            <div className="sec-event">
              <div><time dateTime={event.occurredAt}>{seoulTime(event.occurredAt)}</time>
                <strong>{featureNames[event.feature]}</strong></div>
              <div><span className="sec-note">{stageNames[event.stage]} · {engineNames[event.engine]}</span>
                <strong>{reasonNames[event.reason]}</strong></div>
              {event.traceId
                ? <Link className="sec-link" to={'/ops/traces/' + event.traceId} title={event.traceId}>실행 추적 ↗</Link>
                : <span className="sec-note">추적 ID 없음</span>}
              <span className="sec-verdict" data-state={event.verdict}>{reviewNames[event.verdict ?? 'PENDING']}</span>
              <button className={styles.secondaryButton} disabled={props.saving} aria-expanded={expanded}
                onClick={() => setSelected(expanded ? undefined : event.id)}>{expanded ? '닫기' : '검토'}</button>
            </div>
            {expanded && <ReviewPanel key={event.version} event={event} {...props}
              onReload={message => { setSelected(undefined); props.onReload(message) }} />}
          </li>
        })}
      </ul>}
    {pages > 1 && <div className="flex items-center justify-center gap-4 text-sm">
      <button className={styles.secondaryButton} disabled={props.saving || data.page === 1}
        onClick={() => { setSelected(undefined); onPage(data.page - 1) }}>이전</button>
      {data.page} / {pages}
      <button className={styles.secondaryButton} disabled={props.saving || data.page === pages}
        onClick={() => { setSelected(undefined); onPage(data.page + 1) }}>다음</button>
    </div>}
  </section>
}

function ReviewPanel({ event, onExpired, saving, setSaving, onReload }: ReviewProps & { event: SecurityEvent }) {
  const [history, setHistory] = useState<SecurityReview[]>()
  const [verdict, setVerdict] = useState<SecurityVerdict | ''>(event.verdict ?? '')
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    void getSecurityReviews(event.id, signal, onExpired).then(rows => {
      if (signal.aborted) return
      if ((rows[0]?.version ?? 0) !== event.version) {
        setError('검토 상태가 변경되었습니다. 최신 이력을 확인해 주세요.')
      } else setHistory(rows)
    }).catch(() => { if (!signal.aborted) setError('검토 이력을 불러오지 못했습니다.') })
    return () => controller.abort()
  }, [event.id, event.version, onExpired])

  async function save() {
    if (!verdict || saving || !history || error) return
    setSaving(true)
    try {
      await saveSecurityReview(event, verdict, onExpired)
      onReload(verdictNames[verdict] + ' 판정을 저장했습니다.')
    } catch (err) {
      setError(err instanceof SecurityApiError && err.status === 409
        ? '다른 관리자가 먼저 검토했습니다. 최신 이력을 확인해 주세요.'
        : '저장 여부를 확인할 수 없습니다. 최신 이력을 확인해 주세요.')
    } finally {
      setSaving(false)
    }
  }

  return <div className="sec-review">
    <strong>검토 이력</strong>
    <p className="sec-note">추적 ID　{event.traceId || '없음'} · 질문과 답변 원문은 보안 이력에 저장하지 않습니다.</p>
    {history?.length === 0 && <p className="sec-note">아직 검토한 관리자가 없습니다.</p>}
    {history?.map(row => <p className="sec-row" key={row.version}>
      <span>{verdictNames[row.verdict]} · 관리자 #{row.reviewerId}</span>
      <time dateTime={row.reviewedAt}>{seoulTime(row.reviewedAt)}</time>
    </p>)}
    {error ? <div role="alert" className="sec-row">{error}
      <button className={styles.secondaryButton} onClick={() => onReload('')}>최신 이력 조회</button></div>
      : !history ? <p role="status">검토 이력을 불러오는 중입니다.</p>
      : <>
        <div className="sec-row">
          <label>검토 결과　<select aria-label="검토 결과" value={verdict} disabled={saving}
            onChange={e => setVerdict(e.target.value as SecurityVerdict)}>
            <option value="">선택해 주세요</option>
            {Object.entries(verdictNames).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
          </select></label>
          <button className={styles.primaryButton} disabled={saving || !verdict || event.verdict === verdict}
            onClick={() => void save()}>{saving ? '저장 중' : '검토 저장'}</button>
        </div>
        <p className="sec-note">근거가 부족하면 판단 보류를 선택하세요. 오탐으로 검토해도 차단 건수와 이전 판단은 유지됩니다.</p>
      </>}
  </div>
}
