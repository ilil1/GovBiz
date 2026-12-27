# GovBiz PR 제출과 병합 조건

`ilil1/GovBiz`의 `main`에는 PR로 변경을 반영한다. [GitHub 보호 규칙](https://github.com/ilil1/GovBiz/rules/30497946)은 관리자에게도 적용된다. 리뷰 승인 수는 **0명**이며 최신 `main`을 반영하고 필수 검사를 충족하면 본인이 병합할 수 있다.

## Codex에서 제출하기

> $gstack-ship 이번 변경을 검증한 뒤 한국어로 커밋하고 작업 브랜치에 푸시해서 main 대상 PR을 만들어 줘. 병합은 하지 마.

[프로젝트 스킬](../.agents/skills/gstack-ship/SKILL.md)은 [개발 규칙](../AGENTS.md)에 따라 변경 범위와 테스트를 확인한다. `main`에서 시작했다면 작업 브랜치로 옮긴다. 커밋만 요청한 경우에는 게시하지 않는다.

| 시점 | 다섯 필수 CI의 동작 |
| --- | --- |
| 작업 브랜치에 첫 푸시 | PR이 열리기 전에는 실행하지 않는다. |
| PR 생성·재개·새 커밋 푸시 | `pull_request`로 병합 후보를 검사한다. 같은 작업 브랜치의 `push`로 중복 실행하지 않는다. |
| `main` 병합 | `push`에서 PR 검증 결과를 재사용하거나 전체 검사를 실행한다. [운영 배포](../infrastructure/eks/docs/continuous-deployment.md)는 최종 SHA에 기록된 결과를 확인한다. |
| 배포 전용 브랜치·태그 발행 | 필수 CI를 다시 시작하지 않는다. |
| 수동 CI 실행 | 전체 검증을 실행한다. 병합 후의 배포용 결과를 대체할 수 없다. |

## 직접 제출하기

GitHub CLI 인증을 준비한다. 아래 예시는 작업 브랜치에서 변경 범위를 검증하고 커밋한 뒤 실행한다. 제목과 [PR 본문](../.github/pull_request_template.md)은 실제 작업에 맞춰 작성한다.

```bash
git fetch --no-tags origin main
python3 -B infrastructure/release/ship.py check
mkdir -p work
cp .github/pull_request_template.md work/pr.md
```

`check`는 로컬 상태만 읽는다. 출력된 브랜치와 전체 커밋 SHA를 검토한 뒤 `work/pr.md`를 채우고 아래 명령을 실행한다.

```bash
python3 -B infrastructure/release/ship.py publish \
  --sha '<확인한 40자리 SHA>' --title '공고 검색 조건 검증 개선' --body-file work/pr.md
```

[`ship.py`](../infrastructure/release/ship.py)는 원격 대상과 최신 `main`, 작업 브랜치의 커밋을 대조한다. `main`, `deploy/` 및 분리된 HEAD에서는 게시할 수 없다. 검증한 커밋만 푸시하고 같은 브랜치의 열린 PR이 있으면 제목과 본문을 보존한다. 원격 푸시 후 PR 생성에 실패하면 같은 명령으로 다시 확인한다. 출력된 PR 주소는 제출 결과이며 CI 성공, 병합 또는 배포 완료를 의미하지 않는다.

## 필수 검증

[ci_policy.py](../infrastructure/release/ci_policy.py)가 다섯 workflow의 21개 작업과
다음 다섯 종합 판정의 이름을 관리한다. 이미지 발행의 [gate.py](../infrastructure/release/gate.py)도
같은 목록을 사용한다. 저장소 정책에서 요구하는 check 이름은 총 **26개**다. 각 workflow의 영향 범위를
계산하는 job ID는 `changes`, 표시명은 `CI scope / ...`다. 이 다섯 job은 별도로 실행하며
필수 check 목록에 추가하지 않는다.

| workflow | 종합 판정 |
|---|---|
| `ci.yml` | `Required CI / GovBiz` |
| `catalog-ci.yml` | `Required CI / Catalog` |
| `ops-ci.yml` | `Required CI / Ops` |
| `infra-ci.yml` | `Required CI / Infra` |
| `llmops-ci.yml` | `Required CI / LLMOps` |

LLMOps는 파이프라인, 취소·예산, Kubernetes 백업·복원, 새 Kubernetes 평가를 독립 job으로 검증한다. 네 작업 모두 종합 판정에 포함한다.

다섯 workflow는 경로 필터 없이 `main` push와 PR에서 실행한다. PR에서는 각 `changes` job이 영향받는 작업을
선택하고, `always()`로 실행하는 종합 job은 선택된 작업이 모두 `success`일 때만 성공한다.
정책이 명시적으로 비대상으로 판정한 작업의 `skipped`만 허용하며, 선택된 작업의 실패·취소·
건너뛰기나 작업 누락은 실패다. 발행 가드도 `changes`와 실제 job 결과를 함께 확인한다.
GitHub가 개별 skipped check를 병합 허용으로 취급할 수 있으므로 종합 판정이 필요하다.
21개 작업 이름도 필수로 유지해 재실행 중인 작업을 이전 종합 판정 성공만으로
통과시키지 않는다. workflow 전체가 시작되지 않으면 새 SHA의 필수 check가 없으므로 병합은
대기한다. 작업 이름·matrix·의존관계 변경은 정책 테스트로 확인한다.

PR의 영향 범위는 해당 workflow의 마지막 성공한 조상 실행부터 현재 SHA까지의 누적 변경으로
계산한다. 직전 커밋만 비교해 이전 실패의 변경을 숨기지 않는다. 성공 기준이 없거나 API 오류,
비교 파일 300개 상한 등으로 비교의 완전성을 확인할 수 없으면 전체 작업을 선택한다.
최근 조상 실행이 실패·취소·진행 중이거나 조회 도중 재실행으로 바뀐 경우도 전체 작업을 선택한다.
정책·공통 입력 변경도 전체 검증 대상이다. `workflow_dispatch`는 전체 검증을 실행하며,
이 정책을 처음 도입하는 커밋 역시 전체 검증이 필요하다. 문서 변경이나 빈 커밋에서도
`changes`와 종합 판정은 실행하지만, 완전한 비교에서 비대상으로 확인된 무거운 작업은 건너뛸 수 있다.
수동 CI의 성공은 이미지 발행에 필요한 동일 SHA의 push CI 검증을 대체하지 않는다.

## 보안 검증

| 도구 | 실행 조건과 검사 범위 | CI 실패 기준 |
| --- | --- | --- |
| [Gitleaks](https://github.com/gitleaks/gitleaks) | Infra의 `repository`에서 현재 Git 추적 파일을 검사한다. 문서도 포함하며 과거 커밋, 로컬 미추적 파일은 제외한다. | 비밀정보 탐지 또는 검사 오류. 탐지 값은 로그에서 가린다. |
| [Trivy](https://github.com/aquasecurity/trivy) | 문서 전용 변경을 제외한 소스 트리의 지원 의존성 파일과 인프라 구성을 검사한다. 완성된 컨테이너 이미지 검사는 포함하지 않는다. | [승인한 4건](../infrastructure/security/README.md#trivy-예외) 이외의 CRITICAL 탐지 또는 검사 오류 |
| [CodeQL](https://github.com/github/codeql-action) | 문서 전용 변경을 제외하고 Core·Catalog를 JDK 21로 컴파일하며 Kotlin, Python, JavaScript·TypeScript를 분석한다. | 분석·결과 업로드 오류. 개별 경고는 GitHub Security의 Code scanning에서 검토한다. 경고에 따른 병합 차단은 별도 GitHub 규칙이 필요하다. |
| [Promptfoo](https://www.promptfoo.dev/docs/providers/python/) | AI Service 검사에서 로컬 FastAPI와 고정 답변 에이전트를 사용한다. | 기대한 허용·차단 사유, 검사 단계, 에이전트 호출 횟수가 다르거나 평가에 실패한 경우 |

위 조건은 PR 변경 범위 기준이다. 전체 검증과 병합 후 결과 재사용은 기존 규칙을 따른다. 두 Linux 도구의 버전과 SHA-256은 [검사 스크립트](../infrastructure/security/check.sh)에 함께 고정한다. 새 작업을 GitHub의 개별 필수 검사로 등록하려면 아래 ruleset의 적용 상태도 확인한다.

[보안 검사 판정과 실행 방법](../infrastructure/security/README.md)에 Gitleaks 예외 범위와 Helm 렌더링, Trivy 예외 조건을 정리했다. Helm은 예외 없이 배포 대상별로 검사하며 렌더링 또는 검사 결과가 누락되면 실패한다.

### AI 정책을 로컬에서 재현하기

Python 3.12, uv, Node.js 24 환경에서 프로젝트 루트 기준으로 실행한다. 최초 도구 설치와 KoMask 모델 준비에는 네트워크가 필요하다.

```bash
cd backend/ai-service
uv sync --locked --extra dev
uv run --locked --extra dev python -m app.komask_assets
tools=$(mktemp -d)
npm install --prefix "$tools" --no-save --no-audit --no-fund --ignore-scripts promptfoo@0.128.0
PATH="$tools/node_modules/.bin:$PATH" bash tests/security_policy/check.sh
```

[합성 사례 5개](../backend/ai-service/tests/security_policy/promptfooconfig.yaml)로 질문과 공고에서 지시문을 차단할 때 에이전트가 호출되지 않는지, 개인정보가 포함된 답변을 차단하는지, 정상 질문과 공고가 통과하는지 확인한다. [로컬 제공자](../backend/ai-service/tests/security_policy/provider.py)는 응답과 보안 모니터링 헤더를 판정에 사용한다. 운영 표본을 읽거나 SaaS로 전송하지 않는다. 실제 모델의 동작이나 전체 프롬프트 인젝션 방어율은 측정하지 않는다.

## 병합 후 같은 코드를 다시 검사하지 않는 조건

1. **PR 검사**에서 [GitHub가 준비한 임시 병합 커밋](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request)을 체크아웃한다. 작업 브랜치 끝의 SHA와 실제 테스트한 SHA는 다를 수 있다. `changes`는 체크아웃한 커밋을 확인하고 단계 이름에 `refs/pull/<번호>/merge`와 실제 SHA를 남긴다.
2. **main 병합** 시 각 워크플로의 `changes`가 최종 커밋을 도입한 동일 저장소의 PR 한 건을 찾는다. 다섯 워크플로의 최신 PR 실행이 모두 성공해야 한다. 각 워크플로는 자신의 실행 기록에서 PR 번호와 임시 병합 커밋의 두 부모를 확인하고, 임시 커밋과 최종 커밋의 Git 트리 ID를 비교한다. 이 값은 저장소 전체의 경로·파일 내용·실행 권한 등을 반영한다.
3. **결과 재사용** 시 실제 job 목록, 실행 ID와 재시도 차수, 성공 여부를 확인한다. PR에서 생략한 검사는 당시 커밋으로 영향 범위를 다시 확인한다. 조건을 충족하면 해당 워크플로의 테스트와 빌드는 생략하고 `changes`와 종합 판정만 실행한다. 종합 판정 단계의 `PR #번호 … run 실행ID.차수`로 근거를 찾을 수 있다. 별도 결과 파일을 보관할 필요가 없다.
4. **전체 검사**는 트리가 다르거나, PR을 특정할 수 없거나, 다른 저장소에서 보낸 PR이거나, API 오류·누락·재실행 등으로 재사용을 입증할 수 없을 때 수행한다. 해당 워크플로는 문서 변경이어도 모든 작업을 실행한다. 수동 전체 검사는 기존대로 유지한다.
5. **배포 전**에는 [발행 가드](../infrastructure/release/gate.py)가 최신 `main`의 다섯 push 실행과 재사용한 PR 근거를 다시 대조한다. 그사이 PR 검사를 다시 실행했거나 기록이 사라졌으면 배포를 중단한다. 최신 PR 검사 상태를 확인한 뒤 해당 `main` push 워크플로의 모든 작업을 다시 실행해 근거를 갱신한다.

[커밋에 연결된 PR 조회](https://docs.github.com/en/rest/commits/commits#list-pull-requests-associated-with-a-commit)에 필요한 `pull-requests: read`는 필수 CI의 `changes`와 아래 Canary 재사용 판정에만 사용한다. 배포 작업은 기존 권한으로 Git과 Actions 기록을 조회한다.

## Canary와 장애 복구 검사 재사용

관련 경로가 바뀌면 PR에서 일회용 kind 클러스터로 검사한다. 각 검사는 실제 체크아웃한 SHA를 확인하고 실행 단계 이름에 PR 번호와 SHA를 남긴다. `main`에 병합하면 `Canary PR evidence`가 위와 같은 방식으로 PR과 Git 트리를 대조한다. 두 워크플로는 독립적으로 판단한다.

| 워크플로 | 재사용에 필요한 최신 PR 실행 결과 | 근거가 부족할 때 |
| --- | --- | --- |
| [Core](../.github/workflows/core-canary.yml) | 같은 실행과 차수에서 동일한 병합 후보로 Canary와 장애 복구 모두 성공 | 두 실험을 모두 실행 |
| [AI](../.github/workflows/ai-canary.yml) | AI 전용 실행에서 해당 병합 후보로 AI Canary 성공 | AI 실험을 실행 |

코드가 다르거나 PR과 실행 기록을 확인할 수 없으면 해당 워크플로의 전체 실험을 실행한다. 작업이나 실험 단계가 누락·실패·취소·생략된 경우도 같다. PR에서 생략되는 `Canary PR evidence` 자체는 실험에 포함하지 않는다. 수동 실행은 항상 새 클러스터에서 진행한다.

재사용하면 `main` 실행 요약에 `verified_pr_tree`, 원본 PR 번호와 실행 ID·차수, 검사한 SHA와 트리 ID가 남는다. 측정 파일은 원본 PR 실행에서 확인한다. 새 파일이 필요하면 해당 워크플로를 수동 실행한다.
AI 호출 작업은 [공유 워크플로의 권한 상한](https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations#access-and-permissions-for-nested-workflows)에 맞춰 조회 권한을 전달한다. kind 실험에는 `contents: read`만 부여한다.

이 두 워크플로는 기존 26개 필수 검사와 별개다. EKS에서 실제 트래픽으로 수행하는 Canary 품질 판정, 배포 검증과 자동 롤백에는 PR 결과를 사용하지 않는다.

## 같은 ref의 중복 CI 실행

다섯 필수 workflow는 `github.workflow`와 `github.ref`를 함께 묶고
`cancel-in-progress: true`를 사용한다. 같은 workflow·브랜치에 새 실행이 들어오면 이전 실행을
취소해 장시간 검증이 누적되는 것을 줄인다. 다른 workflow·브랜치·PR의 merge ref는 서로 다른
그룹이므로 독립적으로 실행한다. 같은 PR 또는 브랜치에서 과거 실행을 수동 재실행할 때도 그룹이
같다는 점에 주의한다. GitHub의 실행 순서만으로 최신 SHA를 판단하지 않는다
([공식 concurrency 동작](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)).

검사 항목과 필수 check 이름은 유지한다. 취소된 실행은 성공이 아니며, 현재 배포 대상 SHA의
다섯 workflow에서 영향 범위 판정과 종합 판정이 성공하고 선택된 작업이 실제로 모두 성공해야
발행할 수 있다. 이전 SHA의 성공은 변경 비교의 기준으로만 사용하며 현재 SHA의 결과를
대체하지 않는다. main이 계속 바뀌면 새 SHA의 범위 판정과 필요한 검증을 기다린다.

이미지 발행과 평가 패키지 준비는 별도의 concurrency 그룹에서 `cancel-in-progress: false`를
유지한다. 업로드 중인 작업을 CI 교체 때문에 중단하지 않으며, 발행 도구는 업로드 전후에 현재
소스와 필수 CI를 다시 확인한다. 이 workflow 변경만으로 현재 실행 중인 원격 작업이 정리되거나
실제 동시 실행 취소가 검증됐다고 보고하지 않는다.

## 실제 규칙 적용과 확인

저장소 루트에서 GitHub CLI의 기존 인증을 사용한다. 관리 권한과 `api.github.com` 접근이 필요하다.
토큰을 명령 인자·Git·채팅에 넣지 않는다. 아래 도구는 원격 설정을 변경하지 않는다.

```bash
python3 -B infrastructure/release/merge_protection.py check \
  --repository ilil1/GovBiz --branch main

mkdir -p work/merge-protection
python3 -B infrastructure/release/merge_protection.py ruleset \
  --repository ilil1/GovBiz --branch main \
  > work/merge-protection/ruleset.json
```

JSON은 `main`에만 적용하는 전용 ruleset이다. PR 경로·리뷰 0명·최신 base 반영·GitHub Actions 앱에
묶인 26개 check·빈 bypass 목록을 포함한다. 별도 배포 브랜치를 만들지 않는다.
기존 deletion/non-fast-forward 규칙이나 조직 규칙은 삭제·교체하지 않는다.

1. 이 정책을 처음 도입하는 PR에서 전체 작업과 다섯 종합 판정이 실제 성공하는지 먼저 확인한다.
2. **Settings → Rules → Rulesets**에서 JSON을 가져오거나 같은 전용 ruleset을 설정한다.
   동명 ruleset이 있으면 수정하며 중복 생성하지 않는다. 대상 `main`, `Active`, 승인 0명,
   필수 check 26개, strict, bypass 없음이 검토 대상이다.
3. 위 `check`를 다시 실행한다. 활성 branch rules와 원본 ruleset, 기존 branch protection까지 조회한다.
   다른 조직·저장소 규칙이 리뷰를 요구하거나 우회를 허용하면 보고하며 자동으로 약화하지 않는다.
4. 시험 PR에서 선택된 작업의 실패/실행 중에는 병합할 수 없고, 최신 SHA에서 선택된 작업과
   다섯 종합 판정이 성공하고 비대상 작업만 건너뛴 경우 리뷰 승인 없이 병합 가능한지 확인한다.
   선택된 작업을 건너뛰면 종합 판정이 실패하는지도 확인한다. 시험용 실패를 기본 브랜치에 병합하지 않는다.
   재실행·새 커밋·base 변경도 확인하고 PR URL, head/base SHA, check run과 규칙 ID를 기록한다.

종료 코드 `0`은 **규칙 구성 확인**, `1`은 정책 불일치, `2`는 접근·증거 부족으로 **UNKNOWN**이다.
403/404를 보호 없음이나 성공으로 바꾸지 않는다. 우회 목록을 볼 수 없는 경우도 UNKNOWN이다.
`github_api_permission_denied`는 API의 401/403 응답이다. 저장소 metadata의 `admin=true`만으로
현재 CLI 인증이 branch protection을 조회할 수 있다고 판단하지 않는다.
구버전 GitHub CLI도 `--paginate` 응답 전체를 검사하며 `--slurp` 지원은 필요하지 않다.
`merge_behavior_verified=false`는 시험 PR의 실제 병합 차단까지 실행하지 않았다는 뜻이다.

관리자·앱·팀의 bypass 항목이 없어도 관리자는 규칙 자체를 수정할 수 있다. 병합 우회 권한과
규칙 편집 권한을 구별해 기록하고, 조직 소유 저장소의 상위 규칙은 해당 관리자와 확인한다.

공식 계약: [필수 상태 검사](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches#require-status-checks-before-merging),
[ruleset](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets),
[branch rules API](https://docs.github.com/en/rest/repos/rules#get-rules-for-a-branch),
[job 의존성](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idneeds).

저장소에 남은 과거 조회 기록으로 현재 설정을 판단하지 않는다. 작업 이름 또는 행렬이 달라지면 `ci_policy.py`의 목록과 GitHub의 활성 규칙을 함께 점검한다.
