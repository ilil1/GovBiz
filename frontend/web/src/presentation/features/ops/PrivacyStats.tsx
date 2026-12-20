import type { SecurityOverview } from '../../../data/api/aiSecurityApi'
import { workspacePageStyles as styles } from '../../shared/workspace/WorkspacePage.styles'
import { number } from './aiSecurityLabels'
import benchmark from './privacyBenchmark.json'

const methods: Record<string, string> = {
  regex: '정규표현식',
  presidio: 'Presidio · 기존 규칙',
  komask: 'Presidio · 기존 규칙 + KoMask + 문맥',
}

export function PrivacyStats({ protection }: { protection: SecurityOverview['protection'] }) {
  const { privacy, masked } = protection
  return <section aria-label="한국어 개인정보 보호" className={styles.card + ' sec-privacy'}>
    <div className="sec-engine-heading">
      <h2>한국어 개인정보 보호</h2>
      <span className="sec-joint">Presidio · KoMask</span>
    </div>
    {privacy ? <>
      <dl className="sec-privacy-actions" aria-label="단계별 개인정보 처리">
        <div><dt>입력 마스킹</dt><dd>{number(privacy.inputMasked)}건</dd></div>
        <div><dt>도구 결과 마스킹</dt><dd>{number(masked - privacy.inputMasked)}건</dd></div>
        <div><dt>최종 답변 차단</dt><dd>{number(protection.blocks.PRESIDIO)}건</dd></div>
      </dl>
      <div>
        <h3>유형별 탐지</h3>
        <dl className="sec-privacy-types" aria-label="개인정보 유형별 탐지">
          {([
            ['이름', privacy.person], ['상세 주소', privacy.address], ['계좌번호', privacy.bankAccount],
            ['이메일', privacy.email], ['전화번호', privacy.phone], ['주민등록번호', privacy.residentNumber],
            ['사업자등록번호', privacy.businessNumber],
          ] as const).map(([name, count]) =>
            <div key={name}><dt>{name} 탐지</dt><dd>{count == null ? '미집계' : number(count) + '건'}</dd></div>)}
        </dl>
      </div>
      <p className="sec-note">한 검사에서 이메일 두 개와 전화번호 한 개를 가리면 마스킹 1건, 이메일 탐지 1건, 전화번호 탐지 1건으로 셉니다.
        유형별 건수는 각 유형의 집계를 시작한 이후부터 표시합니다.</p>
    </> : <p className="sec-note">현재 서버는 유형별 집계를 제공하지 않습니다.</p>}
    <details>
      <summary>탐지 성능 비교 · 합성 문장 {benchmark.samples}개</summary>
      <p className="sec-note">조회 기간과 무관한 오프라인 평가입니다. 개인정보가 없는 문장 {benchmark.negatives}개를 포함하며,
        유형과 시작·끝 위치가 모두 맞아야 정탐으로 셉니다. KoMask와 문맥 검사를 적용한 방식에는 이름·상세 주소·계좌번호가 추가됩니다.</p>
      <div className="sec-benchmark-scroll">
        <table aria-label="개인정보 탐지 성능 비교">
          <thead><tr>{['탐지 방식', '정탐', '오탐', '누락', '정밀도', '재현율', 'F1', '평균', 'P95'].map(h =>
            <th scope="col" key={h}>{h}</th>)}</tr></thead>
          <tbody>{benchmark.results.map(row => <tr key={row.method}>
            <th scope="row">{methods[row.method]}</th>
            <td>{row.tp}</td><td>{row.fp}</td><td>{row.fn}</td>
            <td>{row.precision}%</td><td>{row.recall}%</td><td>{row.f1}%</td>
            <td>{row.meanMs} ms</td><td>{row.p95Ms} ms</td>
          </tr>)}</tbody>
        </table>
      </div>
      <p className="sec-note">정밀도는 탐지 중 정답 비율, 재현율은 정답 중 찾아낸 비율입니다.
        F1은 두 값의 조화평균입니다. 시간은 모델 로딩을 제외한 로컬 CPU 측정값입니다.</p>
    </details>
  </section>
}
