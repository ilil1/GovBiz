import { useState } from 'react'
import { Link } from 'react-router'
import { evaluationPromptLabel, useDefaultEvaluationPrompt, useEvaluationPrompts } from './useEvaluationPrompts'
import type { EvaluationPrompt } from '../../../data/ops/opsApi'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'

const field = 'min-h-11 w-full rounded-xl border border-line bg-white px-3 py-2 text-sm focus:outline-2 focus:outline-brand-primary'

export function PromptListStatus({ listState, error, retry }: Pick<ReturnType<typeof useEvaluationPrompts>, 'listState' | 'error' | 'retry'>) {
  return <>
    {listState === 'loading' && <p role="status">프롬프트 버전을 불러오고 있습니다.</p>}
    {listState === 'retrying' && <p role="status">프롬프트 목록을 불러오지 못해 잠시 후 자동으로 다시 조회합니다.</p>}
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {(listState === 'retrying' || error) && <button type="button" className={`${styles.secondaryButton} justify-self-start`} onClick={retry}>목록 다시 불러오기</button>}
  </>
}

export function DefaultPromptStatus({ error, retry }: Pick<ReturnType<typeof useDefaultEvaluationPrompt>, 'error' | 'retry'>) {
  return error ? <div role="alert" className="mt-2">
    <p className="text-red-700">{error}</p>
    <button type="button" className={styles.secondaryButton} onClick={retry}>기본 프롬프트 다시 불러오기</button>
  </div> : <p role="status" className="mt-2">기본 프롬프트를 불러오고 있습니다.</p>
}

export function PromptPreview({ prompt, onExpired, onCopy, disabled }: {
  prompt?: EvaluationPrompt; onExpired: () => void; onCopy?: (text: string) => void; disabled?: boolean
}) {
  const [open, setOpen] = useState(false)
  const base = useDefaultEvaluationPrompt(!prompt && open, onExpired)
  const body = prompt ?? base.prompt
  return <details onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className={onCopy ? 'cursor-pointer font-semibold text-brand-primary' : 'cursor-pointer font-semibold'}>
      {onCopy ? '본문 보기' : prompt ? '선택한 프롬프트 내용 보기' : '기본 프롬프트 내용 보기'}
    </summary>
    {open && !body && <DefaultPromptStatus {...base} />}
    {body && <div className="mt-3 grid min-w-0 gap-3">
      {onCopy && prompt && <p className="break-all text-ink-muted">ID <code>{prompt.id}</code></p>}
      <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-xl bg-surface-muted p-4 font-sans leading-6 [overflow-wrap:anywhere]">{body.text}</pre>
      <p className="break-all text-xs text-ink-muted">SHA-256: {body.sha256}</p>
      {onCopy && <button type="button" className={`${styles.secondaryButton} justify-self-start`} disabled={disabled} onClick={() => onCopy(body.text)}>
        {prompt ? '이 버전으로 새 버전 작성' : '기본 프롬프트로 새 버전 작성'}
      </button>}
    </div>}
  </details>
}

export function PromptVersionPicker({ value, disabled, onChange, onExpired }: {
  value: string; disabled: boolean; onChange: (id: string) => void; onExpired: () => void
}) {
  const list = useEvaluationPrompts(onExpired)
  const { prompts } = list
  const selected = prompts.find((item) => item.id === value)
  return <section aria-label="평가 프롬프트" className="grid min-w-0 gap-3 rounded-xl border border-line p-4 text-sm md:col-span-2">
    <label className="grid min-w-0 gap-2 font-semibold">평가 프롬프트 버전
      <select className={field} value={value} disabled={disabled} onChange={(event) => onChange(event.target.value)}>
        <option value="">기본 프롬프트</option>
        {value && !selected && <option value={value}>{list.listState === 'idle' ? '선택한 프롬프트를 목록에서 찾을 수 없음' : '선택한 프롬프트 확인 중'}</option>}
        {prompts.map((prompt) => <option value={prompt.id} key={prompt.id}>{evaluationPromptLabel(prompt)}</option>)}
      </select>
    </label>
    <PromptListStatus {...list} />
    <div className="flex min-w-0 flex-wrap items-start justify-between gap-3">
      <div className="min-w-0 flex-1 basis-60">
        {(!value || selected) && <PromptPreview key={value} prompt={selected} onExpired={onExpired} />}
      </div>
      {!disabled && <Link className="font-semibold text-brand-primary underline underline-offset-4" to="/ops/prompts">프롬프트 관리로 이동</Link>}
    </div>
  </section>
}
