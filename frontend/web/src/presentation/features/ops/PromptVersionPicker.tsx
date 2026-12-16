import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'
import { evaluationPromptLabel, useEvaluationPrompts } from './useEvaluationPrompts'
import { getDefaultEvaluationPrompt, OpsApiError } from '../../../data/ops/opsApi'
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

export function DefaultPromptPreview({ onExpired, onCopy }: { onExpired: () => void; onCopy?: (text: string) => void }) {
  const [defaultOpen, setDefaultOpen] = useState(false)
  const [defaultPrompt, setDefaultPrompt] = useState<{ text: string; sha256: string } | null>(null)
  const [defaultError, setDefaultError] = useState('')
  const [defaultLoading, setDefaultLoading] = useState(false)
  const [defaultRetry, setDefaultRetry] = useState(0)
  const expiry = useRef(onExpired); expiry.current = onExpired
  useEffect(() => {
    if (!defaultOpen) return
    const controller = new AbortController()
    setDefaultPrompt(null); setDefaultError(''); setDefaultLoading(true)
    getDefaultEvaluationPrompt(controller.signal).then((result) => {
      if (!controller.signal.aborted) setDefaultPrompt(result)
    }).catch((reason) => {
      if (controller.signal.aborted) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else setDefaultError('기본 프롬프트를 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.')
    }).finally(() => { if (!controller.signal.aborted) setDefaultLoading(false) })
    return () => controller.abort()
  }, [defaultOpen, defaultRetry])
  return <details onToggle={(event) => setDefaultOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold">기본 프롬프트 내용 보기</summary>
    {defaultLoading && <p role="status" className="mt-2">기본 프롬프트를 불러오고 있습니다.</p>}
    {defaultError && <div role="alert" className="mt-2"><p className="text-red-700">{defaultError}</p><button type="button" className={styles.secondaryButton} onClick={() => setDefaultRetry((value) => value + 1)}>기본 프롬프트 다시 불러오기</button></div>}
    {defaultPrompt && <>
      <p className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap break-words">{defaultPrompt.text}</p>
      <p className="mt-2 break-all text-xs text-ink-muted">SHA-256: {defaultPrompt.sha256}</p>
      {onCopy && <button type="button" className={`${styles.secondaryButton} mt-3`} onClick={() => onCopy(defaultPrompt.text)}>기본 프롬프트로 새 버전 작성</button>}
    </>}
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
        {!value && <DefaultPromptPreview onExpired={onExpired} />}
        {selected && <details key={selected.id}>
          <summary className="cursor-pointer font-semibold">선택한 프롬프트 내용 보기</summary>
          <p className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap break-words">{selected.text}</p>
          <p className="mt-2 break-all text-xs text-ink-muted">SHA-256: {selected.sha256}</p>
        </details>}
      </div>
      {!disabled && <Link className="font-semibold text-brand-primary underline underline-offset-4" to="/ops/prompts">프롬프트 관리로 이동</Link>}
    </div>
  </section>
}
