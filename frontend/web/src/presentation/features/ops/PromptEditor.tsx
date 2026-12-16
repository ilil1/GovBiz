import { useEffect, useRef, useState } from 'react'
import type { ProductionPrompt } from '../../../data/ops/opsApi'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { PromptDraftComparison } from './PromptComparison'

export type PromptDraft = { name: string; text: string }
export type DirectDraft = PromptDraft & { mode: 'new' | 'edit' }
const field = 'min-h-11 w-full rounded-xl border border-line bg-white px-3 py-2 font-normal focus:outline-2 focus:outline-brand-primary'

export function PromptFields({ draft, onChange, disabled }: {
  draft: PromptDraft; onChange: (value: PromptDraft) => void; disabled: boolean
}) {
  const name = useRef<HTMLInputElement>(null)
  const text = useRef<HTMLTextAreaElement>(null)
  useEffect(() => { (text.current?.value ? text.current : name.current)?.focus() }, [])
  return <>
    <label className="grid min-w-0 gap-2 font-semibold">버전 이름
      <input ref={name} required className={field} value={draft.name} maxLength={150} disabled={disabled}
        onChange={(event) => onChange({ ...draft, name: event.target.value })} />
    </label>
    <label className="grid min-w-0 gap-2 font-semibold">프롬프트 본문
      <textarea ref={text} required className={`${field} leading-6`} rows={8} value={draft.text} maxLength={12000} disabled={disabled}
        onChange={(event) => onChange({ ...draft, text: event.target.value })} />
    </label>
  </>
}

export function DirectPromptEditor({ active, environment, draft, onChange, onCancel, onConfirm, busy, blocked }: {
  active: ProductionPrompt['release']; environment: string; draft: DirectDraft; onChange: (value: DirectDraft) => void
  onCancel: () => void; onConfirm: (reason: string) => void; busy: boolean; blocked: boolean
}) {
  const [review, setReview] = useState(false)
  const [reason, setReason] = useState('')
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { if (review) heading.current?.focus() }, [review])
  const same = active.text === draft.text
  const title = draft.mode === 'new' ? '새 운영 프롬프트 작성' : '현재 운영 프롬프트 수정'
  return <section aria-label={title} className="grid min-w-0 gap-4 rounded-xl bg-surface-muted p-4 text-sm">
    <div>
      <h3 ref={heading} tabIndex={-1} className="scroll-mt-28 text-base font-bold focus:outline-none">{review ? '운영 적용 전 변경 내용 확인' : title}</h3>
      <p className="mt-1 leading-6 text-ink-muted [word-break:keep-all]">
        {review ? `확정하면 ${environment}에서 다음 공고 답변부터 새 프롬프트를 사용합니다.` : '평가 없이 새 운영 버전으로 적용합니다. 확정 전까지 현재 버전을 유지합니다.'}
      </p>
    </div>
    {review ? <>
      <PromptDraftComparison active={active} draft={draft} />
      <label className="grid min-w-0 gap-2 font-semibold">변경 사유
        <textarea className={field} required maxLength={300} rows={2} disabled={busy} value={reason}
          placeholder="변경한 이유를 입력해 주세요." onChange={(event) => setReason(event.target.value)} />
      </label>
    </> : <>
      <PromptFields draft={draft} disabled={busy} onChange={(value) => onChange({ ...value, mode: draft.mode })} />
      {same && <p className="text-ink-muted">현재 운영 중인 본문과 같습니다. 본문을 수정하면 새 버전으로 적용할 수 있습니다.</p>}
    </>}
    <div className="flex flex-wrap items-center justify-end gap-2">
      {!review && <span className="mr-auto text-ink-muted">{draft.text.length.toLocaleString('ko-KR')} / 12,000자</span>}
      <button type="button" disabled={busy} className={styles.secondaryButton} onClick={onCancel}>취소</button>
      {review ? <>
        <button type="button" disabled={busy} className={styles.secondaryButton} onClick={() => setReview(false)}>다시 수정</button>
        <button type="button" className={styles.primaryButton} disabled={busy || blocked || !reason.trim() || same}
          onClick={() => onConfirm(reason.trim())}>{busy ? '적용 중…' : '운영 적용 확정'}</button>
      </> : <button type="button" className={styles.primaryButton} disabled={!draft.name.trim() || !draft.text.trim() || same || blocked}
        onClick={() => setReview(true)}>변경 내용 확인</button>}
    </div>
  </section>
}
