import { createRequestId } from './requestId'
import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { Link, useLocation } from 'react-router'
import { createEvaluationSchedule, getEvaluationSchedules, getLiveReadiness, OpsApiError, pauseEvaluationSchedule, supportsMandatoryEvaluation } from '../../../data/ops/opsApi'
import type { EvaluationSchedule, LiveReadiness, EvaluationCatalog, ScheduleInput, SchedulesPage } from '../../../data/ops/opsApi'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'
import { MonitoringHelp } from './MonitoringHelp'

const field = 'min-h-11 w-full rounded-xl border border-line bg-white px-3 text-sm'
const help = 'text-xs leading-5 text-ink-muted'
const message = (error: unknown) => error instanceof Error ? error.message : '정기 계획을 확인하지 못했습니다.'
const number = (value: number) => value.toLocaleString('ko-KR')
const reasons: Record<string, string> = {
  MISSED_SCHEDULE_DAY: '접수 전 날짜가 지나 실행하지 않았습니다.',
  SCHEDULE_CLOSED: '계획이 중지되었거나 승인 기간이 끝났습니다.',
  SCHEDULE_DISABLED: '정기 실행 또는 새 모델 평가가 비활성화되어 있습니다.',
  SCHEDULE_BUDGET_UNAVAILABLE: '유효한 전체 사용 한도가 필요합니다.',
  PRODUCTION_PROMPT_UNAVAILABLE: '서비스의 운영 프롬프트를 확인할 수 없어 이번 회차를 실행하지 않았습니다.',
  PREVIOUS_RUN_UNFINISHED: '이 자료의 이전 실행이 아직 끝나지 않았습니다.',
  PREVIOUS_BUDGET_UNSETTLED: '이전 실행의 사용량 정산이 끝나지 않았습니다.',
  LIVE_BUDGET_UNAVAILABLE: '최대 호출량을 예약할 예산이 부족합니다.',
  BASELINE_OR_PROFILE_CHANGED: '비교 기준·검토 또는 실행 설정이 변경되었습니다.',
  EXECUTION_PROFILE_CHANGED: '실행 설정이 변경되었습니다.',
  RESULTS_UNAVAILABLE: '비교 기준의 저장 자료를 확인할 수 없습니다.',
  EVALUATION_ADMISSION_PAUSED: '새 평가 접수가 중지되어 있습니다.',
  EVALUATION_ADMISSION_UNAVAILABLE: '새 평가 접수 상태를 확인할 수 없습니다.',
}

function ScheduleRow({ row, label, owner, onSaved, onError }: { row: EvaluationSchedule; label: string; owner: string; onSaved: () => void; onError: (error: unknown) => void }) {
  const pauseHelpId = useId()
  const [reason, setReason] = useState('')
  const [pending, setPending] = useState<{ request_id: string; reason: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [attempted, setAttempted] = useState(false)
  const sending = useRef(false)
  const pause = async () => {
    if (!pending || sending.current) return
    sending.current = true; setBusy(true); setAttempted(true)
    try { await pauseEvaluationSchedule(row.id, pending, owner); setPending(null); onSaved() }
    catch (error) { onError(error) }
    finally { sending.current = false; setBusy(false) }
  }
  return <article className="grid gap-4 rounded-xl border border-line p-4 sm:p-5">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div><h3 className="font-bold">{label}</h3><p className="mt-1 text-sm text-ink-muted">{row.starts_on} ~ {row.ends_on} · 서울 매일 {row.daily_at}</p></div>
      <span className={workspaceTagClassName(row.state === 'paused' ? 'muted' : row.state === 'expired' ? 'warn' : 'info')}>{row.state === 'paused' ? '중지됨' : row.state === 'expired' ? '기간 종료' : '승인된 계획'}</span>
    </div>
    <div className="border-t border-line pt-3">
      <h4 className="text-sm font-semibold">날짜별 접수 기록</h4>
      {row.occurrences.length === 0 ? <p className="mt-2 text-sm text-ink-muted">아직 도래한 접수 기록이 없습니다.</p> : <ul className="mt-2 grid gap-2 text-sm" aria-label="날짜별 접수 기록">{row.occurrences.map((item) => <li className="flex flex-wrap gap-x-3 gap-y-1 rounded-lg bg-surface-muted px-3 py-2" key={item.id}>
        <span className="font-medium">{item.scheduled_on}</span><span>{item.status === 'BLOCKED' ? `접수 차단: ${reasons[item.reason_code] ?? item.reason_code}` : item.run_id
          ? <Link className={styles.mutedLink} to={`/ops/evaluations/${item.run_id}`}>실행 보기 · {item.run_status}</Link> : '접수 확인 중'}</span>
        {item.run_id && item.production_prompt_version !== undefined && <span className="text-ink-muted">{item.production_prompt_version === null ? '서비스 기본 프롬프트' : `운영 프롬프트 v${item.production_prompt_version}`}</span>}
      </li>)}</ul>}
    </div>
    <details className="border-t border-line pt-3 text-sm">
      <summary className="cursor-pointer font-semibold">승인 조건과 사유</summary>
      <div className="mt-3 grid gap-2 text-ink-muted"><p>모델: {row.request.live_config.model}</p><p>회당 최대 {number(row.max_usage.calls)}회 / 입력 {number(row.max_usage.input_tokens)} / 출력 {number(row.max_usage.output_tokens)} 토큰</p><p>승인 사유: {row.reason || '미입력'}</p>
        {row.request.baseline_version != null ? <Link className={styles.mutedLink} to={`/ops/evaluations/${row.request.reference_capture_id.slice(4)}`}>승인한 비교 기준 보기 · 버전 {row.request.baseline_version}</Link> : <p>비교 기준: 평가 자료에 저장된 비교 답변</p>}</div>
    </details>
    {row.paused_at ? <p className="border-t border-line pt-3 text-sm">중지 사유: {row.pause_reason}</p> : <details className="border-t border-line pt-3 text-sm" open={pending ? true : undefined}>
      <summary className="cursor-pointer font-semibold" onClick={(event) => { if (pending) event.preventDefault() }}>계획 중지</summary>
      <div className="mt-3 grid gap-2">
        <label>중지 사유<input aria-label={`${label} 계획 중지 사유`} aria-describedby={pauseHelpId} className={field} maxLength={500} value={reason} disabled={!!pending} onChange={(e) => setReason(e.target.value)} /></label>
        <p id={pauseHelpId} className={help}>앞으로의 접수만 중지하며, 중지한 계획은 재개할 수 없습니다. 이미 접수된 실행은 별도로 취소해야 합니다.</p>
        {pending ? <><p>새 접수를 중지합니다. 이미 접수된 평가는 실행 상세에서 별도로 취소하세요.</p>{attempted && <p className="text-amber-800">처리 결과를 확인하지 못했다면 같은 요청으로 다시 확인하세요.</p>}<div className="flex flex-wrap gap-2"><button className={styles.secondaryButton} disabled={busy} onClick={() => void pause()}>{attempted && !busy ? '같은 요청으로 계획 중지 확인' : '확인한 계획 중지'}</button>{!attempted && <button className={styles.secondaryButton} onClick={() => setPending(null)}>중지 사유 수정</button>}</div></>
          : <button className={styles.secondaryButton} disabled={!reason.trim()} onClick={() => { setAttempted(false); setPending({ request_id: createRequestId(), reason: reason.trim() }) }}>계획 중지 내용 확인</button>}
      </div>
    </details>}
  </article>
}

const liveOptions = (dataset: EvaluationCatalog['datasets'][number] | undefined) => (dataset?.live_options
  ?? (dataset?.live_config && dataset.execution_profiles.live ? [{ live_config: dataset.live_config, execution_profile: dataset.execution_profiles.live }] : []))
  .filter((option) => supportsMandatoryEvaluation(option.live_config, dataset?.case_ids.length ?? 0))

export function EvaluationSchedulesPanel({ owner, datasets, onExpired, refreshKey }: { owner: string; datasets: EvaluationCatalog['datasets']; onExpired: () => void; refreshKey: number }) {
  const helpId = useId()
  const location = useLocation()
  const [activeTab, setActiveTab] = useState<'list' | 'create'>(location.hash === '#new-evaluation-schedule' ? 'create' : 'list')
  const [linkedScroll, setLinkedScroll] = useState(0)
  const lastLinkedScroll = useRef(0)
  const listTab = useRef<HTMLButtonElement>(null)
  const createTab = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const openLinkedTab = () => {
      if (location.hash === '#new-evaluation-schedule' || window.location.hash === '#new-evaluation-schedule') {
        setActiveTab('create')
        setLinkedScroll((value) => value + 1)
      }
    }
    openLinkedTab()
    window.addEventListener('hashchange', openLinkedTab)
    return () => window.removeEventListener('hashchange', openLinkedTab)
  }, [location.hash])
  useEffect(() => {
    if (linkedScroll === lastLinkedScroll.current || activeTab !== 'create') return
    const frame = requestAnimationFrame(() => {
      document.getElementById('new-evaluation-schedule')?.scrollIntoView?.()
      lastLinkedScroll.current = linkedScroll
    })
    return () => cancelAnimationFrame(frame)
  }, [activeTab, linkedScroll])
  const navigateTabs = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
    event.preventDefault()
    const next = event.key === 'Home' ? 'list' : event.key === 'End' ? 'create' : activeTab === 'list' ? 'create' : 'list'
    setActiveTab(next)
    ;(next === 'list' ? listTab : createTab).current?.focus()
  }
  const candidates = datasets.filter((item) => item.evaluation_scope === 'fixed-answer-context-only')
  const eligible = candidates.filter((item) => liveOptions(item).length > 0)
  const staleConfiguration = candidates.some((item) => item.live_config || item.live_options?.length) && !eligible.length
  const [choice, setChoice] = useState(eligible[0]?.id ?? '')
  const selected = eligible.find((item) => item.id === choice) ?? eligible[0]
  const datasetId = selected?.id ?? ''
  const options = liveOptions(selected)
  const [modelChoice, setModelChoice] = useState('')
  const selectedOption = options.find((option) => option.live_config.model === modelChoice) ?? options[0]
  const liveConfig = selectedOption?.live_config
  const profile = selectedOption?.execution_profile
  const model = liveConfig?.model
  const reference = selected?.baseline ?? selected?.captures[0]
  const baselineVersion = selected?.baseline?.version ?? null
  const [data, setData] = useState<SchedulesPage | null>(null)
  const [dataKey, setDataKey] = useState('')
  const [scheduleError, setScheduleError] = useState('')
  const [page, setPage] = useState(1)
  const [revision, setRevision] = useState(0)
  const [error, setError] = useState('')
  const [check, setCheck] = useState<{ key: string; value: LiveReadiness | null; error: string } | null>(null)
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Seoul' }).format(new Date())
  const [startsOn, setStartsOn] = useState(today)
  const [endsOn, setEndsOn] = useState(startsOn)
  const [dailyAt, setDailyAt] = useState('09:00')
  const [reason, setReason] = useState('')
  const [consent, setConsent] = useState(false)
  const [pending, setPending] = useState<ScheduleInput | null>(null)
  const [confirmedUsage, setConfirmedUsage] = useState<LiveReadiness['required'] | null>(null)
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [mayEdit, setMayEdit] = useState(true)
  const sending = useRef(false)
  const confirmation = useRef<HTMLDivElement>(null)
  const expired = useRef(onExpired)
  expired.current = onExpired
  useEffect(() => { if (pending) confirmation.current?.focus() }, [pending])
  const handleError = (error: unknown) => {
    if (error instanceof OpsApiError && [401, 403].includes(error.status)) expired.current()
    else setError(message(error))
  }
  const schedulesKey = JSON.stringify([owner, page, revision, refreshKey])
  const readinessKey = JSON.stringify([owner, datasetId, profile, liveConfig, selected?.baseline, selected?.captures, revision, refreshKey])
  const currentData = dataKey === schedulesKey ? data : null
  const readiness = check?.key === readinessKey ? check.value : null
  const readinessError = check?.key === readinessKey ? check.error : ''
  useEffect(() => {
    const controller = new AbortController()
    setData(null); setScheduleError(''); setConsent(false)
    getEvaluationSchedules(page, controller.signal).then((value) => {
      if (!controller.signal.aborted) { setData(value); setDataKey(schedulesKey) }
    }).catch((reason) => {
      if (controller.signal.aborted) return
      setScheduleError(message(reason))
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expired.current()
    })
    return () => controller.abort()
  }, [page, schedulesKey])
  useEffect(() => {
    const controller = new AbortController()
    setCheck(null); setConsent(false)
    if (profile && model) getLiveReadiness(datasetId, profile, controller.signal, model).then((value) => {
      if (!controller.signal.aborted) setCheck({ key: readinessKey, value, error: '' })
    }).catch((reason) => {
      if (controller.signal.aborted) return
      setCheck({ key: readinessKey, value: null, error: message(reason) })
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expired.current()
    })
    return () => controller.abort()
  }, [datasetId, profile, model, readinessKey])
  const days = (Date.parse(endsOn) - Date.parse(startsOn)) / 86400000 + 1
  const latestStart = new Date(Date.parse(today) + 30 * 86400000).toISOString().slice(0, 10)
  const latestEnd = Number.isFinite(Date.parse(startsOn)) ? new Date(Date.parse(startsOn) + 30 * 86400000).toISOString().slice(0, 10) : latestStart
  const validDates = Number.isInteger(days) && days >= 1 && days <= 31 && startsOn >= today && startsOn <= latestStart
  const coversMaximum = (remaining: { calls: number; input_tokens: number | null; output_tokens: number } | null | undefined) =>
    !!(readiness && remaining && remaining.input_tokens != null && remaining.calls >= readiness.required.calls
      && remaining.input_tokens >= readiness.required.input_tokens && remaining.output_tokens >= readiness.required.output_tokens)
  const scheduleBudgetReady = coversMaximum(readiness?.remaining)
  const ready = !!(currentData?.enabled && reference && readiness?.state === 'checked'
    && scheduleBudgetReady && readiness.dataset_id === datasetId && readiness.execution_profile === profile && readiness.model === model)
  const pendingMatches = !!(pending && pending.dataset_id === datasetId && pending.execution_profile === profile
    && pending.reference_capture_id === reference?.id && pending.baseline_version === baselineVersion
    && JSON.stringify(pending.live_config) === JSON.stringify(liveConfig))
  const canSave = !!pending && (!mayEdit || (ready && pendingMatches))
  const confirm = () => {
    if (!ready || !readiness || !reference || !liveConfig || !profile || !consent || !validDates) return
    setSaved(false)
    setMayEdit(true)
    setConfirmedUsage(readiness.required)
    setPending({ request_id: createRequestId(), dataset_id: datasetId, reference_capture_id: reference.id,
      baseline_version: baselineVersion, live_config: liveConfig, execution_profile: profile,
      confirm_paid_run: true, daily_at: dailyAt, starts_on: startsOn, ends_on: endsOn, reason: reason.trim() })
  }
  const save = async () => {
    if (!pending || sending.current || !canSave) return
    sending.current = true; setBusy(true); setError(''); setMayEdit(false)
    try { await createEvaluationSchedule(pending, owner); setPending(null); setConsent(false); setSaved(true); setPage(1); setActiveTab('list'); setRevision((value) => value + 1) }
    catch (error) { if (error instanceof OpsApiError && [400, 409].includes(error.status)) setMayEdit(true); handleError(error) }
    finally { sending.current = false; setBusy(false) }
  }
  return <section className={styles.card} aria-label="정기 평가 계획">
    <header className="flex flex-wrap items-center gap-3">
      <MonitoringHelp compact label="정기 평가 계획" title={<h2 className={styles.cardTitle}>정기 평가 계획</h2>}>
        <p>승인한 조건으로 서울 시간 기준 하루 한 번, 최대 31일간 접수합니다. 놓친 날짜는 소급 실행하지 않으며, 조건이 맞지 않으면 접수가 차단됩니다.</p>
      </MonitoringHelp>
      <button className={`${styles.secondaryButton} ml-auto`} onClick={() => setRevision((value) => value + 1)}>정기 계획 새로고침</button>
    </header>
    {error && <p role="alert">{error}</p>}
    {saved && <p role="status">정기 계획을 저장했습니다. 승인 기간에 예산과 비교 기준을 다시 확인한 후 접수합니다.</p>}
    <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line">
      <div role="tablist" aria-label="정기 평가 계획 구분" className="flex flex-wrap gap-1">
        <button ref={listTab} type="button" role="tab" id={`${helpId}-list-tab`} aria-controls={`${helpId}-list-panel`} aria-selected={activeTab === 'list'} tabIndex={activeTab === 'list' ? 0 : -1} onClick={() => setActiveTab('list')} onKeyDown={navigateTabs} className={`min-h-11 border-b-2 px-3 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-brand-primary ${activeTab === 'list' ? 'border-brand-primary text-brand-primary' : 'border-transparent text-ink-muted'}`}>등록된 정기 계획</button>
        <button ref={createTab} type="button" role="tab" id={`${helpId}-create-tab`} aria-controls="new-evaluation-schedule" aria-selected={activeTab === 'create'} tabIndex={activeTab === 'create' ? 0 : -1} onClick={() => setActiveTab('create')} onKeyDown={navigateTabs} className={`min-h-11 border-b-2 px-3 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-brand-primary ${activeTab === 'create' ? 'border-brand-primary text-brand-primary' : 'border-transparent text-ink-muted'}`}>새 정기 계획 만들기</button>
      </div>
    </div>
    <div role="tabpanel" id={`${helpId}-list-panel`} aria-labelledby={`${helpId}-list-tab`} hidden={activeTab !== 'list'}>
    <section className="space-y-3 pt-1" aria-label="등록된 정기 계획">
      {currentData && <p className="text-right text-sm text-ink-muted">총 {number(currentData.total)}건</p>}
      {scheduleError ? <p role="alert" className="text-sm text-danger">계획 목록을 불러오지 못했습니다. 정기 계획 새로고침을 눌러 다시 확인하세요.</p>
        : !currentData ? <p role="status" className="text-sm text-ink-muted">정기 계획을 불러오는 중입니다.</p>
          : <>
            <div className="grid gap-3">{currentData.results.map((row) => <ScheduleRow key={row.id} row={row} owner={owner} label={row.dataset_label ?? datasets.find((item) => item.id === row.dataset_id)?.label ?? row.dataset_id} onSaved={() => setRevision((value) => value + 1)} onError={handleError} />)}</div>
            {currentData.total === 0 && <div className="rounded-xl bg-surface-muted p-4 text-sm text-ink-muted"><p>등록된 정기 계획이 없습니다.</p><p className="mt-1">‘새 정기 계획 만들기’ 탭에서 계획을 등록할 수 있습니다.</p></div>}
            {currentData.total > 25 && <nav className="flex items-center gap-3 text-sm" aria-label="정기 계획 페이지"><button className={styles.secondaryButton} disabled={page <= 1} onClick={() => setPage((value) => value - 1)}>이전</button> {page}페이지 <button className={styles.secondaryButton} disabled={page * 25 >= currentData.total} onClick={() => setPage((value) => value + 1)}>다음</button></nav>}
          </>}
      <details className="rounded-xl border border-line p-4 text-sm"><summary className="cursor-pointer font-semibold">등록된 계획과 날짜별 접수 기록 읽는 법</summary><dl className="mt-3 grid gap-3 leading-6">
        <div><dt className="font-semibold">승인된 계획 · 중지됨 · 기간 종료</dt><dd className="text-ink-muted">계획의 승인·중지·기간 상태입니다. ‘승인된 계획’이어도 접수 설정·예산·비교 기준 조건을 충족해야 하며, 실행 성공을 뜻하지는 않습니다.</dd></div>
        <div><dt className="font-semibold">접수 차단 · 접수 확인 중 · 실행 보기</dt><dd className="text-ink-muted">접수 차단은 표시된 조건으로 해당 날짜의 평가가 접수되지 않았다는 뜻이며, 답변 품질 불합격과는 다릅니다. 차단된 날짜는 조건을 고쳐도 당일 자동 재접수하지 않습니다. 접수 확인 중이면 새로고침해 확인하고, 실행 보기가 생기면 상세에서 진행 상태와 결과를 확인하세요.</dd></div>
        <div><dt className="font-semibold">계획 중지와 실행 취소</dt><dd className="text-ink-muted">계획 중지는 앞으로의 새 접수를 막습니다. 중지한 계획은 재개할 수 없으며 새 계획을 승인해야 합니다. 같은 자료의 기간 종료 계획도 중지 후 교체하세요. 이미 접수된 평가는 실행 상세에서 별도로 취소하며, 놓친 과거 날짜의 평가를 나중에 몰아서 실행하지 않습니다.</dd></div>
      </dl></details>
    </section>
    </div>
    <div role="tabpanel" id="new-evaluation-schedule" aria-labelledby={`${helpId}-create-tab`} hidden={activeTab !== 'create'} className="scroll-mt-24">
    <div className="@container/schedule">
      <div className="grid items-start gap-4 @min-[64rem]/schedule:grid-cols-2">
        <form className="grid min-w-0 gap-4 rounded-xl border border-line p-4 sm:p-5" onSubmit={(event) => { event.preventDefault(); confirm() }}>
          <h3 className="font-bold">실행 조건</h3>
          <fieldset disabled={!!pending} className="grid gap-4">
            <div className="grid gap-1"><label>정기 평가 자료<select className={field} value={datasetId} disabled={!eligible.length} onChange={(e) => { setChoice(e.target.value); setConsent(false) }}>
              {!eligible.length && <option value="">선택 가능한 자료 없음</option>}{eligible.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
            </select></label></div>
            {!eligible.length && <p role="status">{staleConfiguration ? '서버의 평가 설정이 오래되었습니다. 서버를 최신화한 뒤 다시 확인해 주세요.' : '새 모델 평가 설정이 있는 자료가 없습니다. 설정 항목을 확인하고 운영 담당자에게 자료 등록을 요청하세요.'}</p>}
            <div className="space-y-3 rounded-xl bg-surface-muted p-4 text-sm">
              <dl className="grid gap-3 sm:grid-cols-2" aria-label="선택한 자료의 실행 조건">
                <div><label className="grid gap-1 text-xs text-ink-muted">평가 모델<select className={`${field} text-ink`} value={model ?? ''} disabled={!options.length} onChange={(event) => { setModelChoice(event.target.value); setConsent(false) }}>
                  {!options.length && <option value="">선택 가능한 모델 없음</option>}{options.map((option) => <option key={option.live_config.model} value={option.live_config.model}>{option.live_config.model}</option>)}
                </select></label></div>
                <div><dt className="text-xs text-ink-muted">비교 기준 답변</dt><dd className="mt-1 break-words font-semibold">{selected?.baseline ? `${selected.baseline.label} · 버전 ${selected.baseline.version}` : reference ? `평가 자료에 저장된 비교 답변 · ${reference.label}` : '선택 가능한 비교 답변 없음'}</dd></div>
              </dl>
              <p>회차를 접수할 때 상세 공고 답변에 적용된 운영 프롬프트를 사용합니다. 변경하거나 복원한 버전은 다음 회차부터 반영됩니다.</p>
              {selected?.baseline?.id.startsWith('run:') && <Link className={styles.mutedLink} to={`/ops/evaluations/${selected.baseline.id.slice(4)}`}>선택된 비교 기준 보기</Link>}
            </div>
            <div className="grid gap-1"><label>매일 접수 시각 · 서울<input className={field} type="time" required value={dailyAt} onChange={(e) => setDailyAt(e.target.value)} /></label></div>
            <div className="grid gap-3 sm:grid-cols-2"><label>시작일<input aria-describedby={`${helpId}-dates`} className={field} type="date" required min={today} max={latestStart} value={startsOn} onChange={(e) => setStartsOn(e.target.value)} /></label><label>종료일<input aria-describedby={`${helpId}-dates`} className={field} type="date" required min={startsOn || today} max={latestEnd} value={endsOn} onChange={(e) => setEndsOn(e.target.value)} /></label></div>
            <p id={`${helpId}-dates`} className={help}>서울 기준 오늘부터 30일 이내에 시작하며 시작일과 종료일을 포함해 최대 31일입니다. 종료 후 자동 연장되지 않습니다.</p>
            {!validDates && <p role="status">오늘부터 30일 안에 시작하는 1~31일 기간을 선택하세요.</p>}
            <div className="grid gap-1"><label>정기 계획 승인 사유<input aria-describedby={`${helpId}-reason`} className={`${field} h-14 py-3`} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} /></label><p id={`${helpId}-reason`} className={help}>선택 사항입니다. 무엇을 확인하려는지와 승인 범위를 500자 이내로 남길 수 있습니다. 예: 답변 지침 변경 후 H01~H06을 3일간 비교하고 결과를 매일 검토.</p></div>
            {readiness && <div className="rounded-xl bg-surface-muted p-4 text-sm leading-6"><p className="font-semibold">예상 가능한 최대 사용량</p><p>회당 최대 {number(readiness.required.calls)}회 / 입력 {number(readiness.required.input_tokens)} / 출력 {number(readiness.required.output_tokens)} 토큰</p>{Number.isInteger(days) && days > 0 && days <= 31 && <p>{days}일 전체 최대 {number(readiness.required.calls * days)}회 / 입력 {number(readiness.required.input_tokens * days)} / 출력 {number(readiness.required.output_tokens * days)} 토큰</p>}<p className={help}>실제 사용량·금액 견적이나 기간 전체 예약을 뜻하지 않습니다.</p></div>}
            {!ready && <p role="status">정기 접수 활성화·비교 기준·전체 입력 한도와 예산 점검이 모두 준비되어야 유료 실행 동의와 등록을 진행할 수 있습니다.</p>}
            {readiness?.state === 'checked' && !scheduleBudgetReady && <p role="status">정기 평가는 회당 최대량을 전부 예약하므로 전체 잔여 한도가 최대량 이상이어야 합니다.</p>}
            <label className="flex items-start gap-2 text-sm"><input className="mt-1 shrink-0" type="checkbox" disabled={!ready} checked={consent} onChange={(e) => setConsent(e.target.checked)} /><span>선택한 평가 자료를 OpenAI에 전송하고 위 기간·모델·호출 및 토큰 상한 내의 유료 실행을 승인합니다.</span></label>
            <button className={styles.secondaryButton} disabled={!ready || !consent || !validDates} type="submit">정기 계획 내용 확인</button>
          </fieldset>
        </form>
        <section className="grid min-w-0 gap-3 rounded-xl bg-surface-muted p-4 text-sm sm:p-5" aria-label="정기 평가 준비 상태">
          <h3 className="font-bold">정기 평가 준비 상태</h3>
          {scheduleError ? <p role="alert">정기 접수 상태 조회 실패: {scheduleError}</p> : !currentData ? <p role="status">정기 접수 상태를 확인하고 있습니다.</p>
            : <p>정기 접수: {currentData.enabled ? '활성화' : '비활성화 — 위의 정기 접수와 서버 유료 호출 허용 상태를 함께 확인하세요.'}</p>}
          <p>비교 기준: {selected?.baseline ? `지정됨 · ${selected.baseline.label} · 버전 ${selected.baseline.version}` : reference ? `평가 자료에 저장된 비교 답변 · ${reference.label}` : '사용할 비교 답변 없음'}</p>
          <p>설정·예산 점검: {!selected ? '조회할 자료 없음' : readinessError ? '조회 실패' : !readiness ? '조회 중' : readiness.state === 'checked' ? '조회 완료' : '조회 완료 · 부족 조건 있음'}</p>
          {readinessError && <p role="alert">{readinessError} 정기 계획 새로고침으로 다시 확인하세요.</p>}
          {readiness && <>
            <p className="text-xs text-ink-muted">조회 시각: {new Date(readiness.as_of).toLocaleString('ko-KR')} · 아래 잔여량은 조회 시점 기준입니다.</p>
            <div className="overflow-x-auto"><table className="w-full min-w-[32rem] text-left text-xs [&_th]:px-2 [&_th]:py-2 [&_td]:px-2 [&_td]:py-2 [&_tbody_tr]:border-t [&_tbody_tr]:border-line">
              <caption className="sr-only">회당 최대량과 전체 잔여 한도</caption>
              <thead><tr><th scope="col">항목</th><th scope="col">회당 최대량</th><th scope="col">전체 잔여</th></tr></thead>
              <tbody>{([['calls', '호출'], ['input_tokens', '입력 토큰'], ['output_tokens', '출력 토큰']] as const).map(([key, label]) => <tr key={key}>
                <th scope="row">{label}</th><td>{number(readiness.required[key])}</td><td>{readiness.remaining?.[key] == null ? '확인 불가·미설정' : number(readiness.remaining[key])}</td>
              </tr>)}</tbody>
            </table></div>
            {!readiness.remaining && <p>누적 잔여 한도를 확인할 수 없습니다. 예산 설정과 미확인 사용량을 확인하세요.</p>}
            {readiness.remaining?.input_tokens == null && <p>정기 계획에는 누적 입력 토큰 한도가 필수입니다. 미설정 또는 미확인 상태를 먼저 해결하세요.</p>}
            {(['calls', 'input_tokens', 'output_tokens'] as const).map((key) => readiness.remaining?.[key] != null && readiness.remaining[key] < readiness.required[key]
              ? <p key={key}>전체 {key === 'calls' ? '호출' : key === 'input_tokens' ? '입력 토큰' : '출력 토큰'} 부족량: {number(readiness.required[key] - readiness.remaining[key])} · 회당 최대량 기준</p> : null)}
            {readiness.blockers.length > 0 && <ul className="list-disc pl-5 text-red-700" aria-label="정기 계획 차단 사유">{readiness.blockers.map((issue) => <li key={issue.code}>{issue.message}</li>)}</ul>}
            {readiness.warnings.length > 0 && <ul className="list-disc pl-5 text-amber-800" aria-label="정기 계획 주의 사항">{readiness.warnings.map((issue) => <li key={issue.code}>{issue.message}</li>)}</ul>}
          </>}
          <details className="rounded-lg bg-surface-muted p-3"><summary className="cursor-pointer font-semibold">예산 표 읽는 법과 한도 설정 기준</summary><dl className="mt-3 grid gap-3 text-xs leading-5">
            <div><dt className="font-semibold">호출 · 입력 토큰 · 출력 토큰</dt><dd>호출은 평가 중 모델 API를 사용하는 횟수, 입력·출력 토큰은 보내고 받는 텍스트의 처리 단위입니다. 평가 1번이 API 호출 1회를 뜻하지는 않습니다.</dd></div>
            <div><dt className="font-semibold">회당 최대량</dt><dd>선택한 자료로 평가 1번을 접수할 때 확보해야 하는 최대량입니다. 매일 접수 시 예산을 예약하며, 기간 전체 최대량을 한 번에 예약하지 않습니다.</dd></div>
            <div><dt className="font-semibold">전체 잔여</dt><dd>현재 추가 예약이 가능한 양입니다. 호출·입력·출력 각각의 잔여량이 회당 최대량 이상이어야 합니다. 다른 평가도 같은 한도를 사용하므로 기간 전체 최대량과 다른 실행의 사용량을 함께 고려하세요.</dd></div>
            <div><dt className="font-semibold">0 · 확인 불가·미설정</dt><dd>잔여량 0은 추가 예약할 수 있는 양이 없다는 뜻입니다. 확인 불가·미설정은 0이나 무제한이 아니며 설정·사용량 확인이 필요합니다. 여기의 수치는 달러 비용이나 OpenAI 결제 한도가 아닙니다.</dd></div>
          </dl></details>
          <p className="flex flex-wrap gap-4"><Link className={styles.mutedLink} to="/ops/budget">예산 관리에서 한도 확인</Link><Link className={styles.mutedLink} to="/ops/evaluations">평가 이력에서 비교 기준 확인</Link></p>
        </section>
      </div>
    </div>
    {pending && <div ref={confirmation} tabIndex={-1} className="grid gap-4 rounded-xl border border-brand-line bg-brand-soft p-5 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-primary" role="region" aria-label="정기 계획 최종 확인">
      <div><h3 className="font-bold">정기 계획 최종 확인</h3><p className="mt-1 text-sm">저장하면 승인 기간에 조건을 확인해 매일 접수합니다.</p></div>
      <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2">
        <div><dt className="text-ink-muted">평가 자료</dt><dd className="font-semibold">{datasets.find((item) => item.id === pending.dataset_id)?.label ?? pending.dataset_id}</dd></div>
        <div><dt className="text-ink-muted">모델과 비교 기준</dt><dd className="font-semibold">{pending.live_config.model} · {pending.baseline_version != null ? `기준 버전 ${pending.baseline_version}` : `평가 자료에 저장된 비교 답변 · ${datasets.find((item) => item.id === pending.dataset_id)?.captures.find((item) => item.id === pending.reference_capture_id)?.label ?? pending.reference_capture_id}`}</dd>{pending.baseline_version == null && <p className={help}>사람 검토를 거쳐 고정 기준으로 승인된 답변은 아닙니다.</p>}</div>
        <div><dt className="text-ink-muted">프롬프트</dt><dd className="font-semibold">각 회차 접수 시점의 운영 버전</dd></div>
        <div><dt className="text-ink-muted">승인 기간과 접수 시각</dt><dd className="font-semibold">{pending.starts_on} ~ {pending.ends_on} · 서울 {pending.daily_at}</dd></div>
        <div><dt className="text-ink-muted">승인 사유</dt><dd className="break-words font-semibold">{pending.reason || '미입력'}</dd></div>
      </dl>
      {confirmedUsage && <p className="text-sm">회당 최대 {number(confirmedUsage.calls)}회 / 입력 {number(confirmedUsage.input_tokens)} / 출력 {number(confirmedUsage.output_tokens)} 토큰</p>}
      <p className="text-sm">한도가 부족하면 해당 날짜는 실행하지 않습니다. 중지 전까지 매일 이 승인 조건을 사용합니다.</p>
      <div className="flex flex-wrap gap-2"><button className={styles.primaryButton} disabled={busy || !canSave} onClick={() => void save()}>{busy ? '저장 확인 중…' : '확인한 정기 계획 저장'}</button>{mayEdit && !busy && <button className={styles.secondaryButton} onClick={() => { setPending(null); setConsent(false); setError('') }}>정기 계획 수정</button>}</div>
      {!mayEdit && !busy && <p className="text-sm">응답을 받지 못한 승인 요청을 같은 식별자로 재시도합니다. 서버가 저장 여부와 신규 접수 조건을 다시 검증합니다.</p>}{error && <p className="text-sm">재시도는 같은 요청으로 확인합니다. 조건을 바꾸기 전 목록에서 기존 계획의 접수 여부를 확인하세요.</p>}
    </div>}
    </div>
  </section>
}
