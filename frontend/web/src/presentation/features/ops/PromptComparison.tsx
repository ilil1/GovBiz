import { useState } from 'react'
import type { EvaluationPrompt, ProductionPrompt } from '../../../data/ops/opsApi'
import { workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'
import { DefaultPromptStatus } from './PromptVersionPicker'
import { evaluationPromptLabel, useDefaultEvaluationPrompt } from './useEvaluationPrompts'

type Version = { key: string; label: string; text?: string }
const defaultKey = 'evaluation-default'

// 공통 단어를 순서대로 맞춰 중간에 한 문장을 넣어도 뒤의 본문은 변경으로 표시하지 않는다.
function differences(before: string, after: string) {
  let left = before.split(/(\s+)/u)
  let right = after.split(/(\s+)/u)
  // 긴 지시문은 줄 단위로 비교해 표의 크기를 제한한다.
  if (left.length * right.length > 1_000_000) {
    left = before.split(/(?<=\n)/u)
    right = after.split(/(?<=\n)/u)
  }
  let start = 0
  let endA = left.length
  let endB = right.length
  while (start < endA && start < endB && left[start] === right[start]) start++
  while (endA > start && endB > start && left[endA - 1] === right[endB - 1]) { endA--; endB-- }
  const rows = endA - start
  const cols = endB - start
  const common: [number, number][] = []
  if (rows && cols && (rows + 1) * (cols + 1) <= 1_000_000) {
    const lengths = Array.from({ length: rows + 1 }, () => new Uint16Array(cols + 1))
    for (let i = rows - 1; i >= 0; i--) {
      for (let j = cols - 1; j >= 0; j--) {
        lengths[i][j] = left[start + i] === right[start + j]
          ? lengths[i + 1][j + 1] + 1 : Math.max(lengths[i + 1][j], lengths[i][j + 1])
      }
    }
    let i = 0
    let j = 0
    while (i < rows && j < cols) {
      if (left[start + i] === right[start + j]) {
        common.push([start + i, start + j])
        i++; j++
      } else if (lengths[i + 1][j] >= lengths[i][j + 1]) i++
      else j++
    }
  }
  function highlight(tokens: string[], side: 0 | 1, end: number) {
    const parts = []
    let from = start
    let plain = 0
    for (const match of [...common.map((pair) => pair[side]), end]) {
      if (match > from) {
        const change = tokens.slice(from, match).join('')
        parts.push(tokens.slice(plain, from).join(''), side === 0
          ? <del key={from} className="bg-red-100 text-red-900 no-underline">{change}</del>
          : <ins key={from} className="bg-green-100 text-green-900 no-underline">{change}</ins>)
        plain = match
      }
      from = match + 1
    }
    parts.push(tokens.slice(plain).join(''))
    return parts
  }
  return [highlight(left, 0, endA), highlight(right, 1, endB)]
}

const bodyStyle = 'min-w-0 whitespace-pre-wrap rounded-xl bg-white p-4 font-sans leading-6 [overflow-wrap:anywhere]'

export function PromptDraftComparison({ active, draft }: {
  active: ProductionPrompt['release']; draft: { name: string; text: string }
}) {
  const [before, after] = differences(active.text, draft.text)
  return <div className="grid max-h-[44vh] min-w-0 gap-3 overflow-y-auto md:grid-cols-2">
    <div className="grid min-w-0 content-start gap-2">
      <h4 className="font-semibold [overflow-wrap:anywhere]">현재 {active.version ? `운영 v${active.version}` : '서비스 기본값'} · {active.name}</h4>
      <pre className={bodyStyle}>{before}</pre>
    </div>
    <div className="grid min-w-0 content-start gap-2">
      <h4 className="font-semibold text-brand-hover [overflow-wrap:anywhere]">새 운영 버전 · {draft.name}</h4>
      <pre className={bodyStyle}>{after}</pre>
    </div>
  </div>
}

export function PromptComparison({ releases, prompts, onExpired }: {
  releases: ProductionPrompt['release'][]; prompts?: EvaluationPrompt[]; onExpired: () => void
}) {
  const versions: Version[] = [
    ...releases.map((item, index) => ({
      key: `production-${item.version}`, text: item.text,
      label: `${item.version ? `운영 v${item.version}` : '서비스 기본값'}${index === 0 ? ' (현재)' : ''} · ${item.name}`,
    })),
    ...(prompts ?? []).map((item) => ({ key: item.id, text: item.text, label: evaluationPromptLabel(item) })),
  ]
  // 최초 운영 등록 전에는 서비스 기본값이 이미 같은 지시문을 가리킨다.
  if (releases[0]?.version !== 0) versions.push({ key: defaultKey, label: '기본 프롬프트' })
  const [left, setLeft] = useState(versions[0]?.key)
  const [right, setRight] = useState(prompts?.find((p) => p.id !== left)?.id ?? versions[1]?.key)
  const base = useDefaultEvaluationPrompt(left === defaultKey || right === defaultKey, onExpired)
  const before = versions.find((item) => item.key === left)
  const after = versions.find((item) => item.key === right)
  const beforeText = before?.key === defaultKey ? base.prompt?.text : before?.text
  const afterText = after?.key === defaultKey ? base.prompt?.text : after?.text
  const same = beforeText !== undefined && beforeText === afterText
  const diff = beforeText !== undefined && afterText !== undefined && !same ? differences(beforeText, afterText) : null
  const column = (item: Version | undefined, index: 0 | 1, select: (value: string) => void) =>
    <div className="grid min-w-0 content-start gap-2">
      <label className="grid min-w-0 gap-2 font-semibold">{index === 0 ? '기준 버전' : '비교할 버전'}
        <select className="min-h-11 w-full min-w-0 rounded-xl border border-line bg-white px-3" value={item?.key ?? ''} onChange={(event) => {
          const key = event.target.value
          if (index === 0 && key === right) setRight(left)
          if (index === 1 && key === left) setLeft(right)
          select(key)
        }}>
          <option value="" disabled>버전을 선택해 주세요</option>
          {versions.map((v) => <option key={v.key} value={v.key}>{v.label}</option>)}
        </select>
      </label>
      {item && (item.key === defaultKey && !base.prompt
        ? <DefaultPromptStatus {...base} />
        : <pre className={bodyStyle}>{diff?.[index] ?? (index === 0 ? beforeText : afterText)}</pre>)}
    </div>
  return <section aria-label="프롬프트 본문 비교" className="grid min-w-0 gap-3 rounded-xl bg-surface-muted p-4">
    <div className="flex flex-wrap items-center gap-3">
      <h3 className="font-bold">프롬프트 본문 비교</h3>
      {same && <span className={workspaceTagClassName('ok')}>본문 동일</span>}
    </div>
    <div className="grid max-h-[65vh] min-w-0 gap-3 overflow-y-auto md:grid-cols-2">
      {column(before, 0, setLeft)}
      {column(after, 1, setRight)}
    </div>
  </section>
}
