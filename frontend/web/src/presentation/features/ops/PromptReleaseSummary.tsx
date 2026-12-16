import type { ReactNode } from 'react'
import { Link } from 'react-router'
import type { ProductionPrompt } from '../../../data/ops/opsApi'
import { PromptVersionHeading, PromptVersionId, PromptVersionInfo, PromptVersionRow } from './PromptVersionList'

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

export function PromptReleaseSummary({ release, environment, historical = false, action }: {
  release: Release; environment: string; historical?: boolean; action: ReactNode
}) {
  const description = sourceDescription(release)
  const version = release.version ? `운영 v${release.version}` : '서비스 기본값'
  const time = release.created_at && <time dateTime={release.created_at}>{new Date(release.created_at).toLocaleString('ko-KR')}</time>
  const origin = release.restored_version !== null
    ? release.restored_version ? `운영 v${release.restored_version} 복원` : '기본값 복원'
    : release.source === 'direct' ? '직접 적용' : release.evaluation_version ? `평가 v${release.evaluation_version} 승인` : '최초 등록'
  const info = <PromptVersionInfo storage={release.version ? 'Langfuse' : '서비스 내장'} promptId={release.prompt_id}>
    <h4 className="mb-2 font-semibold">운영 적용 정보</h4>
    {historical && <div className="mb-2 flex flex-wrap gap-x-5 gap-y-2 leading-6 [overflow-wrap:anywhere]">
      <p><span className="text-ink-muted">적용자</span> {release.actor || '기록 없음'}</p>
      <p><span className="text-ink-muted">변경 사유</span> {release.reason || '기록 없음'}</p>
      {release.run_id && <Link to={`/ops/evaluations/${release.run_id}`} className="font-semibold text-brand-primary underline underline-offset-4">
        {version} 승인 평가 보기
      </Link>}
    </div>}
    <dl className="grid gap-x-5 gap-y-3 @min-[56rem]/release:grid-cols-2">
      <div><dt className="text-ink-muted">적용 환경</dt><dd>{environment}</dd></div>
      {!!release.evaluation_version && <PromptVersionId label={`원본 평가 v${release.evaluation_version} ID`} id={release.source_prompt_id} />}
      {!!release.previous_version && <PromptVersionId label={`이전 운영 v${release.previous_version} ID`} id={release.previous_prompt_id} />}
      {!!release.restored_version && <PromptVersionId label={`복원한 운영 v${release.restored_version} ID`} id={release.restored_prompt_id} />}
    </dl>
  </PromptVersionInfo>
  return <PromptVersionRow label={historical ? version : '현재 운영 프롬프트'} action={action} text={release.text} info={info}>
    <div className={historical ? '' : 'grid min-w-0 items-center gap-4 @min-[50rem]/release:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)] @min-[50rem]/release:gap-7'}>
      <div className="min-w-0">
        <PromptVersionHeading version={historical ? version : `${version} 사용 중`} name={release.name} highlighted={!historical}
          source={historical ? origin : undefined} date={historical ? release.created_at : undefined} />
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
  </PromptVersionRow>
}
