import { useEffect, useState } from 'react'
import { getSecuritySummary, type SecuritySummary } from '../../../data/api/aiSecurityApi'
import { WorkspacePageHeader } from '../../shared/workspace/WorkspacePageHeader'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'

const stages = [['input', '사용자 입력'], ['document', '공고·신청 자료'], ['tool', '도구 결과'], ['output', '최종 답변']] as const
const reasons = [['instruction', '지시 변경·내부 지침 노출'], ['credential', '인증정보'], ['personal', '답변 내 개인정보']] as const

export function AiSecurityPage({ onExpired }: { onExpired: () => void }) {
  const [revision, setRevision] = useState(0)
  const [data, setData] = useState<SecuritySummary | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    void getSecuritySummary(signal, onExpired).then(result => {
      if (!signal.aborted) setData(result)
    }).catch(() => {
      if (!signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [revision, onExpired])
  const total = data ? data.input + data.document + data.tool + data.output : 0
  return <>
    <WorkspacePageHeader title="AI 보안 모니터링" />
    <div className={styles.content}>
      <div className="flex items-center justify-between gap-4">
        <p className="m-0 text-sm text-ink-muted">현재 조회한 AI 서버 프로세스의 누적 차단 건수입니다. 재시작하면 초기화됩니다.</p>
        <button className={styles.secondaryButton} disabled={!data && !failed} onClick={() => {
          setData(null)
          setFailed(false)
          setRevision(value => value + 1)
        }}>새로고침</button>
      </div>
      {failed ? <p role="alert">보안 통계를 불러오지 못했습니다. 다시 시도해 주세요.</p>
        : !data ? <p role="status">보안 통계를 불러오는 중입니다.</p> : <>
          <section className={styles.card} aria-label="단계별 차단">
            <h2 className="m-0 text-lg font-bold">전체 차단 {total.toLocaleString()}건</h2>
            <p className="mt-1 text-sm text-ink-muted">{new Date(data.startedAt).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul' })} KST부터 집계</p>
            <dl className="mb-0 grid grid-cols-2 gap-3 lg:grid-cols-4">
              {stages.map(([key, label]) => <div key={key} className="rounded-xl border border-line bg-white p-4">
                <dt className="text-sm text-ink-muted">{label}</dt>
                <dd className="m-0 mt-2 text-2xl font-bold tabular-nums">{data[key].toLocaleString()}건</dd>
              </div>)}
            </dl>
          </section>
          <section className={styles.card} aria-label="차단 사유">
            <h2 className="m-0 text-lg font-bold">차단 사유</h2>
            <p className="text-sm text-ink-muted">각 검사에서 처음 감지한 사유만 집계합니다. 질문과 답변 원문은 이 통계에 저장하지 않습니다.</p>
            <dl className="m-0">{reasons.map(([key, label]) => <div key={key} className="flex justify-between border-t border-line py-3">
              <dt>{label}</dt><dd className="m-0 font-bold tabular-nums">{data[key].toLocaleString()}건</dd>
            </div>)}</dl>
          </section>
        </>}
    </div>
  </>
}
