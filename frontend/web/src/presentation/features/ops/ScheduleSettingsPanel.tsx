import { createRequestId } from './requestId'
import { useEffect, useId, useRef, useState } from 'react'
import { getScheduleSettings, OpsApiError, setScheduleSettings, type ScheduleSettings, type ScheduleSettingsInput } from '../../../data/ops/opsApi'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'

type Props = { owner: string; onExpired: () => void; onSaved: () => void; refreshKey?: number }
const label = (enabled: boolean) => enabled ? '활성' : '비활성'

export function ScheduleSettingsPanel(props: Props) {
  // 다른 관리자 계정에서 이전 계정의 변경 확인·요청을 재사용하지 않는다.
  return <ScheduleSettingsForm key={props.owner} {...props} />
}

function ScheduleSettingsForm({ owner, onExpired, onSaved, refreshKey }: Props) {
  const helpId = useId()
  const [settings, setSettings] = useState<ScheduleSettings | null>(null)
  const [selected, setSelected] = useState(false)
  const [reason, setReason] = useState('')
  const [proposal, setProposal] = useState<ScheduleSettingsInput | null>(null)
  const [loading, setLoading] = useState(true)
  const [reload, setReload] = useState(0)
  const [busy, setBusy] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const submitting = useRef(false)
  const mutation = useRef<AbortController | null>(null)

  useEffect(() => () => mutation.current?.abort(), [])
  useEffect(() => {
    // 결과가 불확실한 저장은 화면 새로고침보다 같은 요청의 재확인을 우선한다.
    if (proposal) return
    const controller = new AbortController()
    setLoading(true); setSettings(null)
    void getScheduleSettings(controller.signal).then((value) => {
      if (controller.signal.aborted) return
      setSettings(value); setSelected(value.enabled)
    }).catch((failure: unknown) => {
      if (controller.signal.aborted) return
      if (failure instanceof OpsApiError && [401, 403].includes(failure.status)) onExpired()
      setError(failure instanceof Error ? failure.message : '정기 접수 설정을 조회하지 못했습니다.')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [reload, refreshKey, proposal, onExpired])

  const review = () => {
    if (!settings || loading || (selected === settings.enabled && !(selected && !settings.live_enabled)) || reason.trim().length > 500) return
    setError(''); setNotice(''); setUncertain(false)
    setProposal({ request_id: createRequestId(), expected_revision: settings.revision, enabled: selected, reason: reason.trim() })
  }
  const save = async () => {
    if (!proposal || !settings || submitting.current || loading) return
    const controller = new AbortController()
    mutation.current = controller
    submitting.current = true; setBusy(true); setError('')
    try {
      const value = await setScheduleSettings(proposal, owner, controller.signal)
      if (controller.signal.aborted) return
      setSettings(value); setSelected(value.enabled); setProposal(null); setReason(''); setUncertain(false)
      setNotice(`정기 접수 ${label(value.change.enabled)} 변경을 확인했습니다. 현재 정기 접수는 ${label(value.enabled)}이며, 새 모델 평가는 ${value.live_enabled ? '허용' : '차단'} 상태입니다.`)
      onSaved()
    } catch (failure) {
      if (controller.signal.aborted) return
      if (failure instanceof OpsApiError && [401, 403].includes(failure.status)) onExpired()
      if (failure instanceof OpsApiError && failure.status === 409) {
        setProposal(null); setReason(''); setUncertain(false); setReload((value) => value + 1)
        setError('설정이 다른 요청에 의해 변경되었습니다. 최신 상태를 불러온 뒤 변경할 상태와 사유를 다시 확인하세요.')
      } else if (failure instanceof OpsApiError && failure.status === 400) {
        setProposal(null); setUncertain(false)
        setError('변경할 상태와 500자 이내의 변경 사유를 확인한 뒤 다시 제출하세요.')
      } else {
        setUncertain(true)
        setError(failure instanceof Error ? failure.message : '저장 결과를 확인하지 못했습니다.')
      }
    } finally {
      submitting.current = false
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  return <section aria-label="정기 접수 활성화 설정" className="space-y-4 rounded-xl border border-line bg-white p-4 text-sm sm:p-5">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><h2 className={styles.cardTitle}>정기 실행 활성화 설정</h2><p className="mt-1 max-w-3xl leading-6 text-ink-muted">정기 접수를 활성화할 때 새 모델 평가도 허용하도록 설정합니다. 예산과 정기 계획은 별도로 관리합니다.</p></div>
      <button type="button" className={styles.secondaryButton} disabled={loading || busy || proposal !== null} onClick={() => { setError(''); setNotice(''); setReload((value) => value + 1) }}>설정 새로고침</button>
    </div>
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {loading && <p role="status">정기 접수 설정을 불러오는 중…</p>}
    {!loading && settings && <>
      <dl className="grid gap-4 border-y border-line py-4 sm:grid-cols-2 sm:gap-6">
        <div><dt className="font-medium">정기 접수</dt><dd className="mt-2"><span className={workspaceTagClassName(settings.enabled ? 'ok' : 'muted')}>{label(settings.enabled)}</span><p className="mt-2 text-xs leading-5 text-ink-muted">승인된 계획의 새 평가 접수</p></dd></div>
        <div><dt className="font-medium">새 모델 평가</dt><dd className="mt-2"><span className={workspaceTagClassName(settings.live_enabled ? 'ok' : 'muted')}>{settings.live_enabled ? '서버에서 허용됨' : '서버에서 차단됨'}</span><p className="mt-2 text-xs leading-5 text-ink-muted">새 답변을 생성하는 유료 평가의 기본 허용 상태</p></dd></div>
      </dl>
      <details className="rounded-xl bg-surface-muted p-4" open={proposal ? true : undefined}>
        <summary className="cursor-pointer font-semibold" onClick={(event) => { if (proposal) event.preventDefault() }}>정기 접수 설정 변경</summary>
        <div className="mt-4">
      {!proposal ? <form className="grid max-w-3xl gap-4" onSubmit={(event) => { event.preventDefault(); review() }}>
        <div className="space-y-1">
        <label className="grid gap-1 font-medium">변경할 정기 접수 상태<select className="min-h-11 w-full rounded-xl border border-line bg-white px-3 font-normal" aria-describedby={`${helpId}-state`} value={selected ? 'enabled' : 'disabled'} onChange={(event) => setSelected(event.target.value === 'enabled')}>
          <option value="disabled">비활성 — 새 정기 평가 접수 중지</option><option value="enabled">활성 — 조건을 충족한 정기 평가 접수 허용</option>
        </select></label>
        <p id={`${helpId}-state`} className="text-xs leading-5 text-ink-muted">준비 중에는 비활성을 유지하세요. 활성화할 때 새 모델 평가도 허용하도록 설정하며 승인된 계획이 접수될 수 있습니다. 비활성화해도 이미 접수된 평가는 취소되지 않습니다.</p>
        </div>
        <div className="space-y-1">
        <label className="grid gap-1 font-medium"><span>정기 접수 변경 사유 <span aria-hidden="true" className="text-ink-muted">· 선택</span></span><textarea className="min-h-20 w-full rounded-xl border border-line bg-white p-3 font-normal" aria-describedby={`${helpId}-reason`} value={reason} onChange={(event) => setReason(event.target.value)} maxLength={500} /></label>
        <p id={`${helpId}-reason`} className="text-xs leading-5 text-ink-muted">선택 사항입니다. 입력하면 관리자 계정과 함께 변경 이력에 저장됩니다. 500자 이내로 적을 수 있습니다.</p>
        </div>
        <div><button type="submit" className={styles.primaryButton} disabled={selected === settings.enabled && !(selected && !settings.live_enabled)}>정기 접수 변경 내용 확인</button></div>
      </form> : <div className="space-y-3 rounded-xl border border-line bg-white p-4" aria-label="정기 접수 변경 확인">
        <p className="font-semibold">정기 접수: {label(settings.enabled)} → {label(proposal.enabled)}</p>
        <p>변경 사유: {proposal.reason || '입력하지 않음'}</p>
        <p>{proposal.enabled
          ? '새 모델 평가도 허용하도록 설정합니다. 서버 긴급 차단이 적용되어 있으면 차단 상태가 유지됩니다. 기존 승인 계획은 정기 처리기의 다음 확인부터 접수될 수 있으며, 실행기 설정과 예산 등 실행 조건도 충족해야 합니다.'
          : '새로운 정기 평가 접수를 중지합니다. 새 모델 평가 허용 상태는 유지하며, 이미 접수되었거나 실행 중인 평가는 취소되지 않습니다.'}</p>
        <p>이 저장은 예산이나 계획을 등록하지 않습니다. 관리자 계정과 입력한 변경 사유를 이력에 남깁니다.</p>
        {uncertain && <p className="text-amber-800">저장이 반영되었을 수 있습니다. 아래 버튼은 같은 요청 번호와 내용으로 결과를 재확인합니다. 확인 전에는 다른 변경을 제출하지 마세요.</p>}
        <div className="flex flex-wrap gap-3">
          <button type="button" className={styles.primaryButton} disabled={busy} onClick={() => void save()}>{busy ? '정기 접수 설정 저장 중…' : uncertain ? '같은 요청으로 저장 결과 재확인' : '확인한 정기 접수 설정 저장'}</button>
          <button type="button" className={styles.secondaryButton} disabled={busy || uncertain} onClick={() => setProposal(null)}>변경 내용 다시 작성</button>
        </div>
      </div>}
        </div>
      </details>
      <details className="border-t border-line pt-3">
        <summary className="cursor-pointer font-semibold">최근 정기 접수 설정 변경 이력 ({settings.changes.length}건)</summary>
        {settings.changes.length ? <ul className="mt-3 space-y-3">{settings.changes.map((change) => <li className="rounded border border-line p-3" key={change.request_id}>
          <p>버전 {change.revision} · {label(change.previous_enabled)} → {label(change.enabled)}</p>
          {change.reason && <p className="mt-1">{change.reason}</p>}
          <p className="mt-1 text-xs text-ink-muted">관리자 {change.actor} · {new Date(change.created_at).toLocaleString('ko-KR')}</p>
        </li>)}</ul> : <p className="mt-2 text-ink-muted">아직 관리자가 저장한 변경 이력이 없습니다.</p>}
      </details>
    </>}
  </section>
}
