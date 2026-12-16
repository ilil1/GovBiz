import { useEffect, useRef, useState } from 'react'
import { createEvaluationPrompt, OpsApiError, type EvaluationPrompt, type ProductionPrompt } from '../../../data/ops/opsApi'
import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { ProductionPromptPanel } from './ProductionPromptPanel'
import { DefaultPromptStatus, PromptListStatus } from './PromptVersionPicker'
import { PromptListSection, PromptVersionHeading, PromptVersionInfo, PromptVersionList, PromptVersionRow } from './PromptVersionList'
import { useDefaultEvaluationPrompt, useEvaluationPrompts } from './useEvaluationPrompts'
import { PromptComparison } from './PromptComparison'
import { PromptFields, type PromptDraft } from './PromptEditor'

type Props = { owner: string; onExpired: () => void }

export function PromptManagementPage({ owner, onExpired }: Props) {
  return <>
    <WorkspacePageHeader title="프롬프트 관리" />
    <div className={styles.content}>
      <ProductionPromptPanel owner={owner} onExpired={onExpired}>
        {(releases) => <EvaluationPromptLibrary owner={owner} onExpired={onExpired} releases={releases} />}
      </ProductionPromptPanel>
    </div>
  </>
}

function EvaluationPromptLibrary({ owner, onExpired, releases }: Props & { releases: ProductionPrompt['release'][] }) {
  const list = useEvaluationPrompts(onExpired)
  const { prompts, ready, retry, add } = list
  const [draft, setDraft] = useState<PromptDraft>()
  const [saving, setSaving] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [comparing, setComparing] = useState(false)
  const mounted = useRef(true)
  const active = releases[0]
  const canCompare = prompts.length > 0 || !!active?.version
  const canSave = ready && !saving && !uncertain && !!draft?.name.trim() && !!draft.text.trim()
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const editing = !!draft

  function start(name = '', text = '') {
    setNotice(''); setError(''); setComparing(false)
    setDraft({ name, text })
  }
  async function save() {
    if (!draft || !canSave) return
    setSaving(true); setError('')
    try {
      const result = await createEvaluationPrompt(draft.name.trim(), draft.text, owner)
      if (!mounted.current) return
      add(result); setDraft(undefined)
      setNotice(`평가 v${result.version} 등록 완료 · 새 평가에서 ‘${result.name}’을 선택할 수 있습니다.`)
    } catch (reason) {
      if (!mounted.current) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) onExpired()
      else if (reason instanceof OpsApiError && reason.status >= 400 && reason.status < 500) setError(reason.message)
      else {
        setUncertain(true)
        setError('프롬프트 등록 결과를 확인하지 못했습니다. 중복 등록을 피하려면 목록을 다시 불러와 확인하세요.')
      }
    } finally { if (mounted.current) setSaving(false) }
  }
  function reload() {
    setUncertain(false); setError(''); setNotice('')
    retry()
  }

  const toolbar = <>
    {ready && !uncertain && <button type="button" className={styles.secondaryButton} disabled={saving} onClick={reload}>목록 새로고침</button>}
    <button type="button" className={styles.secondaryButton} aria-expanded={comparing} disabled={editing || (!comparing && !canCompare)} onClick={() => setComparing(!comparing)}>
      {comparing ? '버전 비교 닫기' : '버전 비교'}
    </button>
    <button type="button" disabled={editing || uncertain} className={styles.primaryButton} onClick={() => start()}>새 평가 버전 등록</button>
  </>
  return <PromptListSection title="평가용 프롬프트" count={ready ? prompts.length + 1 : undefined} controls={toolbar}>
    <PromptListStatus {...list} />
    {notice && <p role="status" className="font-semibold text-brand-primary">{notice}</p>}
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {uncertain && <button type="button" className={`${styles.secondaryButton} self-start`} onClick={reload}>목록 다시 불러오기</button>}
    {comparing && <PromptComparison key={active?.version} releases={releases} prompts={prompts} onExpired={onExpired} />}
    {draft && <form aria-label="새 평가 버전 등록" className="grid min-w-0 gap-4 rounded-xl bg-surface-muted p-4" onSubmit={(event) => { event.preventDefault(); void save() }}>
      <div>
        <h3 className="text-base font-bold">새 평가 프롬프트 작성</h3>
        <p className="mt-1 leading-6 text-ink-muted">평가용 버전으로 저장합니다. 현재 공고 답변은 바뀌지 않습니다.</p>
      </div>
      <PromptFields draft={draft} onChange={setDraft} disabled={saving} />
      <div className="flex flex-wrap items-center justify-end gap-2">
        <span className="mr-auto text-ink-muted">{draft.text.length.toLocaleString('ko-KR')} / 12,000자</span>
        <button type="button" className={styles.secondaryButton} disabled={saving} onClick={() => { setDraft(undefined); if (!uncertain) setError('') }}>취소</button>
        <button type="submit" className={styles.primaryButton} disabled={!canSave}>{saving ? '등록 중…' : '프롬프트 버전 등록'}</button>
      </div>
    </form>}
    <PromptVersionList label="평가 프롬프트 버전 목록">
      <EvaluationVersionRow onExpired={onExpired} onCopy={start} disabled={editing || uncertain} />
      {prompts.map((prompt) => <EvaluationVersionRow key={prompt.id} prompt={prompt} onExpired={onExpired}
        onCopy={start} disabled={editing || uncertain} current={active?.source_prompt_id === prompt.id
          && active.evaluation_version === prompt.version && active.sha256 === prompt.sha256} />)}
    </PromptVersionList>
  </PromptListSection>
}

function EvaluationVersionRow({ prompt, current, disabled, onExpired, onCopy }: {
  prompt?: EvaluationPrompt; current?: boolean; disabled: boolean; onExpired: () => void; onCopy: (name: string, text: string) => void
}) {
  const [request, setRequest] = useState<'preview' | 'copy'>()
  const base = useDefaultEvaluationPrompt(!prompt && !!request, onExpired)
  const body = prompt ?? base.prompt
  const version = !prompt ? '내장' : prompt.source === 'langfuse' ? `평가 v${prompt.version}` : '기존 DB 버전'
  const name = prompt?.name ?? '기본 프롬프트'
  const source = !prompt ? '서비스 내장' : prompt.source === 'langfuse' ? 'Langfuse' : '기존 DB'
  const copyName = prompt?.name ?? '기본 프롬프트 복사'

  // 내장 본문은 사용자가 조회하거나 복사를 선택한 시점에만 요청한다.
  useEffect(() => {
    if (request !== 'copy' || (!disabled && !body && !base.error)) return
    setRequest('preview')
    if (!disabled && body) onCopy(copyName, body.text)
  }, [request, disabled, body, base.error, copyName, onCopy])

  const action = <button type="button" className={styles.secondaryButton} disabled={disabled || request === 'copy' || !!base.error}
    onClick={() => body ? onCopy(copyName, body.text) : setRequest('copy')}>
    <svg aria-hidden="true" className="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round">
      <rect x="8" y="8" width="13" height="13" rx="2" /><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3" />
    </svg>
    복사해 작성
  </button>
  return <PromptVersionRow label={`${version} · ${name}`} action={action} text={body?.text}
    onOpen={() => { if (!prompt && !request) setRequest('preview') }}
    status={request && !body && <DefaultPromptStatus {...base} />}
    info={body && <PromptVersionInfo label="저장 위치" value={source} identifiers={prompt ? [[`${version} ID`, prompt.id]] : []} hash={body.sha256} />}>
    <PromptVersionHeading version={version} name={name} highlighted={current} source={current ? '현재 운영 원본' : undefined} date={prompt?.created_at} />
  </PromptVersionRow>
}
