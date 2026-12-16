import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'
import { createEvaluationPrompt, OpsApiError, type ProductionPrompt } from '../../../data/ops/opsApi'
import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'
import { ProductionPromptPanel } from './ProductionPromptPanel'
import { DefaultPromptPreview, PromptListStatus } from './PromptVersionPicker'
import { useEvaluationPrompts } from './useEvaluationPrompts'
import { PromptComparison } from './PromptComparison'

type Props = { owner: string; onExpired: () => void }
type Draft = { name: string; text: string }

const field = 'min-h-11 w-full rounded-xl border border-line bg-white px-3 py-2 font-normal focus:outline-2 focus:outline-brand-primary'

export function PromptManagementPage({ owner, onExpired }: Props) {
  return <>
    <WorkspacePageHeader title="프롬프트 관리" actions={<Link className={styles.secondaryButton} to="/ops/evaluations/new">새 평가 만들기</Link>} />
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
  const [draft, setDraft] = useState<Draft>()
  const [saving, setSaving] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [comparing, setComparing] = useState(false)
  const mounted = useRef(true)
  const nameInput = useRef<HTMLInputElement>(null)
  const bodyInput = useRef<HTMLTextAreaElement>(null)
  const active = releases[0]
  const canSave = ready && !saving && !uncertain && !!draft?.name.trim() && !!draft.text.trim()
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const editing = !!draft
  useEffect(() => {
    if (editing) (bodyInput.current?.value ? bodyInput.current : nameInput.current)?.focus()
  }, [editing])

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

  return <section aria-label="평가용 프롬프트" className={`${styles.card} min-w-0 text-sm`}>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="flex items-center gap-2">
        <h2 className={styles.cardTitle}>평가용 프롬프트</h2>
        {ready && <span className={workspaceTagClassName('muted')}>{prompts.length}개</span>}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {ready && !uncertain && <button type="button" className={styles.secondaryButton} disabled={saving} onClick={reload}>목록 새로고침</button>}
        <button type="button" className={styles.secondaryButton} aria-expanded={comparing} disabled={editing || (!comparing && releases.length + prompts.length < 2)} onClick={() => setComparing(!comparing)}>
          {comparing ? '버전 비교 닫기' : '버전 비교'}
        </button>
        {!editing && <button type="button" disabled={uncertain} className={styles.primaryButton} onClick={() => start()}>새 프롬프트 버전 등록</button>}
      </div>
    </div>
    <PromptListStatus {...list} />
    {notice && <p role="status" className="font-semibold text-brand-primary">{notice}</p>}
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {uncertain && <button type="button" className={`${styles.secondaryButton} self-start`} onClick={reload}>목록 다시 불러오기</button>}
    {comparing && <PromptComparison key={active?.version} releases={releases} prompts={prompts} />}
    {draft && <form aria-label="새 프롬프트 버전 등록" className="grid min-w-0 gap-4 rounded-xl bg-surface-muted p-4" onSubmit={(event) => { event.preventDefault(); void save() }}>
      <div>
        <h3 className="font-bold">새 프롬프트 버전 등록</h3>
        <p className="mt-1 leading-6 text-ink-muted">Langfuse에 평가용 버전으로 저장합니다. 운영 반영은 평가 이력에서 최종 승인 후 진행합니다.</p>
      </div>
      <label className="grid gap-2 font-semibold">버전 이름
        <input ref={nameInput} required className={field} value={draft.name} maxLength={150} disabled={saving} onChange={(event) => setDraft({ ...draft, name: event.target.value })} />
      </label>
      <label className="grid gap-2 font-semibold">프롬프트 본문
        <textarea ref={bodyInput} required className={`${field} leading-6`} rows={8} value={draft.text} maxLength={12000} disabled={saving} onChange={(event) => setDraft({ ...draft, text: event.target.value })} />
      </label>
      <div className="flex flex-wrap items-center justify-end gap-2">
        <span className="mr-auto text-ink-muted">{draft.text.length.toLocaleString('ko-KR')} / 12,000자</span>
        <button type="button" className={styles.secondaryButton} disabled={saving} onClick={() => { setDraft(undefined); if (!uncertain) setError('') }}>취소</button>
        <button type="submit" className={styles.primaryButton} disabled={!canSave}>{saving ? '등록 중…' : '프롬프트 버전 등록'}</button>
      </div>
    </form>}
    <DefaultPromptPreview onExpired={onExpired} onCopy={editing || uncertain ? undefined : (text) => start('기본 프롬프트 복사', text)} />
    {ready && prompts.length === 0 && <p className="rounded-xl bg-surface-muted p-4 text-ink-muted">등록된 평가용 프롬프트가 없습니다.</p>}
    {prompts.length > 0 && <ul className="max-h-[38rem] divide-y divide-line overflow-y-auto rounded-xl border border-line" aria-label="평가 프롬프트 버전 목록">
      {prompts.map((prompt) => <li className="grid min-w-0 gap-2 p-4" key={prompt.id}>
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
          <span className={workspaceTagClassName('info')}>{prompt.source === 'langfuse' ? `평가 v${prompt.version}` : '기존 DB 버전'}</span>
          <strong className="[overflow-wrap:anywhere]">{prompt.name}</strong>
          {active?.source_prompt_id === prompt.id && active.evaluation_version === prompt.version && active.sha256 === prompt.sha256 && <span className={workspaceTagClassName('ok')}>현재 운영 원본</span>}
          <time className="text-ink-muted sm:ml-auto" dateTime={prompt.created_at}>{new Date(prompt.created_at).toLocaleString('ko-KR')}</time>
        </div>
        <details>
          <summary className="cursor-pointer font-semibold text-brand-primary">본문 보기</summary>
          <div className="mt-3 grid min-w-0 gap-3">
            <p className="break-all text-ink-muted">ID <code>{prompt.id}</code></p>
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-xl bg-surface-muted p-4 font-sans leading-6 [overflow-wrap:anywhere]">{prompt.text}</pre>
            <p className="break-all text-xs text-ink-muted">SHA-256: {prompt.sha256}</p>
            <button type="button" className={`${styles.secondaryButton} justify-self-start`} disabled={editing || uncertain} onClick={() => start(prompt.name, prompt.text)}>이 버전으로 새 버전 작성</button>
          </div>
        </details>
      </li>)}
    </ul>}
  </section>
}
