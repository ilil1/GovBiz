import { useEffect, useRef, useState } from 'react'
import { createEvaluationPrompt, getDefaultEvaluationPrompt, getEvaluationPrompts, OpsApiError, type EvaluationPrompt } from '../../../data/ops/opsApi'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'

const field = 'min-h-11 w-full rounded-xl border border-line bg-white px-3 py-2 text-sm focus:outline-2 focus:outline-brand-primary'
const listRetryDelays = [3_000, 7_000, 15_000, 30_000]

export function PromptVersionPicker({ owner, value, disabled, onChange, onExpired }: {
  owner: string; value: string; disabled: boolean; onChange: (id: string) => void; onExpired: () => void
}) {
  const [prompts, setPrompts] = useState<EvaluationPrompt[]>([])
  const [error, setError] = useState('')
  const [listState, setListState] = useState<'loading' | 'retrying' | 'idle'>('loading')
  const loading = listState !== 'idle'
  const [saving, setSaving] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [name, setName] = useState('')
  const [text, setText] = useState('')
  const [reload, setReload] = useState(0)
  const [defaultOpen, setDefaultOpen] = useState(false)
  const [defaultPrompt, setDefaultPrompt] = useState<{ text: string; sha256: string } | null>(null)
  const [defaultError, setDefaultError] = useState('')
  const [defaultLoading, setDefaultLoading] = useState(false)
  const [defaultRetry, setDefaultRetry] = useState(0)
  const expiry = useRef(onExpired); expiry.current = onExpired
  const mounted = useRef(true)
  const createDetails = useRef<HTMLDetailsElement>(null)
  const promptText = useRef<HTMLTextAreaElement>(null)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => {
    const controller = new AbortController()
    let timer: number | undefined
    const load = async (attempt: number) => {
      setListState('loading'); setError('')
      try {
        const result = await getEvaluationPrompts(controller.signal)
        if (controller.signal.aborted) return
        setPrompts(result.prompts)
        setUncertain(false)
      } catch (reason) {
        if (controller.signal.aborted) return
        if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
        else if (reason instanceof OpsApiError && [0, 502, 503, 504].includes(reason.status)) {
          const delay = listRetryDelays[attempt]
          if (delay !== undefined) {
            setListState('retrying')
            timer = window.setTimeout(() => void load(attempt + 1), delay)
            return
          }
          setError('프롬프트 버전 목록을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.')
        } else setError(reason instanceof Error ? reason.message : '프롬프트 버전을 불러오지 못했습니다.')
      }
      setListState('idle')
    }
    void load(0)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [reload])
  useEffect(() => {
    if (!defaultOpen || value) return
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
  }, [defaultOpen, value, defaultRetry])
  const save = async () => {
    if (loading || saving || uncertain || !name.trim() || !text.trim()) return
    setSaving(true); setError('')
    try {
      const result = await createEvaluationPrompt(name, text, owner)
      if (!mounted.current) return
      setPrompts((items) => [result, ...items.filter((item) => item.id !== result.id)])
      onChange(result.id); setName(''); setText('')
    } catch (reason) {
      if (!mounted.current) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else if (reason instanceof OpsApiError && reason.status >= 400 && reason.status < 500) setError(reason.message)
      else {
        setUncertain(true)
        setError('프롬프트 등록 결과를 확인하지 못했습니다. 중복 등록을 피하려면 목록을 다시 불러와 확인하세요.')
      }
    } finally { if (mounted.current) setSaving(false) }
  }
  const selected = prompts.find((item) => item.id === value)
  return <section aria-label="평가 프롬프트" className="grid min-w-0 gap-3 rounded-xl border border-line p-4 text-sm md:col-span-2">
    <label className="grid gap-2 font-semibold">평가 프롬프트 버전
      <select className={field} value={value} disabled={disabled || saving} onChange={(event) => { setDefaultOpen(false); onChange(event.target.value) }}>
        <option value="">기본 프롬프트</option>
        {value && !selected && <option value={value}>선택한 프롬프트 확인 중</option>}
        {prompts.map((prompt) => <option value={prompt.id} key={prompt.id}>{prompt.name} · {prompt.source === 'langfuse' ? `Langfuse v${prompt.version}` : '기존 DB 버전'} · {prompt.sha256.slice(0, 8)}</option>)}
      </select>
    </label>
    <p className="text-ink-muted">새 버전은 Langfuse에 등록됩니다. 같은 평가 자료와 모델에서 지침을 바꿔 비교할 수 있으며, 저장한 버전의 내용은 변경할 수 없습니다.</p>
    {listState === 'loading' && <p role="status">프롬프트 버전을 불러오고 있습니다.</p>}
    {listState === 'retrying' && <p role="status">프롬프트 목록을 불러오지 못해 잠시 후 자동으로 다시 조회합니다.</p>}
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {(listState === 'retrying' || error) && <button type="button" className={`${styles.secondaryButton} justify-self-start`} onClick={() => setReload((value) => value + 1)}>목록 다시 불러오기</button>}
    {!value && <details onToggle={(event) => setDefaultOpen(event.currentTarget.open)}><summary className="cursor-pointer font-semibold">기본 프롬프트 내용 보기</summary>
      {defaultLoading && <p role="status" className="mt-2">기본 프롬프트를 불러오고 있습니다.</p>}
      {defaultError && <div role="alert" className="mt-2"><p className="text-red-700">{defaultError}</p><button type="button" className={styles.secondaryButton} onClick={() => setDefaultRetry((value) => value + 1)}>기본 프롬프트 다시 불러오기</button></div>}
      {defaultPrompt && <><p className="mt-2 whitespace-pre-wrap break-words">{defaultPrompt.text}</p><p className="mt-2 break-all text-xs text-ink-muted">SHA-256: {defaultPrompt.sha256}</p><button type="button" className={`${styles.secondaryButton} mt-3`} disabled={disabled || saving} onClick={() => { setName('기본 프롬프트 복사'); setText(defaultPrompt.text); if (createDetails.current) createDetails.current.open = true; promptText.current?.focus() }}>기본 프롬프트로 새 버전 작성</button></>}
    </details>}
    {selected && <details><summary className="cursor-pointer font-semibold">선택한 프롬프트 내용 보기</summary><p className="mt-2 whitespace-pre-wrap break-words">{selected.text}</p><p className="mt-2 break-all text-xs text-ink-muted">SHA-256: {selected.sha256}</p><button type="button" className={`${styles.secondaryButton} mt-3`} disabled={disabled || saving} onClick={() => { setName(selected.name); setText(selected.text); if (createDetails.current) createDetails.current.open = true; promptText.current?.focus() }}>이 버전으로 새 버전 작성</button></details>}
    <details ref={createDetails}><summary className="cursor-pointer font-semibold">새 프롬프트 버전 등록</summary>
      <div className="mt-3 grid gap-3">
        <label className="grid gap-2 font-semibold">버전 이름<input className={field} value={name} maxLength={150} disabled={disabled || saving} onChange={(event) => setName(event.target.value)} /></label>
        <label className="grid gap-2 font-semibold">프롬프트 본문<textarea ref={promptText} className={field} rows={6} value={text} maxLength={12000} disabled={disabled || saving} onChange={(event) => setText(event.target.value)} /></label>
        <button type="button" className={`${styles.secondaryButton} justify-self-start`} disabled={disabled || loading || saving || uncertain || !name.trim() || !text.trim()} onClick={() => void save()}>{saving ? '등록 중…' : '프롬프트 버전 등록'}</button>
      </div>
    </details>
  </section>
}
