import { type ReactNode, useId, useState } from 'react'
import { Link } from 'react-router'
import type { ProductionPrompt } from '../../../data/ops/opsApi'

type Release = ProductionPrompt['release']

function sourceDescription(release: Release) {
  if (!release.version) return '아직 운영 버전을 등록하지 않아 서비스 기본값을 사용합니다.'
  if (release.restored_version === 0) return '서비스 기본값으로 복원했습니다.'
  if (release.restored_version) {
    const origin = release.source === 'direct' ? '직접 작성한 본문' : release.evaluation_version ? `평가 v${release.evaluation_version} 본문` : '본문'
    return `운영 v${release.restored_version}의 ${origin}을 복원했습니다.`
  }
  if (release.source === 'direct') return '평가를 거치지 않고 운영에서 직접 적용했습니다.'
  if (release.evaluation_version) return `평가 v${release.evaluation_version}에서 승인한 본문을 그대로 적용했습니다.`
  return ''
}

function ReleaseIdentifiers({ release, environment }: { release: Release; environment: string }) {
  const rows: [string, string | null | undefined][] = []
  if (release.version) rows.push([`운영 v${release.version} ID`, release.prompt_id])
  if (release.evaluation_version) rows.push([`원본 평가 v${release.evaluation_version} ID`, release.source_prompt_id])
  if (release.previous_version) rows.push([`이전 운영 v${release.previous_version} ID`, release.previous_prompt_id])
  if (release.restored_version) rows.push([`복원한 운영 v${release.restored_version} ID`, release.restored_prompt_id])
  rows.push(['본문 해시 (SHA-256)', release.sha256])
  return <dl className="grid min-w-0 gap-x-5 gap-y-3 rounded-xl bg-canvas p-4 text-sm @min-[56rem]/release:grid-cols-2">
    <div><dt className="text-ink-muted">적용 환경</dt><dd>{environment}</dd></div>
    {rows.map(([title, value]) => <div key={title} className="min-w-0">
      <dt className="text-ink-muted">{title}</dt>
      <dd className="select-all break-all">{value ? <code className="text-[0.8125rem]">{value}</code> : '확인 불가'}</dd>
    </div>)}
  </dl>
}

const disclosure = 'inline-flex min-h-10 cursor-pointer items-center gap-1.5 rounded-lg px-2.5 font-semibold hover:bg-surface-muted aria-expanded:bg-brand-soft aria-expanded:text-brand-hover focus-visible:outline-2 focus-visible:outline-brand-primary'

export function PromptReleaseSummary({ release, environment, historical = false, action }: {
  release: Release; environment: string; historical?: boolean; action: ReactNode
}) {
  const [open, setOpen] = useState<'body' | 'info'>()
  const id = useId()
  const description = sourceDescription(release)
  const version = release.version ? `운영 v${release.version}` : '서비스 기본값'
  const time = release.created_at && <time dateTime={release.created_at}>{new Date(release.created_at).toLocaleString('ko-KR')}</time>
  const origin = release.restored_version !== null
    ? release.restored_version ? `운영 v${release.restored_version} 복원` : '기본값 복원'
    : release.source === 'direct' ? '직접 적용' : release.evaluation_version ? `평가 v${release.evaluation_version} 승인` : '최초 등록'
  return <article aria-label={historical ? version : '현재 운영 프롬프트'} className="@container/release min-w-0 text-sm">
    <div className={historical ? '' : 'grid min-w-0 items-center gap-4 @min-[50rem]/release:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)] @min-[50rem]/release:gap-7'}>
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <span className={`shrink-0 rounded-lg px-2.5 py-1 font-bold tabular-nums ${historical ? 'bg-surface-muted text-ink-muted' : 'bg-brand-soft text-brand-hover'}`}>{version}{!historical && ' 사용 중'}</span>
          <h3 className={`font-bold tracking-[-0.03em] [overflow-wrap:anywhere] ${historical ? 'text-sm' : 'text-lg'}`}>{release.name}</h3>
          {historical && <>
            <span className="text-ink-muted">{origin}</span>
            <span className="text-ink-muted @min-[36rem]/release:ml-auto">{time}</span>
          </>}
        </div>
        {description && !historical && <div className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 leading-6 [word-break:keep-all]">
          <p className="text-ink-muted">{description}</p>
          {release.run_id && <Link to={`/ops/evaluations/${release.run_id}`}
            aria-label="현재 운영 버전을 승인한 평가 보기"
            className="rounded-sm font-semibold text-brand-primary underline underline-offset-4 hover:text-brand-hover focus-visible:outline-2 focus-visible:outline-brand-primary">
            승인 평가 보기
          </Link>}
        </div>}
      </div>
      {time && !historical && <dl className="grid min-w-0 grid-cols-2 gap-x-4 gap-y-3 border-line leading-5 [overflow-wrap:anywhere] @min-[26rem]/release:grid-cols-[1.5fr_1fr_1fr] @min-[50rem]/release:border-l @min-[50rem]/release:pl-7">
        <div className="col-span-full @min-[26rem]/release:col-span-1">
          <dt className="text-ink-muted">적용 일시</dt>
          <dd className="mt-1 font-semibold tabular-nums">{time}</dd>
        </div>
        <div><dt className="text-ink-muted">적용자</dt><dd className="mt-1 font-semibold">{release.actor || '기록 없음'}</dd></div>
        <div><dt className="text-ink-muted">{release.previous_version ? '이전 버전' : '적용 유형'}</dt><dd className="mt-1 font-semibold">{release.previous_version ? `운영 v${release.previous_version}` : '최초 등록'}</dd></div>
        <div className="col-span-full flex min-w-0 items-baseline gap-3">
          <dt className="shrink-0 text-ink-muted">변경 사유</dt><dd className="whitespace-pre-wrap">{release.reason || '기록 없음'}</dd>
        </div>
      </dl>}
    </div>
    <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 @max-[21rem]/release:gap-x-1 @max-[21rem]/release:[&_svg]:hidden @max-[21rem]/release:[&_button]:px-2">
      <button type="button" className={`${disclosure} -ml-2.5`} aria-controls={id + '-body'} aria-expanded={open === 'body'}
        onClick={() => setOpen(open === 'body' ? undefined : 'body')}>
        <svg aria-hidden="true" className="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round"><path d="M6 3h8l5 5v13H5V3zM14 3v6h5M8 13h8M8 17h6" /></svg>
        {open === 'body' ? '본문 접기' : '본문 보기'}
      </button>
      <button type="button" className={disclosure} aria-controls={id + '-info'} aria-expanded={open === 'info'}
        onClick={() => setOpen(open === 'info' ? undefined : 'info')}>
        <svg aria-hidden="true" className="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="M10 3 6 21M18 3l-4 18M4 9h17M3 15h17" /></svg>
        {open === 'info' ? '버전 정보 접기' : '버전 정보'}
      </button>
      <div className="ml-auto">{action}</div>
    </div>
    <div id={id + '-body'} hidden={open !== 'body'} className="mt-2 rounded-xl bg-canvas p-4">
      <pre tabIndex={0} className="max-h-72 max-w-[80ch] overflow-auto whitespace-pre-wrap font-sans leading-6 [overflow-wrap:anywhere] focus-visible:outline-2 focus-visible:outline-brand-primary">{release.text}</pre>
    </div>
    <div id={id + '-info'} hidden={open !== 'info'} className="mt-2">
      {historical && <div className="mb-2 flex flex-wrap gap-x-5 gap-y-2 leading-6 [overflow-wrap:anywhere]">
        <p><span className="text-ink-muted">적용자</span> {release.actor || '기록 없음'}</p>
        <p><span className="text-ink-muted">변경 사유</span> {release.reason || '기록 없음'}</p>
        {release.run_id && <Link to={`/ops/evaluations/${release.run_id}`} className="font-semibold text-brand-primary underline underline-offset-4">
          {version} 승인 평가 보기
        </Link>}
      </div>}
      <ReleaseIdentifiers release={release} environment={environment} />
    </div>
  </article>
}
