import { useEffect, useRef, useState } from 'react'
import { getDefaultEvaluationPrompt, getEvaluationPrompts, OpsApiError, type EvaluationPrompt } from '../../../data/ops/opsApi'

const listRetryDelays = [3_000, 7_000, 15_000, 30_000]

export function evaluationPromptLabel(prompt: EvaluationPrompt) {
  const version = prompt.source === 'langfuse' ? `평가 v${prompt.version}` : '기존 DB 버전'
  return `${prompt.name} · ${version} · ID ${prompt.id.slice(0, 8)}`
}

export function useDefaultEvaluationPrompt(enabled: boolean, onExpired: () => void) {
  const [prompt, setPrompt] = useState<Awaited<ReturnType<typeof getDefaultEvaluationPrompt>>>()
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const expiry = useRef(onExpired); expiry.current = onExpired
  useEffect(() => {
    setPrompt(undefined); setError('')
    if (!enabled) return
    const controller = new AbortController()
    getDefaultEvaluationPrompt(controller.signal).then((result) => {
      if (!controller.signal.aborted) setPrompt(result)
    }).catch((reason) => {
      if (controller.signal.aborted) return
      if (reason instanceof OpsApiError && [401, 403].includes(reason.status)) expiry.current()
      else setError('기본 프롬프트를 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.')
    })
    return () => controller.abort()
  }, [enabled, reload])
  return { prompt, error, retry: () => setReload((value) => value + 1) }
}

export function useEvaluationPrompts(onExpired: () => void) {
  const [prompts, setPrompts] = useState<EvaluationPrompt[]>([])
  const [error, setError] = useState('')
  const [listState, setListState] = useState<'loading' | 'retrying' | 'idle'>('loading')
  const [reload, setReload] = useState(0)
  const expiry = useRef(onExpired); expiry.current = onExpired
  useEffect(() => {
    const controller = new AbortController()
    let timer: number | undefined
    const load = async (attempt: number) => {
      setListState('loading'); setError('')
      try {
        const result = await getEvaluationPrompts(controller.signal)
        if (controller.signal.aborted) return
        setPrompts(result.prompts)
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
  const retry = () => { setPrompts([]); setListState('loading'); setReload((value) => value + 1) }
  const add = (prompt: EvaluationPrompt) => setPrompts((items) => [prompt, ...items.filter((item) => item.id !== prompt.id)])
  return { prompts, listState, error, ready: listState === 'idle' && !error, retry, add }
}
