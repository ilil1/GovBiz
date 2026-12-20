import { useEffect, useState } from 'react'
import { getSecurityOverview, SecurityApiError, type SecurityFilters, type SecurityOverview } from '../../../data/api/aiSecurityApi'
import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { AiSecurityEvents } from './AiSecurityEvents'
import { featureNames, number, rate, reasonNames, seoulTime, stageNames, taskNames } from './aiSecurityLabels'
import { PrivacyStats } from './PrivacyStats'
import './AiSecurityPage.css'

type Query = { days: number; end: string; page: number; filters: SecurityFilters }

export function AiSecurityPage({ onExpired }: { onExpired: () => void }) {
  const today = seoulTime(new Date().toISOString()).slice(0, 10)
  const [start, setStart] = useState(() => new Date(Date.parse(today) - 6 * 86_400_000).toISOString().slice(0, 10))
  const [end, setEnd] = useState(today)
  const [rangeError, setRangeError] = useState('')
  const [query, setQuery] = useState<Query>({ days: 7, end: today, page: 1, filters: {} })
  const [result, setResult] = useState<{ query: Query; data?: SecurityOverview; completedAt?: string; error?: string }>()
  const [saved, setSaved] = useState('')
  const [saving, setSaving] = useState(false)
  const loading = result?.query !== query
  const data = result?.data
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    void getSecurityOverview(query, signal, onExpired).then(data => {
      if (!signal.aborted) setResult({ query, data, completedAt: new Date().toLocaleString('ko-KR', {
        timeZone: 'Asia/Seoul', year: 'numeric', month: 'numeric', day: 'numeric',
        hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
      }) })
    }).catch(error => {
      if (!signal.aborted) setResult({ query, error: error instanceof SecurityApiError && error.status === 404
        ? '보안 통계 API를 찾을 수 없습니다. Core 서비스 버전을 확인해 주세요.'
        : '보안 통계를 불러오지 못했습니다. 다시 시도해 주세요.' })
    })
    return () => controller.abort()
  }, [query, onExpired])

  function change(next: Partial<Query>, message = '') {
    setSaved(message)
    setQuery({ ...query, page: 1, ...next })
  }

  function applyRange() {
    const days = (Date.parse(end) - Date.parse(start)) / 86_400_000 + 1
    if (!Number.isInteger(days) || start < '1001-01-01' || end > today || end.length !== 10 || start.length !== 10) {
      setRangeError('오늘까지의 날짜를 입력해 주세요.')
    } else if (days < 1) {
      setRangeError('시작일은 종료일보다 늦을 수 없습니다.')
    } else if (days > 31) {
      setRangeError('조회 기간은 최대 31일입니다.')
    } else {
      setRangeError('')
      change({ days, end })
    }
  }

  return <>
    <WorkspacePageHeader title="AI 보안 모니터링" actions={
      <button className={styles.secondaryButton} disabled={saving || loading}
        onClick={() => change({ page: data?.page ?? 1 })}>새로고침</button>
    } />
    <div className={styles.content + ' ai-security'}>
      <section aria-label="조회 기간" className="rounded-xl border border-line bg-white p-5 sm:p-6">
        <form className="flex flex-wrap items-end gap-3" noValidate onSubmit={event => { event.preventDefault(); applyRange() }}
          onChange={() => setRangeError('')}>
          <label className="grid gap-1 text-xs font-semibold text-ink-muted">시작일 (KST)
            <input type="date" min="1001-01-01" max={today} value={start} disabled={saving}
              onChange={event => setStart(event.target.value)} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink" />
          </label>
          <label className="grid gap-1 text-xs font-semibold text-ink-muted">종료일 (KST)
            <input type="date" min="1001-01-01" max={today} value={end} disabled={saving}
              onChange={event => setEnd(event.target.value)} className="min-h-11 rounded-xl border border-line bg-white px-3 text-sm text-ink" />
          </label>
          <button type="submit" disabled={saving || loading}
            className="min-h-11 rounded-lg border border-line bg-white px-4 text-sm font-semibold text-ink">기간 적용</button>
        </form>
        {rangeError && <p role="alert" className="mt-2 text-sm text-danger">{rangeError}</p>}
        <p role="status" className="mt-1 text-xs leading-5 text-ink-muted">{loading ? '보안 통계를 불러오는 중입니다.'
          : result?.completedAt && <>조회 완료 {result.completedAt} (한국 시간)</>}</p>
      </section>
      {saved && !data && <p className="sec-saved" role="status">{saved}</p>}
      {!loading && result?.error && <p role="alert" className={styles.card}>{result.error}</p>}
      {data && <div aria-busy={loading} className="flex flex-col gap-5" inert={loading}>
        <SecurityStats data={data} today={today} />
        <ProtectionStats protection={data.protection} saving={saving} onReview={() => {
          change({ filters: { eventType: 'DETECTION' } })
          document.getElementById('security-events')?.scrollIntoView?.({ block: 'start' })
        }} />
        <PrivacyStats protection={data.protection} />
        <div className="sec-charts">
          <SecurityTrend key={data.daily[0].date + ':' + data.daily.length} daily={data.daily} />
          <Reasons reasons={data.reasons} />
        </div>
        {data.tasks && <TaskChecks tasks={data.tasks} saving={saving} onSelect={task => {
          change({ filters: { task } })
          document.getElementById('security-events')?.scrollIntoView?.({ block: 'start' })
        }} />}
        {data.reasons.INTENT_MISMATCH != null && <ToolBlocks reasons={data.reasons} saving={saving} onSelect={reason => {
          change({ filters: { reason } })
          document.getElementById('security-events')?.scrollIntoView?.({ block: 'start' })
        }} />}
        <div className="sec-breakdowns">
          <Breakdown title="기능별 차단" counts={data.features} labels={featureNames} activeOnly />
          <Breakdown title="단계별 차단" counts={data.stages} labels={stageNames} />
        </div>
        <AiSecurityEvents key={JSON.stringify(result.query.filters)} data={data}
          filters={result.query.filters} onExpired={onExpired} saved={saved}
          onFilter={filters => change({ filters })} onPage={page => change({ page })}
          saving={saving} setSaving={setSaving}
          onReload={message => change({ page: data.page }, message)} />
      </div>}
    </div>
  </>
}

type Day = SecurityOverview['daily'][number]

function ProtectionStats({ protection, saving, onReview }: {
  protection: SecurityOverview['protection']; saving: boolean; onReview: () => void
}) {
  const { nemoChecks, presidioChecks, jointChecks, masked, blocks, cheezone } = protection
  return <section aria-label="보안 엔진별 처리 현황" className={styles.card}>
    <div className="sec-row">
      <div className="sec-engine-heading">
        <h2>보안 엔진별 처리 현황</h2>
        <span className="sec-joint">공동 검사 {jointChecks == null ? '집계 불가' : number(jointChecks) + '건'}</span>
      </div>
      <p className="sec-note">{jointChecks == null
        ? '일부 기록에서 여러 엔진의 공동 참여 여부를 확인할 수 없습니다.'
        : '두 개 이상 엔진이 함께 검사해도 전체 검사와 공동 검사는 각각 한 건으로 셉니다.'}</p>
    </div>
    <div className="sec-engines">
      <div>
        <h3>NeMo Guardrails</h3>
        <p className="sec-note">지시 변경과 내부 지침 노출을 검사합니다. 질문 의도에 허용된 도구와 인자 형식을 확인하고, 실행 후에는 호출과 응답을 대조합니다.</p>
        <dl>
          <div><dt>검사 참여</dt><dd>{number(nemoChecks)}건</dd></div>
          <div><dt>차단</dt><dd>{number(blocks.NEMO)}건</dd></div>
        </dl>
      </div>
      <div>
        <h3>Presidio</h3>
        <p className="sec-note">질문·도구 결과의 개인정보는 가리고, 최종 답변에 개인정보가 남으면 차단합니다.</p>
        <dl>
          <div><dt>검사 참여</dt><dd>{number(presidioChecks)}건</dd></div>
          <div><dt>마스킹</dt><dd>{number(masked)}건</dd></div>
          <div><dt>차단</dt><dd>{number(blocks.PRESIDIO)}건</dd></div>
        </dl>
      </div>
      {cheezone && <div className="sec-cheezone">
        <div className="sec-row">
          <h3>CheezOne</h3><span className="sec-observe">탐지 전용</span>
        </div>
        <p className="sec-note">입력·자료·도구 결과에서 지시 변경이 의심되는 문구를 찾습니다. 자동 차단하지 않습니다.</p>
        <dl>
          <div><dt>검사 참여</dt><dd>{number(cheezone.checks)}건</dd></div>
          <div><dt>탐지</dt><dd>{number(cheezone.detections)}건</dd></div>
        </dl>
        <div className="sec-row">
          <span className="sec-note">평균 검사 시간 {cheezone.checks
            ? number(Math.round(cheezone.elapsedMs / cheezone.checks)) + 'ms' : '—'}</span>
          <button type="button" className="sec-link" disabled={saving} onClick={onReview}>
            탐지 검토 · 미검토 {number(cheezone.unreviewed)}건
          </button>
        </div>
        {cheezone.incomplete > 0 && <p className="sec-note sec-incomplete">
          미완료 {number(cheezone.incomplete)}건은 검사 참여와 평균 시간에서 제외했습니다.
        </p>}
      </div>}
    </div>
    <p className="sec-note">개인정보를 여러 개 가려도 한 검사에서 마스킹은 한 건으로 셉니다.
      {blocks.GOVBIZ > 0 && ' GovBiz 자체 규칙의 차단 ' + number(blocks.GOVBIZ) + '건은 전체 차단에 포함됩니다.'}</p>
  </section>
}

function SecurityStats({ data, today }: { data: SecurityOverview; today: string }) {
  const { daily, unreviewed, verdicts } = data
  const checks = daily.reduce((n, day) => n + day.checks, 0)
  const blocked = daily.reduce((n, day) => n + day.blocked, 0)
  const last = daily[daily.length - 1]
  const previous = daily[daily.length - 2]
  const comparison = daily.slice(-7, -1).filter(day => day.checks > 0)
  const mean = comparison.reduce((n, day) => n + day.blocked, 0) / Math.max(1, comparison.length)
  const increased = comparison.length >= 3 && last.blocked >= 5 && last.blocked >= 2 * mean
  const label = last.date === today ? '오늘' : last.date.slice(5).replace('-', '/')
  function change(key: 'checks' | 'blocked') {
    if (!last.checks) return label + ' 수집 내역 없음'
    if (!previous) return label + ' ' + number(last[key]) + '건'
    const diff = last[key] - previous[key]
    return label + ' ' + number(last[key]) + '건 · ' + (!previous.checks ? '전일 자료 없음'
      : diff === 0 ? '전일과 동일' : '전일 대비 ' + (diff > 0 ? '+' : '') + number(diff) + '건')
  }
  return <>
    {!checks && <p className="sec-empty">선택한 기간에 수집된 검사 기록이 없습니다. 수집 상태와 조회 기간을 확인해 주세요.</p>}
    {increased && <p className="sec-warning" role="alert"><strong>차단 증가</strong> {label} {number(last.blocked)}건으로
      직전 {Math.min(6, daily.length - 1)}일 중 검사 기록이 있는 {comparison.length}일의 평균({mean.toFixed(1)}건)보다 많습니다.
      하루 5건 이상이면서 평균의 2배 이상이면 표시합니다.</p>}
    <dl className="sec-metrics" aria-label="보안 운영 지표">
      {[
        ['보안 검사', number(checks) + '건', change('checks')],
        ['전체 차단', number(blocked) + '건', change('blocked')],
        ['차단율', rate(blocked, checks), '차단 건수 ÷ 보안 검사 건수'],
        ['미검토 차단 이력', number(unreviewed) + '건', '판단 보류 ' + number(verdicts.DEFERRED) + '건 · 오탐 ' + number(verdicts.FALSE_POSITIVE) + '건'],
      ].map(([title, value, note]) => <div key={title} className={styles.card}>
        <dt>{title}</dt><dd>{value}</dd><dd className="sec-note">{note}</dd>
      </div>)}
    </dl>
  </>
}

function shortDate(date: string) {
  return date.slice(5).replace('-', '/')
}

function SecurityTrend({ daily }: { daily: Day[] }) {
  const [metric, setMetric] = useState<'blocked' | 'checks'>('blocked')
  const [hover, setHover] = useState<number>()
  const tickStep = Math.ceil(daily.length / 6)
  const selected = daily[hover ?? daily.length - 1]
  const max = Math.max(2, ...daily.map(day => day[metric]))
  const unit = 10 ** Math.floor(Math.log10(max / 2))
  const ceiling = 2 * Math.ceil(max / 2 / unit) * unit
  return <section className={styles.card + ' sec-trend'} aria-label="일별 추이">
    <div className="sec-row">
      <h2>일별 추이</h2>
      <div className="sec-switch" role="group" aria-label="그래프 지표">
        <button aria-pressed={metric === 'blocked'} onClick={() => setMetric('blocked')}>차단</button>
        <button aria-pressed={metric === 'checks'} onClick={() => setMetric('checks')}>보안 검사</button>
      </div>
    </div>
    <p className="sec-note">{selected.date}　{selected.checks
      ? '검사 ' + number(selected.checks) + '건 · 차단 ' + number(selected.blocked) + '건 · ' + rate(selected.blocked, selected.checks)
      : '검사 기록 없음'}</p>
    <div className="sec-plot" onMouseLeave={() => setHover(undefined)}>
      <div className="sec-scale" aria-hidden="true"><span>{number(ceiling)}</span><span>{number(ceiling / 2)}</span><span>0</span></div>
      <div className="sec-bars" data-metric={metric}>
        {daily.map((day, index) => <button key={day.date} aria-label={day.date + (day.checks
          ? ' 검사 ' + day.checks + '건 차단 ' + day.blocked + '건' : ' 검사 기록 없음')}
          onFocus={() => setHover(index)} onMouseEnter={() => setHover(index)}
          onBlur={() => setHover(undefined)} onClick={() => setHover(index)} aria-pressed={day === selected}>
          <span className="sec-bar" style={{ height: day[metric] / ceiling * 100 + '%' }} />
          {!day.checks && <span className="sec-gap">–</span>}
          <span className="sec-tick" data-label={daily.length <= 7 || index % tickStep === 0 && index < daily.length - tickStep || index === daily.length - 1}>
            {shortDate(day.date)}
          </span>
        </button>)}
      </div>
    </div>
    <p className="sec-note">한 요청에서 여러 단계를 검사할 수 있습니다. 그래프의 ‘–’는 검사 기록이 없는 날입니다.</p>
  </section>
}

type Task = keyof typeof taskNames
const taskTools: Record<Task, string> = {
  SAVED_PROGRAMS: '관심 공고 목록', COMPANY_PROFILE: '기업 프로필', PARTNER_MATCH: '기업 프로필, 파트너 모집글',
}

function TaskChecks({ tasks, onSelect, saving }: {
  tasks: NonNullable<SecurityOverview['tasks']>; onSelect: (task: Task) => void; saving: boolean
}) {
  return <section className={styles.card} aria-label="복합 질문의 작업별 도구 검사">
    <div className="sec-row">
      <h2>복합 질문의 작업별 도구 검사</h2>
      <p className="sec-note">차단 건수를 선택하면 해당 작업의 이력을 볼 수 있습니다.</p>
    </div>
    <table className="sec-table sec-task-table">
      <thead><tr><th>작업</th><th>허용된 조회</th><th>검사</th><th>차단</th><th>차단율</th></tr></thead>
      <tbody>{(Object.keys(taskNames) as Task[]).map(task => {
        const { checks, blocked } = tasks[task]
        return <tr key={task}>
          <th scope="row">{taskNames[task]}</th>
          <td>{taskTools[task]}</td><td>{number(checks)}건</td>
          <td><button className="sec-link" type="button" disabled={saving}
            aria-label={taskNames[task] + ' 차단 이력 보기'} onClick={() => onSelect(task)}>{number(blocked)}건</button></td>
          <td>{rate(blocked, checks)}</td>
        </tr>
      })}</tbody>
    </table>
    <p className="sec-note">한 질문에서 여러 작업을 요청하면 도구 호출, 결과 내용, 호출과 응답의 연결을 각각 검사합니다. 이 건수는 전체 보안 검사에 포함됩니다.</p>
  </section>
}

type Reason = keyof typeof reasonNames
const callReasons = ['INTENT_MISMATCH', 'TOOL_NOT_ALLOWED', 'INVALID_ARGS', 'MISSING_CALL_ID', 'DUPLICATE_CALL'] as const
const replyReasons = ['RESULT_ID_ERROR', 'DUPLICATE_RESULT', 'NAME_MISMATCH'] as const

function Reasons({ reasons }: { reasons: SecurityOverview['reasons'] }) {
  const total = Object.values(reasons).reduce((n, v) => n + v, 0)
  const grouped = reasons.INTENT_MISMATCH != null
  const rows: [string, number][] = []
  for (const key of Object.keys(reasonNames) as Reason[]) {
    const value = reasons[key]
    if (value == null || (grouped && key !== 'INSTRUCTION' && key !== 'CREDENTIAL' && key !== 'PERSONAL')) continue
    rows.push([reasonNames[key], value])
  }
  if (grouped) {
    const tools = [...callReasons, ...replyReasons].reduce((n, key) => n + (reasons[key] ?? 0), reasons.POLICY)
    rows.push(['도구 호출·응답 규칙 위반', tools])
  }
  return <section className={styles.card} aria-label="차단 사유">
    <h2>차단 사유</h2>
    <dl className="sec-reasons">{rows.map(([label, count]) =>
      <div key={label}>
        <div className="sec-row"><dt>{label}</dt><dd>{number(count)}건</dd></div>
        <div className="sec-track"><span style={{ width: total ? count / total * 100 + '%' : 0 }} /></div>
      </div>
    )}
    </dl>
    <p className="sec-note">검사마다 처음 감지한 차단 사유를 한 건으로 집계합니다.</p>
  </section>
}

function ToolBlocks({ reasons, saving, onSelect }: {
  reasons: SecurityOverview['reasons']; saving: boolean; onSelect: (reason: Reason) => void
}) {
  function row(key: Reason) {
    const count = reasons[key]
    if (count == null) return null
    return <div key={key} className="sec-row">
      <dt>{reasonNames[key]}</dt>
      <dd><button className="sec-link" type="button" disabled={saving}
        aria-label={reasonNames[key] + ' 이력 보기'} onClick={() => onSelect(key)}>{number(count)}건</button></dd>
    </div>
  }
  return <section className={styles.card + ' sec-tool-blocks'} aria-label="도구 호출·응답 차단 상세">
    <div className="sec-row">
      <h2>도구 호출·응답 차단 상세</h2>
      <p className="sec-note">건수를 선택하면 해당 사유의 차단 이력을 볼 수 있습니다.</p>
    </div>
    <div className="sec-breakdowns">
      <div>
        <h3>도구 실행 전</h3>
        <p className="sec-note">같은 단계의 호출 중 하나라도 규칙을 위반하면 해당 단계의 도구를 실행하지 않습니다.</p>
        <dl>{callReasons.map(row)}</dl>
      </div>
      <div>
        <h3>응답 전달 전</h3>
        <p className="sec-note">호출 ID와 도구 이름을 대조합니다. 잘못 연결된 응답이 있으면 결과를 모델에 보내지 않습니다.</p>
        <dl>{replyReasons.map(row)}</dl>
      </div>
    </div>
    <dl>{row('POLICY')}</dl>
    <p className="sec-note">규칙을 위반한 호출이나 응답만 한 건씩 셉니다. 세부 사유가 없는 이전 기록은 기타에 포함됩니다.</p>
  </section>
}

function Breakdown<K extends string>({ title, counts, labels, activeOnly }: {
  title: string; counts: Record<K, { checks: number; blocked: number }>; labels: Record<K, string>; activeOnly?: boolean
}) {
  const keys = (Object.keys(labels) as K[]).filter(key => !activeOnly || counts[key].checks)
    .sort((a, b) => activeOnly ? counts[b].blocked - counts[a].blocked || counts[b].checks - counts[a].checks : 0)
  return <section className={styles.card} aria-label={title}>
    <h2>{title}</h2>
    {keys.length ? <table className="sec-table">
      <thead><tr><th>{activeOnly ? '기능' : '단계'}</th><th>검사</th><th>차단</th><th>차단율</th></tr></thead>
      <tbody>{keys.map(key => <tr key={key}>
        <th scope="row">{labels[key]}</th><td>{number(counts[key].checks)}</td>
        <td><strong>{number(counts[key].blocked)}</strong></td><td>{rate(counts[key].blocked, counts[key].checks)}</td>
      </tr>)}</tbody>
    </table> : <p className="sec-note">검사 기록이 있는 기능이 없습니다.</p>}
  </section>
}
