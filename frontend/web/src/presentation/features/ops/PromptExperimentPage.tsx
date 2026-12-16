import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { browseSupportProgramsApi } from '../../../data/api/supportProgramCatalogApi'
import {
  getEvaluationPrompts, getExperiment, getExperiments, getExperimentSource, OpsApiError,
  previewExperiment, startExperiment, type EvaluationPrompt, type ExperimentResult, type ExperimentSelection,
} from '../../../data/ops/opsApi'
import { defaultProgramSelectionFilters } from '../../shared/support-program/catalogSearchParams'
import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { createRequestId } from './requestId'

type Catalog = Awaited<ReturnType<typeof browseSupportProgramsApi>>
type Source = Awaited<ReturnType<typeof getExperimentSource>> & { key: string }
type Preview = { plan: Awaited<ReturnType<typeof previewExperiment>>; selection: ExperimentSelection; requestId: string }
const field = 'min-h-11 w-full rounded-xl border border-line bg-white px-3 py-2 text-sm font-normal focus:outline-2 focus:outline-brand-primary'
const link = 'font-semibold text-brand-primary underline underline-offset-4'
const muted = 'text-sm leading-6 text-ink-muted'
const format = (n: number) => n.toLocaleString('ko-KR')
const label = (p: { name: string; version?: number; sha256: string }) => p.name + (p.version ? ' v' + p.version : '') + ' · ' + p.sha256.slice(0, 8)
const metrics: Record<string, string> = {
  status_match: '답변 상태 일치율', citation_recall: '필수 근거 인용률',
  semantic_faithfulness: '근거 충실도', semantic_answer_relevancy: '질문 관련성',
  facts: '핵심 조건 충족률', violations: '금지 주장 위반율 ↓',
}
const winners: Record<string, string> = { before: '변경 전 우세', after: '변경 후 우세', tie: '동률', uncertain: '판정 불일치' }
const states: Record<string, string> = {
  REQUESTED: '접수', QUEUED: '대기', RUNNING: '진행 중', COMPLETED: '완료', FAILED: '실패', CRASHED: '중단',
  CANCELLING: '취소 중', CANCELLED: '취소', RESULT_ERROR: '결과 오류',
}

const types = { fact: '사실 확인', eligibility: '신청 자격', reasoning: '복합 조건', insufficient: '근거 부족' }
const rejection: Record<string, string> = {
  FORMAT: '문항 형식 오류', INCOMPLETE: '4문항 구성 불가', DUPLICATE: '중복 질문',
  RUBRIC: '핵심 조건 또는 금지 주장 오류', EVIDENCE: '원문 인용 불일치', REASONING: '복합 근거 부족',
  CHECK_FAILED: 'AI 검증 미통과',
}
const preparationError: Record<string, string> = {
  GENERATION_FAILED: '문항 생성 또는 검증 도중 실행이 중단됐습니다.',
  INVALID_RESULT: '생성 결과와 호출 기록을 확인할 수 없습니다.',
  NO_VALID_DOCUMENT: '4문항 모두 검증을 통과한 공고가 없습니다.',
  RELEASE_CHANGED: '평가 코드가 변경되어 기존 실행 조건을 사용할 수 없습니다.',
  PUBLICATION_FAILED: '검증된 문항을 등록하거나 비교 평가를 접수하지 못했습니다.',
}

function Materials({ documents }: { documents: NonNullable<ExperimentResult['plan']['materials']> }) {
  const accepted = documents.filter((d) => !d.error).length
  return <section className="grid gap-3" aria-label="문항 검증 결과">
    <h3 className="font-semibold">문항 검증 · 공고 {accepted}개 통과 · {documents.length - accepted}개 제외</h3>
    {documents.map((doc) => <details key={doc.url} className="rounded-xl border border-line p-4">
      <summary className="cursor-pointer text-sm font-semibold">{doc.title} · {doc.error ? '제외 · ' + (rejection[doc.error] ?? '검증 실패') : '4문항 통과'}</summary>
      <p className="my-3 text-sm"><a className={link} href={doc.url} target="_blank" rel="noreferrer">공식 원문</a></p>
      {doc.questions.map((q) => <article key={q.type} className="grid gap-2 border-t border-line py-4 text-sm leading-6">
        <h4 className="font-semibold">{types[q.type]} · {q.question}</h4>
        <p><strong>기대 답변</strong>　{q.answer}</p>
        <p><strong>핵심 조건</strong>　{q.facts.join(' / ')}</p>
        <p><strong>금지 주장</strong>　{q.forbidden.join(' / ')}</p>
        <div className="grid gap-1 rounded-xl bg-surface-muted p-3">
          <strong>원문 근거</strong>
          {q.evidence.length ? q.evidence.map((e) => <blockquote key={e.quote} className="whitespace-pre-wrap break-words">문단 {e.chunk + 1} · {e.quote}</blockquote>)
            : <p>본문에서 답을 확인할 수 없어 인용을 요구하지 않습니다.</p>}
        </div>
      </article>)}
    </details>)}
  </section>
}

function Report({ result }: { result: ExperimentResult }) {
  const { plan, pairs, wins, cases } = result
  if (!pairs.length && plan.preparation_calls) {
    return <section className={styles.card} aria-label="평가 문항 준비">
      <h2 className={styles.cardTitle}>AI 문항 생성·검증 · {plan.preparation_error ? '중단' : '진행 중'}</h2>
      <p className="font-semibold">{plan.prompts.map(label).join(' → ')}</p>
      {plan.preparation_error
        ? <p role="alert">{preparationError[plan.preparation_error] ?? '문항 준비에 실패했습니다.'} 프롬프트 비교는 실행하지 않았습니다.</p>
        : <p className={muted} role="status">공고 {plan.sources.length}개 · 생성·검증 호출 {plan.preparation_calls_used ?? 0}회 / 최대 {plan.preparation_calls}회. 검증을 마치면 두 프롬프트를 자동으로 비교합니다.</p>}
      {plan.materials && <Materials documents={plan.materials} />}
    </section>
  }
  const percent = (v: number | null) => v === null ? '—' : (v * 100).toFixed(1) + '%'
  return <section className={styles.card} aria-label="자동 비교 결과">
    <h2 className={styles.cardTitle}>자동 비교 · {states[result.state]} ({result.complete}/{pairs.length}쌍 완료)</h2>
    <p className="font-semibold">{plan.prompts.map(label).join(' → ')}</p>
    <p className={muted}>공고 {plan.materials ? plan.materials.filter((doc) => !doc.error).length : plan.sources.length}개 · {plan.cases}문항 × {plan.repeats}회 · 답변 {plan.model} · 판정 {plan.judge_model}</p>
    {wins ? <>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">{Object.entries(wins).map(([key, count]) =>
        <div key={key} className="rounded-xl bg-surface-muted p-4"><p className={muted}>{winners[key]}</p><strong className="text-xl">{count}건</strong></div>)}</div>
      <div className="overflow-x-auto">
        <table className="w-full whitespace-nowrap text-right text-sm tabular-nums">
          <thead><tr>{['지표', '변경 전', '변경 후', '변화', '측정 / 전체'].map((k) => <th className="p-3 first:text-left" key={k}>{k}</th>)}</tr></thead>
          <tbody>{result.metrics.map((m) => <tr key={m.key} className="border-t border-line">
            <th className="p-3 text-left">{metrics[m.key]}</th><td className="p-3">{percent(m.before)}</td><td className="p-3">{percent(m.after)}</td>
            <td className="p-3 font-semibold">{m.delta === null ? '—' : (m.delta > 0 ? '+' : '') + (m.delta * 100).toFixed(1) + '%p'}</td>
            <td className="p-3">{m.measured} / {m.total}</td></tr>)}</tbody>
        </table>
      </div>
      <p className={muted}>답변 순서를 바꿔 두 번 판정했습니다. 핵심 조건과 금지 주장은 두 판정이 일치한 항목만, 나머지 지표는 양쪽 모두 측정된 문항만 비교합니다. 위반율은 낮을수록 좋습니다.</p>
    </> : <p role="status" className={muted}>{result.state === 'FAILED' ? '중단되거나 실패한 평가가 있어 전체 비교 점수를 표시하지 않습니다.' : '두 실행이 모두 완료된 쌍을 확인하고 있습니다. 이 화면을 닫아도 평가는 계속됩니다.'}</p>}
    {plan.materials && <Materials documents={plan.materials} />}
    <details><summary className="cursor-pointer font-semibold">{plan.materials ? '실행 기록' : '공고 원문과 실행 기록'}</summary>
      {!plan.materials && <ul className="my-3 grid gap-2">{plan.sources.map((s) => <li key={s.source}><a className={link} href={s.url} target="_blank" rel="noreferrer">{s.title}</a></li>)}</ul>}
      {pairs.map((pair, i) => <div key={pair.before} className="grid gap-2 border-t border-line py-3 text-sm">
        <p className="flex flex-wrap gap-3"><strong>자료 {Math.floor(i / plan.repeats) + 1} · {pair.repeat}회차</strong>
          {[pair.before, pair.after].map((id, index) => <Link key={id} className={link} to={'/ops/evaluations/' + id}>
            {index === 0 ? '변경 전' : '변경 후'} · {states[pair.statuses[index]]} {pair.errors[index]}</Link>)}</p>
        {cases.filter((c) => c.pair === i).map((c) => <p key={c.case_id}>{c.case_id} · {c.question} · <strong>{winners[c.winner]}</strong></p>)}
      </div>)}
    </details>
    <p className={muted}>자동 평가 결과입니다. 사람의 문항별 검토, 승인, 비교 기준 지정은 평가 이력에서 별도로 진행할 수 있습니다.</p>
  </section>
}

export function PromptExperimentPage({ owner, liveEnabled, onExpired }: { owner: string; liveEnabled: boolean; onExpired: () => void }) {
  const [params, setParams] = useSearchParams()
  const selected = params.get('id')
  const [history, setHistory] = useState<Awaited<ReturnType<typeof getExperiments>>>()
  const [result, setResult] = useState<ExperimentResult>()
  const [prompts, setPrompts] = useState<EvaluationPrompt[]>([])
  const [query, setQuery] = useState('')
  const [catalog, setCatalog] = useState<Catalog>()
  const [sources, setSources] = useState<Source[]>([])
  const [before, setBefore] = useState('')
  const [after, setAfter] = useState('')
  const [model, setModel] = useState('')
  const [judge, setJudge] = useState('')
  const [repeats, setRepeats] = useState(1)
  const [preview, setPreview] = useState<Preview>()
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const loading = useRef<AbortController | null>(null)
  const fail = useCallback((err: unknown) => {
    if (err instanceof OpsApiError && [401, 403].includes(err.status)) onExpired()
    else setError(err instanceof OpsApiError ? err.message : '요청을 처리하지 못했습니다. 잠시 후 다시 시도하세요.')
  }, [onExpired])

  useEffect(() => {
    const c = new AbortController()
    const failed = (err: unknown) => { if (!c.signal.aborted) fail(err) }
    getExperiments(c.signal).then((data) => {
      if (c.signal.aborted) return
      setHistory(data)
      setModel((old) => old || data.models[0] || '')
      setJudge((old) => old || data.models[1] || data.models[0] || '')
    }).catch(failed)
    if (!selected) getEvaluationPrompts(c.signal).then((data) => { if (!c.signal.aborted) setPrompts(data.prompts) }).catch(failed)
    let timer: ReturnType<typeof setTimeout>
    if (selected) {
      const poll = () => getExperiment(selected, c.signal).then((data) => {
        if (c.signal.aborted) return
        setResult(data)
        if (data.state === 'RUNNING' || data.pairs.some((pair) => pair.statuses.some((s) => ['REQUESTED', 'QUEUED', 'RUNNING', 'CANCELLING'].includes(s)))) timer = setTimeout(poll, 5000)
      }).catch(failed)
      void poll()
    }
    return () => { c.abort(); clearTimeout(timer); loading.current?.abort() }
  }, [selected, owner, fail])

  function reset() {
    setPreview(undefined)
    setConfirmed(false)
    setError('')
  }

  async function load(mode: 'search' | 'auto' | 'single', entry?: Catalog['programs'][number]) {
    const controller = new AbortController()
    loading.current = controller
    const { signal } = controller
    reset()
    setNotice('')
    const found = [...sources]
    let skipped = 0
    try {
      setBusy('공고 조회 중')
      for (let page = 1; page <= 3 && found.length < 15; page++) {
        const data = entry ? null : await browseSupportProgramsApi({ ...defaultProgramSelectionFilters, keyword: query.trim(), page }, signal)
        if (mode === 'search') {
          if (data) setCatalog(data)
          return
        }
        for (const p of entry ? [entry] : data?.programs ?? []) {
          const key = p.sourceCode + ':' + p.id
          if (found.some((s) => s.key === key)) continue
          setBusy('공고 본문 조회 중 · ' + found.length + '/15')
          try {
            const item = await getExperimentSource(p.sourceCode, p.id, owner, signal)
            if (signal.aborted) return
            if (found.some((s) => s.url === item.url || s.sha256 === item.sha256)) { skipped++; continue }
            found.push({ ...item, key })
            setSources([...found])
            if (found.length === 15) break
          } catch (err) {
            if (signal.aborted || entry || !(err instanceof OpsApiError) || err.status !== 400) throw err
            skipped++
          }
        }
        if (!data || page >= data.totalPages) break
      }
      setNotice('공고 ' + found.length + '개 선택 · 원문 확인 불가, 중복 또는 본문 길이 제한으로 ' + skipped + '개 제외')
    } catch (err) {
      if (!signal.aborted) fail(err)
    } finally { setBusy(''); loading.current = null }
  }

  async function prepare() {
    reset()
    setBusy('한도 계산 중')
    try {
      const selection = { sources: sources.map((s) => s.token), model, judge_model: judge, before: before || null, after: after || null, repeats }
      setPreview({ selection, plan: await previewExperiment(selection, owner), requestId: createRequestId() })
    } catch (err) { fail(err) } finally { setBusy('') }
  }

  async function start() {
    if (!confirmed || !preview || busy || !liveEnabled) return
    setError('')
    setBusy('접수 중')
    try {
      const data = await startExperiment({ ...preview.selection, request_id: preview.requestId, plan_hash: preview.plan.plan_hash, confirm_paid_run: true }, owner)
      reset()
      setResult(data)
      setParams({ id: data.id })
    } catch (err) { fail(err) } finally { setBusy('') }
  }

  const promptOptions = <><option value="">기본 프롬프트</option>{prompts.map((p) => <option key={p.id} value={p.id}>{label(p)}</option>)}</>
  const modelOptions = history?.models.map((m) => <option key={m}>{m}</option>)
  return <>
    <WorkspacePageHeader title="프롬프트 비교" />
    <div className={styles.content}>
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex min-w-0 flex-1 items-center gap-3 text-sm font-semibold"><span className="shrink-0">내 실험</span>
          <select className={field} disabled={!!busy} value={selected ?? ''} onChange={(e) => { reset(); setParams(e.target.value ? { id: e.target.value } : {}) }}>
            <option value="">새 비교</option>
            {history?.experiments.map((e) => <option key={e.id} value={e.id}>{new Date(e.created_at).toLocaleString('ko-KR')} · {e.prompts.join(' → ')}</option>)}
          </select>
        </label>
        {selected && <Link className={styles.secondaryButton} to="/ops/experiments">새 비교</Link>}
      </div>
      {selected ? result?.id === selected ? <Report result={result} /> : !error && <p role="status">결과 조회 중…</p> : <>
        <section className={styles.card}>
          <h2 className={styles.cardTitle}>1. 실제 공고 선택 · {sources.length}개 · 최대 {sources.length * 4}문항</h2>
          <p className={muted}>최신 검색 결과 30개에서 최대 15개를 선택합니다. 공고를 가져올 때는 첨부파일을 제외한 본문만 확인하며 AI를 호출하지 않습니다.</p>
          <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); if (!busy) void load('search') }}>
            <input className={field + ' min-w-40 flex-1'} aria-label="공고 검색어" placeholder="전체 공고 또는 키워드" maxLength={100} value={query} disabled={!!busy} onChange={(e) => { setQuery(e.target.value); setCatalog(undefined) }} />
            <button className={styles.secondaryButton} disabled={!!busy || sources.length >= 15}>직접 찾기</button>
            <button type="button" className={styles.primaryButton} disabled={!!busy || sources.length >= 15} onClick={() => void load('auto')}>공고 자동 선택</button>
            {loading.current && <button type="button" className={styles.secondaryButton} onClick={() => loading.current?.abort()}>가져오기 중지</button>}
          </form>
          {catalog && <ul className="grid max-h-72 gap-2 overflow-y-auto rounded-xl bg-surface-muted p-3">
            {!catalog.programs.length && <li>일치하는 공고가 없습니다.</li>}
            {catalog.programs.map((p) => <li key={p.sourceCode + p.id} className="flex items-center justify-between gap-3 text-sm">
              {p.title}<button className={styles.secondaryButton + ' shrink-0'} disabled={!!busy || sources.length >= 15 || sources.some((s) => s.key === p.sourceCode + ':' + p.id)} onClick={() => void load('single', p)}>공고 추가</button>
            </li>)}
          </ul>}
          {notice && <p role="status" className={muted}>{notice}</p>}
          {sources.map((s) => <div className="flex items-start justify-between gap-3 border-t border-line pt-3 text-sm" key={s.key}>
            <div className="grid gap-1"><a className={link} href={s.url} target="_blank" rel="noreferrer">{s.title}</a>
              <span className={muted}>본문 {format(s.characters)}자</span></div>
            <button className={link + ' shrink-0'} disabled={!!busy} onClick={() => { reset(); setNotice(''); setSources(sources.filter((v) => v !== s)) }}>제외</button>
          </div>)}
        </section>
        <section className={styles.card}>
          <h2 className={styles.cardTitle}>2. 변경 전후 비교 조건</h2>
          <p className={muted}>실행을 승인하면 답변 모델이 공고별로 사실 확인, 신청 자격, 복합 조건, 근거 부족 질문을 하나씩 만듭니다. 인용문을 원문과 대조한 뒤 판정 모델이 질문과 기대 답변, 핵심 조건, 금지 주장, 근거를 검증합니다.</p>
          <p className={muted}>4문항이 모두 통과한 공고만 사용합니다. 두 프롬프트와 모든 반복 회차에 같은 문항을 적용합니다. <Link className={link} to="/ops/prompts">프롬프트 관리</Link></p>
          <fieldset disabled={!!busy} onChange={reset} className="grid gap-4 text-sm font-semibold sm:grid-cols-2">
            <label>변경 전<select className={field} value={before} onChange={(e) => setBefore(e.target.value)}>{promptOptions}</select></label>
            <label>변경 후<select className={field} value={after} onChange={(e) => setAfter(e.target.value)}>{promptOptions}</select></label>
            <label>답변 모델<select className={field} value={model} onChange={(e) => setModel(e.target.value)}>{modelOptions}</select></label>
            <label>판정 모델<select className={field} value={judge} onChange={(e) => setJudge(e.target.value)}>{modelOptions}</select></label>
            <label>반복 횟수<select className={field} value={repeats} onChange={(e) => setRepeats(Number(e.target.value))}>{[1, 2, 3].map((n) => <option value={n} key={n}>{n}회</option>)}</select></label>
          </fieldset>
          {judge && judge === model && <p className={muted}>답변과 판정에 같은 모델을 사용합니다. 자기 답변을 선호할 가능성이 있습니다.</p>}
          {before === after && <p className={muted}>비교할 프롬프트 두 개를 다르게 선택하세요.</p>}
          <button className={styles.secondaryButton + ' self-start'} disabled={!!busy || !sources.length || before === after || !model || !judge} onClick={prepare}>예상 사용량 확인</button>
        </section>
        {preview && <section className={styles.card}>
          <h2 className={styles.cardTitle}>3. 유료 실행 확인</h2>
          <p>{preview.plan.prompts.map(label).join(' → ')} · 최대 자료 {preview.plan.datasets}개 · {preview.plan.cases}문항 × {repeats}회</p>
          <p className="rounded-xl bg-brand-soft p-4 font-semibold">최대 {format(preview.plan.usage.calls)}회 호출 · 입력 {format(preview.plan.usage.input_tokens)}토큰 · 출력 {format(preview.plan.usage.output_tokens)}토큰</p>
          <p className={muted}>문항 생성·검증은 공고별로 최대 2회씩 총 {preview.plan.preparation_calls}회이며 위 한도에 포함됩니다. 비교에서 제외되는 공고도 이미 진행한 호출에는 비용이 발생합니다.</p>
          <p className={muted}>공고 제목과 본문, 생성 문항과 채점 기준, 프롬프트 및 답변을 OpenAI에 전송합니다. 문항별 점수는 Langfuse에 기록합니다. <Link className={link} to="/ops/budget">예산 관리</Link></p>
          {liveEnabled ? <label className="flex items-center gap-2 text-sm font-semibold"><input type="checkbox" disabled={!!busy} checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />전송 내용과 최대 사용량을 확인하고 유료 실행에 동의합니다.</label>
            : <p>새 답변 생성이 비활성화되어 있습니다.</p>}
          <button className={styles.primaryButton + ' self-start'} onClick={start} disabled={!confirmed || !!busy || !liveEnabled}>자동 비교 시작</button>
        </section>}
      </>}
      {busy && <p role="status">{busy}</p>}
      {error && <p className="rounded-xl border border-line p-4 text-sm text-red-700" role="alert">{error}</p>}
    </div>
  </>
}
