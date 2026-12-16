import { type ReactNode, useId, useState } from 'react'
import { workspacePageStyles as styles, workspaceTagClassName } from '../../shared/workspace/WorkspacePage.styles'

export function PromptListSection({ title, count, controls, children }: {
  title: string; count?: number; controls?: ReactNode; children: ReactNode
}) {
  return <section aria-label={title} className={`${styles.card} min-w-0 text-sm`}>
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
      <h2 className={styles.cardTitle}>{title}</h2>
      {count !== undefined && <span className={workspaceTagClassName('muted')}>{count}개</span>}
      {controls && <div className="ml-auto flex flex-wrap items-center gap-2 max-[520px]:w-full max-[520px]:[&>button]:grow max-[520px]:[&>button]:px-2">
        {controls}
      </div>}
    </div>
    {children}
  </section>
}

export function PromptVersionList({ label, children }: { label: string; children: ReactNode }) {
  return <ul aria-label={label} className="max-h-[38rem] divide-y divide-line overflow-y-auto rounded-xl border border-line [scrollbar-gutter:stable]">{children}</ul>
}

export function PromptVersionHeading({ version, name, highlighted, source, date }: {
  version: string; name: string; highlighted?: boolean; source?: string; date?: string | null
}) {
  return <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
    <span className={`shrink-0 rounded-lg px-2.5 py-1 font-bold tabular-nums ${highlighted ? 'bg-brand-soft text-brand-hover' : 'bg-surface-muted text-ink-muted'}`}>{version}</span>
    <h3 className={`font-bold tracking-[-0.03em] [overflow-wrap:anywhere] ${highlighted ? 'text-lg' : 'text-sm'}`}>{name}</h3>
    {source && <span className={highlighted ? 'font-semibold text-brand-hover' : 'text-ink-muted'}>{source}</span>}
    {date && <time className="text-ink-muted @min-[36rem]/release:ml-auto" dateTime={date}>{new Date(date).toLocaleString('ko-KR')}</time>}
  </div>
}

export function PromptVersionId({ label, id, missing = '확인 불가' }: {
  label: string; id?: string | null; missing?: string
}) {
  return <div className="min-w-0">
    <dt className="text-ink-muted">{label}</dt>
    <dd className="select-all break-all">{id ? <code className="text-[0.8125rem]">{id}</code> : missing}</dd>
  </div>
}

export function PromptVersionInfo({ storage, promptId, children }: {
  storage: 'Langfuse' | '기존 DB' | '서비스 내장'; promptId?: string | null; children?: ReactNode
}) {
  return <div className="min-w-0 rounded-xl bg-canvas p-4 text-sm">
    <dl className="grid gap-x-5 gap-y-3 @min-[56rem]/release:grid-cols-2">
      <div><dt className="text-ink-muted">저장 위치</dt><dd>{storage}</dd></div>
      <PromptVersionId label="프롬프트 ID" id={promptId} missing={storage === '서비스 내장' ? '없음' : '확인 불가'} />
    </dl>
    {children && <div className="mt-4 border-t border-line pt-3">{children}</div>}
  </div>
}

const disclosure = 'inline-flex min-h-10 cursor-pointer items-center gap-1.5 rounded-lg px-2.5 font-semibold hover:bg-surface-muted aria-expanded:bg-brand-soft aria-expanded:text-brand-hover focus-visible:outline-2 focus-visible:outline-brand-primary'

export function PromptVersionRow({ label, children, action, text, info, onOpenBody, status }: {
  label: string; children: ReactNode; action: ReactNode; text?: string; info: ReactNode
  onOpenBody?: () => void; status?: ReactNode
}) {
  const [open, setOpen] = useState<'body' | 'info'>()
  const id = useId()
  function toggle(panel: 'body' | 'info') {
    if (panel === 'body' && open !== panel) onOpenBody?.()
    setOpen(open === panel ? undefined : panel)
  }
  return <li className="min-w-0 p-4">
    <article aria-label={label} className="@container/release min-w-0 text-sm">
      {children}
      <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 @max-[21rem]/release:gap-x-1 @max-[21rem]/release:[&_svg]:hidden @max-[21rem]/release:[&_button]:px-2">
        <button type="button" className={`${disclosure} -ml-2.5`} aria-controls={id + '-body'} aria-expanded={open === 'body'}
          onClick={() => toggle('body')}>
          <svg aria-hidden="true" className="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round"><path d="M6 3h8l5 5v13H5V3zM14 3v6h5M8 13h8M8 17h6" /></svg>
          {open === 'body' ? '본문 접기' : '본문 보기'}
        </button>
        <button type="button" className={disclosure} aria-controls={id + '-info'} aria-expanded={open === 'info'}
          onClick={() => toggle('info')}>
          <svg aria-hidden="true" className="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="M10 3 6 21M18 3l-4 18M4 9h17M3 15h17" /></svg>
          {open === 'info' ? '버전 정보 접기' : '버전 정보'}
        </button>
        <div className="ml-auto">{action}</div>
      </div>
      {status}
      <div id={id + '-body'} hidden={open !== 'body' || !text} className="mt-2 rounded-xl bg-canvas p-4">
        <pre tabIndex={0} className="max-h-72 max-w-[80ch] overflow-auto whitespace-pre-wrap font-sans leading-6 [overflow-wrap:anywhere] focus-visible:outline-2 focus-visible:outline-brand-primary">{text}</pre>
      </div>
      <div id={id + '-info'} hidden={open !== 'info'} className="mt-2">{info}</div>
    </article>
  </li>
}
