# main 병합 후 Argo CD·EKS·Vercel 자동 배포

[Core·AI 품질 기반 Canary 배포](reliability.md)는 후보 버전의 요청을 판정합니다. 후보 배포가 중단되면 실패 리비전을 대조한 뒤 기존 Git 자동 복구 절차를 적용합니다.

대상은 개인 저장소 `ilil1/GovBiz`의 `main`이다. 신규 환경에서는 최초 연결을 완료한 뒤에만 `EKS_RELEASE_ENABLED=true`로 설정한다.
학교 저장소에 병합하는 것만으로 개인 main을 갱신하지 않으며, 저장소 간 자동 동기화는 추가하지 않는다.

운영 웹은 **[govbiz.vercel.app](https://govbiz.vercel.app)**이며,
[Vercel 프로젝트](https://vercel.com/geonwoo4/govbiz)는 `govbiz`다.
2026-10-12 개인 main `6bfe7a31963aa9f8cf8b2d541a6b14565dff7536`의 필수 CI 5개를 확인하고
웹을 **수동 배포**했다. `--skip-domain`으로 빌드한 뒤 Ready와 동일 main CI를 다시 확인해 promote했다.
운영 웹·Core/AI health·Ops session은 HTTP 200, 익명 평가 이력은 401이다.
이 수동 배포 성공은 아래 GitHub Actions 자동 배포의 활성화·성공을 의미하지 않는다.
개인 GitHub의 `eks-production` 환경은 main 브랜치만 허용하도록 만들고,
해당 Vercel 프로젝트의 `VERCEL_ORG_ID`·`VERCEL_PROJECT_ID` 변수를 등록했다.
2026-10-11 `VERCEL_TOKEN` Secret 등록도 확인했다. 값과 실제 배포 권한은 읽지 않았다.
당시 AWS 조직 정책(SCP)이 GitHub OIDC provider 조회를 거절해 수동 배포했다.
후속 자동 배포는 **CodeConnections + CodeBuild 임시 GitHub Actions 실행기**로 전환한다.
GitHub의 AWS OIDC·장기 AWS 키·계정 플랜 변경 없이 CodeBuild 서비스 역할로 AWS에 접근한다.
이는 3차의 AWS 내부 CodeBuild 인증 방식을 EKS에 적용한 구성이다. GitHub Actions가 CI 완료와
웹 배포를 조율하고, CodeBuild는 VPC 안에서 이미지 빌드·ECR 발행·Git 배포 태그 발행과 상태 조회를 수행한다.
EKS 앱 적용은 Argo CD가 담당한다. CodeBuild는 배포 설정을 발행하고 동기화 결과를 조회한다.

연결·AWS 리소스 생성만으로 자동 배포가 완료되지는 않는다. 아래 최초 연결과 새 코드의 main 반영을
끝낸 뒤 활성화하고, 해당 커밋의 필수 CI부터 release-plan과 계획에 필요한 빌드·배포 및 웹 전환 작업이 성공했는지 확인한다.
2026년 10월의 [수동 배포 기록](sydney-demo.md#2026-10-12-수동-배포-기록)은 당시 환경을 기준으로 한다.

### 2026-10-12 연결 검증

- `govbiz-eks-github` CodeConnections의 `AVAILABLE` 상태를 확인했다.
- `govbiz-eks-release` 스택에서 ECR 5개·배포 전용 IAM·CodeBuild·EKS 접근 권한을 구성했다.
- `govbiz-eks-release-deploy`의 읽기 전용 preflight
  `796b0377-5ca1-4fb9-8658-c209c5322ce2`에서 GitHub 소스 다운로드, Python 3.13·Docker·GitHub CLI,
  체크섬 검증한 kubectl, EKS 사설 API 연결, 기존 서비스 Ready 조회를 확인했다.
- 이 초기 preflight에서는 서비스 조회·갱신 권한이 허용되고 Secret 조회·PVC 삭제 권한은 거절됐다.
  이후 Argo 인계에서 갱신 권한을 제거했다. 현재 배포 역할에는 지정한 Rollout·Deployment·Application의
  조회만 허용하며, 실제 CodeBuild의 Argo preflight도 이 권한 경계를 확인한다.
- 사전 검증은 이미지 발행·앱 교체·DB migration·모델 호출을 수행하지 않았다.
- 이 초기 연결 검증 자체는 자동 배포 성공을 뜻하지 않는다. 이후 main `0a523e5e`에서
  webhook을 통한 실제 CodeBuild 작업·Argo 동기화·Vercel 전환까지 위 첫 자동 배포로 확인했다.

## 배포 흐름

일반 배포에서는 변경된 서비스에 해당하는 경로만 실행한다. 최초 설치의 등록 절차는 [신규 설치](bootstrap.md)를 따른다.

```mermaid
flowchart LR
    G[main · 동일 SHA 필수 CI] --> A{자동 배포 성공 기록 확인}
    A -->|같은 SHA 검증 완료| END[종료]
    A -->|배포 진행| L[platform-publish · 기반 설정과 Helm 변경 감지]
    A --> B[release-plan · 서비스별 Git 기록과 Gateway 및 운영 웹 입력 비교]
    L -->|발행 성공| BOTH
    L -->|발행 실패| AB
    L -->|일반 Helm 변경| N[DB와 외부 서비스별 Helm 자동 동기화]
    L -->|조건부 복구 계획 또는 리비전 확인 필요| PS[platform-rollout · Helm 배포와 플랫폼 리비전 확인]
    N --> PS
    PS -->|해당 리비전 실패| PR[실패한 대상의 이전 설정으로 복구 태그 또는 커밋 발행]
    PR -->|필수 Application| RV
    BD --> PG{계획에 Gateway 배포 포함}
    PG -->|변경| DEP[변경된 Core·Ops 완료 대기 · 공동 배포 시 실행기 포함]
    DEP --> GW[설치된 Core·Ops와 이전 및 신규 Gateway 라우팅 검증]
    GW --> M[Gateway 태그 발행 · Argo CD 동기화]
    M -->|해당 버전 실패 확인| GB[직전 정상 Gateway 커밋으로 복구 태그 발행]
    GB --> RV
    BD --> P{업무·평가 서비스 변경 여부}
    B --> C{새 이미지 빌드 필요}
    C -->|예| U[backend-build · 최대 2개 병렬 빌드]
    U -->|각 이미지 빌드가 끝나는 즉시| V[이미지별 CI 재확인 · ECR 최대 2개 병렬 업로드]
    V --> IMG[이미지 digest 전달]
    C -->|기존 digest 재사용| BOTH
    B -->|계획 실패| AB
    U & V -->|빌드 또는 업로드 실패| AB
    IMG --> BOTH{업무·평가 5개 또는 Gateway 변경 여부}
    BOTH -->|있음| BD[backend-deploy]
    BOTH -->|없음| W
    P -->|있음| D{함께 변경된 Ops와 실행기인가}
    D -->|아니요| E[해당 서비스만 설정 검증 · 태그 발행]
    E -->|Core| F[Core 동기화]
    E -->|Catalog| G[Catalog 동기화]
    E -->|AI| H[AI 동기화]
    D -->|예| Q[두 이미지 준비 · 공통 배포 설정 검증]
    Q --> O[Ops 태그 발행 · 접수 중지 · Ops 동기화와 검증]
    O -->|성공| R[실행기 태그 발행 · 동기화 · 접수 복구]
    O -->|Ops 동기화 실패| ORB[기존 실행기 확인 · Ops 복구 · 평가 환경 검증 후 접수 복원]
    R -->|실행기 동기화 실패| PRB[각 서비스의 직전 이미지와 설정 검증]
    PRB --> OPB[Ops 복구 · 접수 중지 유지]
    OPB -->|Ops 정상 확인| REB[실행기 복구 · 평가 환경 검증 후 접수 복원]
    ORB & REB --> RV
    E -->|Ops 또는 실행기 단독| S[해당 앱에서 접수 중지 · 동기화 · 복구]
    F & G & H -->|해당 리비전 배포 실패 확인| RB[해당 서비스만 직전 정상 이미지와 설정으로 복구 태그 발행]
    S -->|단독 배포 실패 확인| RR[이전 Ops 또는 실행기 복구 · 평가 환경 검증 후 접수 상태 복원]
    RR --> RV
    RB --> RV[Argo CD 복구 결과 검증]
    RV --> AB[웹 전환 차단]
    F & G & H & R & S -->|성공| J[선택한 모든 앱의 리비전 · 훅 · 이미지 검증 완료]
    P -->|없음| T[platform-publish 성공과 최신 main 및 필수 CI 확인]
    J --> T
    T --> W[업무·Gateway 배포 또는 생략 · 필요한 platform-rollout 성공]
    PG -->|미변경| W
    M -->|성공| W
    PS -->|필수 대상 성공| W
    W --> WEB{웹 배포 필요}
    WEB -->|아니요| REC{업무·Gateway 배포 생략}
    REC -->|예| REUSE{이전 성공 기록과 6개 태그 일치}
    REUSE -->|자동 첫 시도 · 재사용 가능| DS[backend-reuse · Git 기록 재확인]
    DS -->|성공| END
    DS -->|태그 변경 또는 미완료 배포| AB
    REUSE -->|새 검증 필요| Y
    REC -->|아니요| END
    WEB -->|예| Y[release-check · 업무 배포 생략 시 EKS 실측]
    Y -->|검증 실패| AB
    Y -->|웹 변경 없음 · 검증 성공| END
    Y -->|웹 배포| HEALTH[필수 15개 병렬 조회]
    HEALTH --> X{15개 모두 Healthy}
    X -->|조회 실패 · 차단 상태 · 기한 초과| AB[웹 전환 차단]
    X -->|복구 또는 동기화 대기| Z[15초 후 전체 재조회 · 최대 30분]
    Z --> HEALTH
    X -->|성공| BEFORE[web-build · 현재 운영 홈과 로그인 화면 캡처]
    BEFORE --> K[Vercel 신규 버전 빌드 · 고유 URL과 배포 ID 확인]
    K --> CANDIDATE{Playwright · 신규 버전 화면 4개와 SHA 일치}
    CANDIDATE -->|실패 · 검사 결과 보관| AB
    CANDIDATE -->|통과| AC[final-health-check · 플랫폼 10개와 업무·평가 5개 병렬 조회 1회]
    AC -->|비정상 또는 조회 실패| AB
    AC -->|모두 Healthy| AD[web-promote · 검사한 배포 ID와 SHA · 최신 CI · 검사 시각 확인]
    AD -->|검증 성공| AE[운영 도메인 전환 후 배포 ID 확인]
    AD -->|검증 실패| AB
    AE --> AFTER[Playwright · 운영 HTML과 화면 및 콘솔 확인]
    AFTER --> EVIDENCE[전후 화면과 차이 이미지 및 검사 결과 저장]
```

[`eks-release.yml`](../../../.github/workflows/eks-release.yml)은 기존 CI 5개의 완료 이벤트를 받는다.
[`ci_blocked_reason`](../../release/gate.py)은 최신 `main` SHA의 push 실행 다섯 개를 모두 확인한다.
[PR 결과 재사용](../../../docs/merge-protection.md#병합-후-같은-코드를-다시-검사하지-않는-조건) 시에는 해당 PR의 실제 검증 트리, 실행 ID와 재시도 차수, 작업별 결과까지 대조한다.
재사용을 입증하지 못하면 병합 시 전체 검사를 실행한다. 이후 배포 시점에 검증 기록이 바뀌거나 누락되면 배포를 차단한다.
PR 이벤트 자체는 배포를 시작할 수 없다. 배포 기록·이미지·태그·자동 복구는 계속 최종 `main` SHA를 기준으로 처리한다.

`platform-publish`는 GitHub 실행기에서 기반 환경과 배포 검증 권한, [MySQL 백업 설정](reliability.md#mysql-정기-백업의-gitops-관리), [DB·외부 솔루션](../../gitops/docs/platform-argo.md)의 변경을 확인한다. 일반 배포와 플랫폼 단독 배포에서는 자동 복구가 가능한 Helm 변경을 한 번만 선정해 `rollout_plan` Job Output으로 전달하고 나머지 플랫폼 설정을 직접 발행한다.

| EKS 배포 방식 | Gateway 변경 감지 | Gateway 태그 발행 |
| --- | --- | --- |
| 자동 배포 · `all` · `eks` | `release-plan`이 직전 태그와 이번 소스의 Base·Overlay를 비교 | `backend-deploy`가 플랫폼 발행 성공과 Core·Ops 의존성 확인 후 발행 |
| `platform` | `platform-publish`가 변경 여부를 출력 | 변경 시 `backend-deploy`가 설치된 Core·Ops와 라우팅을 검증한 뒤 발행 |
| `bootstrap` | `platform-publish`가 Gateway까지 포함해 비교 | `platform-publish`가 최초 태그를 발행하고 설치 도구가 등록 |

Qdrant·Prefect Server·Langfuse는 [Multiple Sources](../../gitops/docs/platform-argo.md#공식-차트와-기존-운영-설정)로
고정 버전 차트와 제품별 values 브랜치를 연결한다.
Gateway와 나머지 저장소는 검증한 소스 커밋을 직접 추적한다.
`platform-publish` 작업은 AWS·클러스터 권한을 사용하지 않는다. 각 Application의 동기화 결과는 독립적으로 확인한다.

자동 배포 첫 시도에서 `gate`는 main의 실행 이력을 최신순으로 15건씩 최대 3페이지까지 조회한다. 배포를 시작하지 않은 실행은 건너뛴다. 업무 서비스와 플랫폼의 검증 기록을 모두 찾으면 조회를 마치고, 실패했거나 신뢰할 수 없는 배포 이전으로 거슬러 올라가지 않는다. 확인하지 못한 영역은 다시 검증한다. CI 완료 이벤트가 여러 번 도착해도 같은 SHA의 배포 검증과 웹 전환 또는 웹 미변경 확인이 끝났으면 종료한다. 수동 실행, 재시도, 이전 실패 또는 기록 조회 실패 시에는 일반 검증을 진행한다.

- `backend_verified_run`과 `verified_sha`는 업무 배포, 기존 설치 실측 또는 웹 빌드 전 검증이 성공한 실행에서 가져온다. `backend-reuse`는 동일 SHA의 중복 실행을 막지만 실측 기준을 갱신하지 않는다.
- `platform_verified_run`은 실제로 `platform-rollout`이 성공한 실행에서 가져온다. 예를 들어 100회차에 전체를 검증하고 101회차에 Redis만 배포하면서 백엔드 기록을 재사용하면 다음 회차의 기준은 업무 100, 플랫폼 101이다. 문서만 변경했다면 Redis를 다시 검증할 필요가 없다.

일반 배포는 `gate` 통과 후 GitHub-hosted Runner에서 `platform-publish`와 `release-plan`을 병렬로 시작한다. `release-plan`은 한 번의 전체 Checkout으로 업무 서비스·Gateway를 먼저 계획하고 자동 배포 또는 `target=all`에서만 Vercel 운영 배포의 SHA와 이번 SHA를 웹 소스 묶음에 포함되는 경로(`WEB_PATHS`)로 비교한다. Vercel 토큰은 이 조회 단계에서만 사용한다. 웹·공유 패키지·빌드 입력이 같으면 15개 상태 조회와 `web-build`, `final-health-check`, `web-promote`를 생략한다. 운영 SHA를 확인할 수 없으면 빌드하고, Vercel 조회 오류나 프로젝트 불일치 시에는 전환을 차단한다. 환경변수만 바꾼 경우 수동 `target=all`과 `force_web=true`로 다시 빌드할 수 있다.

`release-plan`은 AWS와 EKS에 접속하지 않는다. 각 서비스의 최신 배포 태그에서 `release-record.json`을 읽고 소스 SHA, 배포 환경, 이미지 digest를 확인한다. 변경 대상과 DB 하위 호환성을 한 번만 판단하고 Job Output으로 `plan`, `build_required`, `gateway_changed`, `backend_action`을 전달한다. `backend_action`은 배포가 필요하면 `deploy`, 기존 검증 기록을 재사용할 수 있으면 `reuse`, 실측이 필요하면 `verify`다. 재시도에서는 기존 계획이 `reuse`여도 실측한다. 문서 변경도 같은 기준을 적용하므로 문서 전용 경로를 따로 비교하지 않는다.

`release-plan`은 아래 기준으로 `verification_mode`를 결정한다. 플랫폼 발행과 필요한 동기화가 성공해야 해당 검증을 진행한다.

| 모드 | 조건 | 후속 작업 |
| --- | --- | --- |
| `web` | 웹 변경 또는 강제 빌드 | `release-check`에서 업무 배포 생략 시 기존 설치를 실측한 뒤 필수 15개 상태를 확인한다. 업무 배포가 완료된 경우 상태만 확인한다. |
| `none` | 웹 변경 없이 업무 서비스 또는 Gateway 배포 | `backend-deploy`에서 검증을 마친다. |
| `reuse` | 웹·업무·Gateway 변경 없이 이전 검증을 재사용할 수 있는 자동 첫 시도 | `backend-reuse`에서 원격 태그와 CI를 확인한다. 기존 계획으로 재시도하면 `release-check`에서 실측한다. |
| `live` | 웹·업무·Gateway 변경 없이 실측 필요 | `release-check`에서 기존 설치만 검증한다. |

기존 워크플로 실행 기록도 이전 Job 이름으로 조회한다. 검증 근거가 불완전하면 기록 재사용을 생략한다.

| 변경 범위 | backend-build | backend-deploy | 기존 설치와 배포 기록 확인 |
| --- | --- | --- | --- |
| 서비스 이미지 입력 또는 공통 의존성 | 실행 | 실행 | 빌드 전 Git 기준 확인, 배포 전 EKS 실측 |
| 서비스 배포 설정 또는 Gateway만 변경 | 생략 | 실행 | 배포 전 |
| 업무 서비스와 Gateway 변경 없음 | 생략 | 생략 | 검증 기록 재사용 시 backend-reuse, 실측 또는 웹 배포 시 release-check |

`backend-build`는 `plan.build`에 대상이 있을 때만 CodeBuild에서 실행한다. 재시도 시 동일 SHA의 이미지가 이미 ECR에 있으면 digest를 재사용한다. 이 조회는 CodeBuild에서 수행한다. 이미지 준비가 끝나면 `receipt`를 전달한다.

`backend-deploy`는 `platform-publish`가 성공하고 배포 대상이 있을 때만 실행한다. 빌드가 필요하면 성공한 빌드의 기록과 원래 계획이 일치해야 한다. 빌드가 필요 없으면 계획의 기존 이미지를 EKS와 대조하고 `release.json`을 만든다. `platform-rollout`은 별도로 플랫폼 발행과 Gateway 변경 여부 확인 후 이미지 빌드·업무 배포와 병렬로 실행할 수 있다.

`platform-publish`는 검증 필요 여부와 복구 계획을 합쳐 `rollout_required`를 출력한다. `platform-rollout`이 성공하거나 명시적으로 불필요해 생략된 경우에만 기록 재사용, 기존 설치 실측 또는 웹 빌드 전 검사를 진행한다. 플랫폼 배포가 실패하면 `release-check`를 추가로 실행하지 않는다. 이미 진행 중인 배포의 복구와 실패 기록 저장은 유지한다.

웹과 업무·평가 5개, Gateway에 변경이 없으면 다음 순서로 처리한다.

1. `release-plan`이 자동 배포 첫 시도에 소스 이력과 미완료 공동 배포를 확인한다. 이전 검증에 성공한 소스가 현재 커밋의 조상이고 서비스 5개와 Gateway의 태그가 모두 그 검증 실행보다 새롭지 않아야 기록을 재사용할 수 있다. 미완료 Ops·실행기 공동 배포가 있으면 재사용을 차단한다.
2. 플랫폼 검증이 성공하거나 허용된 조건으로 생략되면 GitHub 실행기의 `backend-reuse`가 최신 CI를 확인하고 원격 태그 6개의 버전·커밋과 검증 실행 ID를 계획과 대조한다. 커밋이 같으면 해당 커밋의 이력과 Ops·실행기 기록은 다시 읽지 않는다. 일치하면 `release.json`에 `verifiedByRun`을 남긴다. 이 단계는 새 EKS 상태를 확인한 것으로 간주하지 않는다. 계획 이후 태그가 바뀌면 중단한다. 문서 전용 변경과 Redis만 변경된 경우 모두 같은 절차를 사용한다. Redis의 배포 검증은 `platform-rollout`에서 별도로 수행한다.
3. 이전 성공 기록이 불확실하거나 재시도·수동 EKS 배포인 경우 CodeBuild의 `release-check`가 기존 설치와 태그, 이미지, 미완료 배포, 같은 SHA의 동기화 결과와 필수 훅을 확인한다. 웹 배포가 필요한 경우 백엔드 배포를 생략하면 `release-check`가 이 검증과 웹 상태 조회를 한 번의 연결로 수행한다.

빌드와 배포는 같은 CodeBuild 역할을 사용하므로 두 작업 모두 쓰기 권한이 없는지 권한 항목을 최대 4개씩 병렬 확인한다. 검증된 기준이 있는 자동 첫 빌드에서는 Application 5개, Core·AI Rollout 2개와 Deployment 3개 조회를 생략한다. 재시도나 기준 부재 시 빌드 전에도 실측한다. `backend-deploy`는 항상 실제 설치 상태를 계획과 대조한다. 빌드 중 설치 상태가 달라지면 이미지를 업로드했더라도 배포 태그 발행을 차단한다.

`gate`는 필수 CI 전체를 확인한다. 일반 배포 계획과 이미지 준비는 대상 SHA가 최신 main인지 확인한다. 각 이미지 업로드와 배포 태그 발행, 복구 태그 발행 전에는 필수 CI를 다시 확인한다.

### 실행 환경 준비와 Git 이력

같은 명령에서 같은 저장소와 전체 커밋 SHA의 `release-record.json`을 여러 번 읽으면 Git에서 가져온 원본을 메모리에서 재사용한다. 최대 32개까지 보관하며 다음 명령을 시작할 때 비운다. 각 호출은 원본을 개별적으로 파싱하고 필요한 검증을 수행한다. 원격 태그, EKS 상태, CI 결과와 롤백 대상 ECR 이미지의 존재 여부는 이 캐시에 포함되지 않는다.

- `backend-reuse`는 현재 커밋만 내려받는다. 검증된 기준이 있는 자동 첫 빌드와 업무 서비스나 Gateway를 배포한 뒤의 `release-check`도 현재 커밋만 사용한다.
- 이전 배포의 파일을 읽거나 변경을 비교해야 하는 작업은 전체 이력을 받는다. 재시도 빌드, 기준이 없는 빌드, 미배포 서비스 기록을 확인하는 웹 빌드 전 검사도 여기에 포함된다.
- 이미지 준비 단계에서 체크아웃 SHA와 계획 형식은 한 번씩 검증한다. 배포 단계는 별도 실행 환경이므로 전달받은 기록과 설치 상태를 다시 대조한다.
- 매니페스트를 읽는 작업은 `infrastructure/gitops/scripts/requirements.txt` 기준으로 pip 다운로드를 캐시한다. 패키지는 각 실행 환경에서 고정된 버전으로 설치한다.
- CodeBuild는 kubectl 바이너리만 캐시한다. 매번 공식 체크섬과 대조하고, 파일이 없거나 일치하지 않으면 내려받아 다시 검증한다. 체크섬을 확인할 수 없거나 새 파일도 일치하지 않으면 중단한다. 인증 정보와 kubeconfig는 캐시하지 않는다.

### 웹 빌드 전 상태 및 배포 리비전 검증

일반 자동 배포와 `target=all`에서는 플랫폼 발행과 필요한 플랫폼 배포가 성공해야 한다. 백엔드는 배포 성공 또는 계획에서 명시한 두 작업의 생략과 기존 기록 검증 성공이 필요하다. 계획 누락, 예상 밖의 작업 생략, 실패나 취소 시 웹 전환을 차단한다.
빌드 전과 웹 전환 직전에는 같은 함수로 플랫폼 10개와 Core·Catalog·AI·Ops·평가 실행기 5개를 병렬 조회한다. 변경되지 않은 서비스도 포함한다.

- 첫 조회에서 모두 정상이면 직전에 확인한 CI 결과를 사용한다. 상태 회복을 기다렸다면 대기 종료 후 CI를 다시 확인한다. 웹 소스 준비와 운영 전환 시점의 CI 검증은 별도로 수행한다.
- 15개가 같은 조회 회차에 모두 `Healthy`여야 웹 빌드를 시작한다. 조회 오류는 빌드를 차단한다.
- 웹 빌드 전에는 15개 중 하나라도 `Progressing`이면 기다린다. 그 외 비정상 상태나 상태 누락은 즉시 차단한다.
- 대기 중에는 15초 간격으로 15개를 모두 다시 조회한다. 예를 들어 Redis가 복구되는 동안 Core에 장애가 발생하면 웹 빌드를 시작하지 않는다. 웹 빌드 전 대기 상한은 30분이다.

**플랫폼 배포 리비전 검증**은 웹 변경 여부와 관계없이 `platform-rollout`이 담당한다. 직접 발행한 변경, 조건부 롤백 계획, 이전 검증 이후 새 태그가 있거나 검증 이력이 불확실하면 실행한다. 재시도와 수동 배포에서도 확인한다. 직전 자동 배포 성공 기록이 최신 플랫폼 태그를 모두 포함하고 변경도 없으면 첫 시도에서 생략한다.

`platform-rollout`은 조건부 롤백 대상의 원격 태그와 실제 동기화를 확인한 뒤 나머지 Application을 병렬로 조회한다. 이미 확인한 대상은 발행 전 체크아웃의 태그로 다시 검사하지 않는다. Gateway가 변경되면 일반 배포와 플랫폼 단독 배포 모두 `backend-deploy`가 검증한다. 일반 배포에서는 동시에 배포 중일 수 있는 업무·평가 5개를 제외한다. 플랫폼 동기화 대기 상한은 기본 30분이며, 이번 배포 또는 미완료 동기화 대상인 Langfuse만 남으면 최대 50분이다.

- 최초 설치(`bootstrap`)에서는 플랫폼 10개 모두를 검증한다.
- 일반 배포에서는 현재 GitHub Actions 실행에서 발행한 대상(재시도 포함), 이전 동기화 실패·진행 중·결과 누락 대상, 현재 또는 마지막 동기화 리비전이 배포 태그와 다른 대상을 검증한다. 이때 기존 동기화 완료 대기와 실패 판정 기준을 유지한다.
- 변경 없이 이전 동기화에 성공했어도 첫 조회에서 `Progressing`인 플랫폼은 리비전까지 확인한다.

| 대상 | 현재 상태와 마지막 동기화 결과에서 확인하는 리비전 |
| --- | --- |
| API Gateway | Gateway Base와 EKS Overlay에 해당하는 최신 배포 태그의 Git SHA |
| Core·Catalog·Ops MySQL, Redis, Elasticsearch, RabbitMQ | 각 차트와 환경별 values에 해당하는 서비스별 최신 배포 태그의 Git SHA |
| Qdrant, Prefect Server, Langfuse | 공식 차트 버전과 values 브랜치의 Git SHA를 소스 순서대로 확인한다. 브랜치 끝과 제품별 최신 values 태그가 같아야 한다. |

1. 배포 입력이 이번 소스와 같으면 이전 커밋의 태그도 유효하다. 태그 누락이나 입력 불일치는 웹 전환을 차단한다.
2. 실제 Application의 프로젝트·소스·배포 대상이 Git 선언과 일치해야 한다. 선택된 대상이 모두 같은 조회 회차에서 `Synced`, `Healthy`, `Succeeded`이고 진행 중인 작업이 없어야 한다.
3. 대상 리비전의 최종 실패, 조회 오류 또는 최신 main·필수 CI 검증 실패 시 웹 빌드를 시작하지 않는다. 빌드 전 검사 실패만으로 정상 배포된 서비스를 되돌리지 않는다. 기존 운영 도메인은 유지한다.

리비전 확인 단계에서는 GitHub 저장소와 EKS를 읽기 전용으로 조회한다. 별도 성공 태그를 발행하거나 Argo CD에 재동기화를 요청하지 않는다.
`release-check`가 실패하거나 생략되면 웹을 전환하지 않는다.
`platform`, `eks`, `bootstrap`은 웹 빌드 전 검사부터 도메인 전환까지 모두 생략한다. 최초 설치에서는 `bootstrap-backend` 성공 후 `platform-rollout`이 15개 상태와 플랫폼 10개 리비전을 확인한다.

### Cluster Autoscaler 경고

`release-check`와 `final-health-check`는 각각 첫 조회 때만 필수 15개와 병렬로 `govbiz-gitops/govbiz-cluster-autoscaler` Application을 조회한다. 등록 여부는 이 Application의 존재로 판단한다. AWS 준비가 끝나지 않아 아직 등록되지 않았다면 조용히 건너뛴다.

- 등록된 경우 `Healthy`와 `Synced` 상태이고 마지막 동기화가 실패하지 않았으면 경고를 표시하지 않는다.
- 비정상 상태, 동기화 실패, 조회 권한 부족, 시간 초과 또는 잘못된 응답은 GitHub Actions에 경고로 표시한다. 이 조회의 프로세스 제한 시간은 10초다.
- Autoscaler 때문에 빌드나 전환을 중단하거나 복구를 기다리지 않는다. 필수 15개 재조회 때 경고를 반복하지 않는다. 최초 설치 시의 별도 동기화 및 헬스체크 검증은 유지한다.

### 웹 빌드 후 최종 상태 확인과 도메인 전환

1. `release-plan`의 검증 모드가 `web`이고 `release-check`가 성공하고 워크플로가 취소되지 않은 경우에만 `web-build`가 시작된다. 최신 CI를 다시 확인하고 배포용 HTML에 승인된 SHA를 표시한다. 기존 운영 화면을 캡처한 뒤 Vercel에 `--prod --skip-domain`으로 배포한다. [배포 스크립트](../scripts/release.py)의 `web-candidate`가 CLI가 반환한 고유 URL을 Vercel API로 조회해 프로젝트, URL, SHA, Production 대상, `READY` 상태와 배포 ID를 확인한다. 이 URL에서 Playwright 검사가 성공해야 `verified_deployment_id`를 다음 작업에 전달한다.
2. `final-health-check`는 CodeBuild에서 이번 배포의 변경 여부와 관계없이 플랫폼 10개(API Gateway, MySQL 3개, Redis, Elasticsearch, RabbitMQ, Qdrant, Prefect Server, Langfuse)와 업무 서비스·평가 실행기 5개(Core, Catalog, AI, Ops, Evaluation Runner)의 Argo CD Application을 한 번씩 병렬 조회한다. 15개 모두 `Healthy`여야 한다. 빌드 후에는 `Progressing`도 기다리지 않고 전환을 차단한다. 상태 누락·조회 실패·기타 상태는 전환을 차단한다. 이 작업에는 Vercel 토큰을 전달하지 않는다.
3. `web-promote`는 고유 URL을 다시 조회한다. 같은 커밋을 다시 빌드했더라도 배포 ID가 Playwright를 통과한 ID와 다르거나 검사 기록이 없으면 전환하지 않는다. 프로젝트·소스 SHA·준비 상태를 확인하고 전환 직전에 최신 main, 필수 CI와 최종 검사 시각을 확인한다. 최종 검사는 현재 워크플로 실행 회차에서 5분 이내에 완료돼야 한다. 전환 후 실제 운영 배포 ID를 대조하고 최신 main과 필수 CI를 다시 검증한다.
4. 전환을 확인한 직후 같은 운영 주소에서 Playwright 검사를 실행한다. 검사에 실패해도 도메인 전환 기록과 화면 검사 결과는 각각 저장한다.

최종 검사 실패 시 기존 운영 도메인을 유지한다. 대기열이나 승인 지연으로 검사 결과가 만료됐거나 전환 작업만 재실행한 경우 `final-health-check`부터 다시 실행한다. 최종 검사는 조회 시점의 상태를 확인하므로 이후 전환 요청 사이의 장애까지 보장하지 않는다.

### 운영 웹 화면 검증

[브라우저 검사](../scripts/web_browser.mjs)는 웹을 배포할 때만 실행한다. 매번 로그인 이력이 없는 Chromium으로 홈(`/`)과 로그인(`/login`)을 PC 1440×900, 모바일 390×844 크기로 각각 연다. GET 요청만 허용하며 비밀번호 입력, 폼 제출, AI 요청은 하지 않는다.

| 검사 | 판정 |
| --- | --- |
| 기존 운영 화면 `before` | [운영 주소](https://govbiz.vercel.app/)를 비교 기준으로 캡처한다. 기존 화면의 오류는 경고로 남기고 신규 배포 검사로 진행한다. 캡처가 없으면 해당 화면은 비교 불가로 표시한다. |
| 신규 배포 `candidate` | [Vercel 배포 고유 URL](https://vercel.com/docs/deployments/promoting-a-deployment)에서 네 화면을 검사한다. 한 화면이라도 실패하면 `web-build`가 실패하고 최종 상태 확인과 도메인 전환을 생략한다. |
| 전환 후 `after` | 운영 주소에서 네 화면을 다시 검사한다. 이때는 실제 운영 미들웨어를 거쳐 API에 연결하고 전환 전 운영 화면과 비교한다. |
| 신규 배포와 전환 후의 통과 조건 | HTML의 `govbiz-release`가 승인된 SHA와 일치하고 주소가 유지돼야 한다. 홈 검색창과 로그인 이메일·비밀번호·제출 버튼이 보이고 활성화돼야 한다. 가로 넘침, 캡처 실패, 콘솔 오류, 처리되지 않은 예외, 리소스 요청 실패, HTTP 4xx·5xx가 있으면 실패한다. 익명 세션 조회 `GET /api/v1/auth/me`의 401과 해당 브라우저 메시지만 제외한다. |
| 화면 차이 | 같은 크기의 첫 화면을 비교한다. RGB 중 한 채널이라도 차이가 16을 넘는 픽셀을 붉게 표시하고 전체 픽셀 대비 비율을 계산한다. 의도한 UI 변경도 있으므로 차이만으로 배포를 실패시키지 않는다. |

[웹 미들웨어](../../../frontend/web/middleware.ts)는 운영 주소에서만 API를 허용한다. 신규 배포 검사에서는 HTML과 정적 파일을 고유 URL에서 받아 실행한다. 브라우저가 요청한 `/api/v1/plan-usage`, `/api/v1/support-programs/readiness`, `/api/v1/auth/me`만 검사 스크립트가 운영 주소에 익명으로 조회해 화면에 전달한다. 쿠키와 인증 헤더는 전달하지 않는다. 다른 API, 외부 호스트, 리디렉션은 차단한다. 이 단계에서 운영 API가 응답하지 않아도 전환을 중단한다. 신규 미들웨어의 실제 연결은 전환 후 검사에서 확인한다.

배포 고유 URL에 Vercel 인증이 필요한 경우에만 [자동화용 보호 키](https://vercel.com/docs/deployment-protection/methods-to-bypass-deployment-protection/protection-bypass-automation)를 아래 GitHub 환경에 등록한다. 키는 신규 검사 단계에서 확인한 배포 호스트의 요청 헤더에만 사용한다. 접근이 거부되거나 인증 화면으로 이동하면 검사에 실패한다.

Actions 요약에서 화면별 오류와 변경률을 확인한다. `web-candidate-<실행 ID>-<시도 번호>`에는 검사에 실패한 경우에도 생성된 PNG와 `report.json`을 7일간 보관한다. `web-browser-<실행 ID>-<시도 번호>`에는 `before/`, `after/`의 PNG·`report.json`과 `diff/`의 강조 이미지를 7일간 보관한다. 콘솔 원문이나 세션 쿠키는 보고서에 기록하지 않는다. 전환 전 자료를 전달하는 `web-baseline-…`은 1일, Vercel 전환 기록 `vercel-release`는 30일간 보관한다.

**전환 후 실패** 시 `web-promote`가 실패해도 이미 전환한 운영 도메인은 유지된다. 이 결과로 EKS 자동 롤백을 시작하지 않는다. 보고서에서 오류가 발생한 화면과 SHA를 확인하고 수정한다. 웹 입력이 그대로인 상태에서 다시 배포해 확인하려면 `workflow_dispatch`에서 `target=all`, `force_web=true`를 선택한다.

**로컬 재현**은 저장소 루트에서 Node 24와 고정된 pnpm 버전으로 실행한다. [웹 CI](../../../.github/workflows/ci.yml)도 같은 빌드와 [테스트](../../gitops/tests/test_web_browser.mjs)를 사용한다. 실제 React 빌드를 임시 로컬 서버에서 제공하고 익명 API 응답을 재현한다. 운영 접속이나 클러스터가 필요하지 않다.

```bash
pnpm install --frozen-lockfile
VITE_CORE_API_BASE_URL=/ pnpm --filter govbiz-web build
pnpm --dir frontend/web exec playwright-core install --only-shell chromium
node --test infrastructure/gitops/tests/test_web_browser.mjs
```

이미 Chrome이 설치돼 있으면 Chromium 설치를 생략하고 마지막 명령 앞에 `GOVBIZ_BROWSER_CHANNEL=chrome`을 붙인다.

### 배포 실행 환경

- GitHub Actions: 동일 main SHA의 필수 CI가 통과한 뒤에만 `release-plan`을 실행한다.
  `runs-on: codebuild-${{ vars.EKS_DEPLOY_PROJECT }}-${{ github.run_id }}-${{ github.run_attempt }}`로
  지정한 CodeBuild 프로젝트가 작업별로 실행되고 종료한다. 최초 설치와 웹 전환 시 같은 프로젝트에서 플랫폼 상태를 병렬로 조회한다. CI 대기 중에는 CodeBuild를 기동하지 않는다.
- CodeConnections: 개인 저장소의 GitHub App 연결이다. AWS 콘솔에서 GitHub 설치를 승인해
  `Available` 상태로 만들어야 한다. 새 연결의 `Pending`은 승인 완료가 아니다.
- CodeBuild: 기존 EKS private subnet에서 AWS 서비스 역할로 이미지를 빌드·발행한다.
  클러스터에는 지정한 Application·Rollout·Deployment의 조회 권한만 가진다.
  `gitops.py build`, `deploy`, `verify-unchanged`는 모두 과도한 쓰기 권한을 차단한다. 배포 전에는 앱이 정지됐는지도 확인한다.
  Docker 빌드 때문에 privileged 모드를 사용한다. [Terraform 배포 설정](../terraform/release.tf)을 반영하면 동일 프로젝트에서 실행기 2개까지 병렬로 사용한다. 운영 워크플로는 한 번에 한 회차만 진행한다.
  일반 배포의 `backend-build`와 `backend-deploy`는 각각 최대 195분이다. `platform-rollout`은 조건부 복구와 나머지 플랫폼 확인을 합쳐 최대 170분, 최초 설치의 `bootstrap-backend`는 165분이다.
  기존 프로젝트는 워크플로 적용 전에 Terraform 변경 계획을 확인하고 리전의 동시 빌드 할당량과 서브넷 여유를 확인한다. 기존 한도가 1이면 두 작업 중 하나가 대기하거나 대기 시간 초과로 실패할 수 있다.
  같은 작업 안에서 [release.py](../scripts/release.py)가 Docker 빌드 최대 2개와 ECR 업로드 최대 2개를 동시에 진행한다.
  예를 들어 Core를 빌드하는 동안 먼저 완성된 Catalog 이미지를 올리면서 다음 서비스의 빌드를 시작할 수 있다.
  상시 실행하는 EC2 GitHub runner나 두 번째 배포용 CodeBuild 프로젝트, S3 소스 ZIP은 만들지 않는다.
  GitHub runner를 위해 EKS API를 `0.0.0.0/0`에 열지 않는다.
- 권한·트리거: webhook은 지정 저장소의 `WORKFLOW_JOB_QUEUED`, 정확한 workflow 이름,
  설정한 운영자 GitHub 숫자 ID를 **하나의 필터 그룹**에서 모두 만족해야 한다.
  GitHub `eks-production` 환경도 main만 허용한다. 허용 운영자 변경은 배포 권한 변경이다.
  PR·다른 운영자가 시작한 실행은 배포 실행기에 연결하지 않는다.
- ECR: 빌드 입력이 바뀐 서비스만 `git-<전체 SHA>` immutable 태그로 발행한다.
  같은 태그가 있으면 digest를 재사용하며, Kubernetes에는 태그가 아닌 digest를 전달한다.
  `git archive`로 추적된 지정 경로만 빌드해 로컬 `.env`·데이터를 제외한다.
- Infra CI에서 [EKS Overlay](../../gitops/applications/overlays/eks/)의 HPA·PDB, 노드 배치, 리소스, 환경변수와 평가 실행기의 네트워크 정책을 검사한다.
  `gitops.py plan`이 변경 대상을 선정하고 `gitops.py deploy`가 실제 설치 기준을 대조한 뒤 태그를 발행한다. 기존 설치 확인에서는 클러스터의 Application과 워크로드를 조회한다. 배포 결과 검증에 필요한 유료 평가 모드는 Ops와 평가 실행기의 Kustomization에서 읽는다. 대상 선정에는 `git diff`만 사용한다.
  최초 설치는 `govbiz-eks/v1.RUN.ATTEMPT`에 전체 배포 기록을 보관한다.
  일반 배포는 준비된 서비스의 Git 태그에 해당 서비스의 설정과 `release-record.json`을 보관한다.
  Ops와 평가 실행기가 함께 변경되면 두 태그가 같은 배포 커밋을 가리킨다. 기존 태그를 덮어쓰지 않는다.
  원본 SHA·ECR digest·CI run/attempt 근거와 공개 환경변수를 보관한다. 클러스터에서 수집한 값은 태그에 넣지 않는다.
- Argo CD: [서비스별 Application 5개](argo-cd.md#서비스별-배포)가 각자 전용 태그를 추적한다. 자동 sync는 켜고 prune·selfHeal은 끈다.
  태그에서 `infrastructure/gitops/applications/overlays/eks/<서비스>/`의 Kustomization을 직접 렌더링한다.
  태그 생성 시 선택한 서비스의 원본 Overlay를 개별 렌더링한다. 평가 실행기만 배포할 때는 두 훅의 입력으로 Ops 원본도 렌더링하고 기존 Ops 이미지를 사용한다. Ops 배포 태그는 추가하지 않는다. 태그 발행 전에는 선택한 서비스의 최종 Overlay만 각각 한 번 렌더링해 이미지 digest, 소스 SHA, 훅과 나머지 리소스를 대조한다.
  공통 환경변수는 Base에서 읽는다. EKS Overlay의 서비스별 `deployment-patch.yaml`에서 환경변수, 노드 배치,
  CPU·메모리, Secret 이름·키와 실행기 결과 PVC 이름을 관리한다. Core와 AI의 자동 확장 정책은 각 서비스의 `hpa.yaml`에 둔다.
  Ops API와 `ops-sync`가 한 환경 설정을 사용하고 PreSync·PostSync Job도 기본적으로 이를 상속한다.
  이미지와 실행 명령은 검증된 태그에서 읽는다. API Gateway는 기존 Kustomize 구성을 별도로 유지한다.
  [최초 설치와 배포 검증](argo-cd.md#최초-설치와-배포-검증)을 참고한다.
- CI 재확인: CodeBuild 내부에서도 GitHub Actions가 제공한 수명이 짧은 토큰으로
  동일 SHA·최신 main·필수 CI를 다시 확인한다. 토큰은 로그·이미지·AWS Secret으로 저장하지 않는다.
  CI 실패·재실행·누락·API 오류는 발행·배포를 중단한다.
- EKS에서는 코드나 최종 배포 설정이 변경된 서비스만 갱신한다.
  `ops-sync`는 Ops Pod에서 함께 실행한다. DB·큐·검색 엔진·Langfuse·PVC·네트워크 기반 자원은 별도 관리한다.
- Vercel: 동일 커밋의 웹·shared 소스만 Production 설정으로 빌드하고 `--skip-domain`으로
  운영 주소 전환을 보류한다. 고유 URL에서 Playwright 검사를 통과하면 필수 Application 15개의 상태와 main SHA, 필수 CI를 다시 검사한 뒤 같은 배포 ID를 `promote`한다.
  [`vercel.json`](../../../frontend/web/vercel.json)의 `git.deploymentEnabled.main=false`는
  CI를 기다리지 않는 기본 Git 자동 배포와 중복 실행을 막는다. 다른 브랜치 Preview 설정은 유지한다.

### 이미지 빌드와 서비스 배포 순서

1. `release-plan`에서 [gitops.py](../scripts/gitops.py)의 `selection()`을 한 번 호출한다. 서비스별 배포 기록의 `sourceSha`부터 배포할 SHA까지 `git diff --name-only --no-renames -z`로 비교한다. 같은 기준 SHA는 한 번만 비교하며 파일 이동은 이전 경로와 새 경로에 모두 반영한다.
   - [빌드 입력](../scripts/release.py)에 해당하는 서비스 코드나 공통 패키지가 바뀌면 해당 이미지를 빌드 대상으로 지정한다.
   - 서비스별 Base나 EKS Overlay만 바뀌면 기존 이미지를 재사용한다. 주석 변경이나 현재 비활성인 구성 파일 수정도 배포 대상에 포함된다.
   - 로컬·통합 테스트 Overlay와 Gateway 변경은 업무 서비스 5개의 배포를 유발하지 않는다.
2. 이미지 빌드 대상이 있으면 계획에 고정된 배포 기준과 원격 태그를 대조한 후 [release.py](../scripts/release.py)를 호출한다. 동일 커밋의 이미지가 ECR에 있으면 그 digest를 재사용한다. 나머지는 서비스별로 최대 2개씩 빌드한다.
3. 빌드가 끝난 이미지부터 최대 2개씩 업로드한다. 업로드 직전에 최신 main과 필수 CI를 확인하고 ECR의 `git-<전체 SHA>` 태그에서 digest를 읽는다.
4. `backend-deploy`는 5개 Application의 현재 리비전과 설치 이미지를 계획에서 기록한 `baselines`, `installed`와 대조한다. 최신 배포 태그가 앞서 있거나 재사용 이미지가 달라져도 태그 발행 전에 중단한다. 기준이 일치하면 계획에 포함된 Core·Catalog·AI를 병렬로 배포한다. 각 서비스의 Kustomize 결과와 설치 상태를 검증하고 태그 발행 직전에 ECR digest와 필수 CI를 다시 확인한다.
5. Ops와 평가 실행기가 함께 바뀌면 둘 다 준비된 뒤 같은 배포 커밋을 만든다. Ops 태그를 먼저 발행하고 PreSync·동기화·실제 배포 결과가 확인돼야 실행기 태그를 발행한다. 한쪽만 바뀌면 해당 앱이 PreSync와 PostSync를 모두 맡는다.
6. 모든 경우에 최신 서비스 태그를 확인한다. Core·Catalog·AI 중 하나만 첫 시도에 배포하고 Gateway 변경도 없으면 직전 동기화에서 확인한 훅과 이미지 결과를 재사용한다. 동시 배포, Ops·실행기, 재시도, 같은 SHA로 이미 배포된 서비스는 최종 상태를 다시 조회한다. 최종 CI 검사와 플랫폼 발행, 변경·미확인 플랫폼의 동기화 검증이 모두 성공해야 웹 전환을 진행한다.

### DB 하위 호환성 검사

[검사 코드](../../release/schema_compatibility.py)는 Git에 기록된 마이그레이션 파일을 읽는다. 운영 DB에 연결하거나 SQL·Python 마이그레이션을 실행하지 않는다.

- Infra CI는 PR의 기준 커밋 또는 push 직전 커밋과 비교한다. 수동 실행과 새 브랜치에서는 직전 부모 커밋을 사용한다.
- 일반 EKS 배포는 이미지 발행 전에 각 서비스의 설치된 소스 SHA부터 누적 변경을 다시 검사한다. 롤백 직후에는 실패한 소스 SHA의 마이그레이션까지 보호한다. 예를 들어 V78 적용 후 이전 앱으로 복구했다면 V78을 수정하거나 삭제하지 않고 V79로 보완한다.
- Core·Catalog의 Flyway SQL과 Ops의 Django migration은 기존 파일 수정·삭제·이름 변경과 중복·낮은 버전을 차단한다. 새 버전은 기존 테이블에 NULL을 허용하는 단순 컬럼 추가 또는 독립적인 테이블 생성만 자동 승인한다.
- 컬럼 삭제·이름 변경·타입 변경, 필수 필드 추가, 외래 키, 데이터 변경, Django의 `RunSQL`·`RunPython` 등 자동으로 호환성을 판단할 수 없는 변경은 중단한다. 필요한 경우 기존 필드와 병행해 새 필드를 도입하고 별도의 전환 계획 및 호환성 테스트를 검토한다.
- 정적 검사는 이전 코드의 모든 읽기·쓰기와 데이터 의미까지 보장하지 않는다. 기존 MySQL 8.4 CI와 실행 중인 앱의 준비 상태 검사도 유지한다.

### 서비스별 자동 롤백

일반 EKS 배포에서 [gitops.py](../scripts/gitops.py)의 `deploy_group()`은 서비스별로 실패를 판단한다. 예를 들어 Catalog가 정상 배포된 뒤 AI 동기화가 실패하면 AI만 복구한다. 다른 서비스 배포가 이미 시작됐다면 해당 서비스의 검증은 계속한다.

1. 새 태그 발행 직전에 직전 Application의 `Synced`, `Healthy`, `Succeeded` 및 동기화 결과 리비전을 확인한다. Git 배포 기록의 소스 SHA와 이미지 digest도 실제 워크로드와 대조한다.
2. 이번에 발행한 리비전의 동기화가 `Failed` 또는 `Error`로 끝나면 복구를 시도한다. 20분의 배포 대기 시간이 끝난 경우에는 같은 리비전의 동기화 실패가 확인되거나 동기화 성공 후에도 `Degraded`, `Progressing`, `Missing`이 지속될 때만 시도한다. 진행 중인 Argo 작업을 취소하지 않는다.
3. `rollback_service()`가 ECR에서 이전 이미지 digest의 존재를 확인한다. 직전 정상 소스와 이미지로 Kustomize 설정을 다시 구성하고 이전 배포 커밋의 해당 서비스 Base·Overlay 파일과 일치하는지 검사한다. 이미지 재빌드와 기존 태그 변경은 없다.
4. 현재 main과 필수 CI 근거, Application 소유권, 최신 서비스 태그 및 실패 상태를 다시 확인한다. 확인에 실패하거나 더 최신 태그가 있으면 복구 태그를 발행하지 않는다. Git에서 새 태그를 감지한 Argo CD가 기존 자동 동기화 정책으로 반영한다.
5. 각 복구 태그 발행 후 서비스별로 최대 20분간 Argo 동기화 결과, 실제 워크로드의 이전 소스 SHA·이미지 digest, 운영 조건, 최신 서비스 태그를 검증한다. **복구에 성공해도 원래 배포는 실패로 종료**하고 웹 빌드와 전환을 차단한다. 복구가 실패해도 추가 롤백을 반복하지 않는다.

공동 배포를 포함한 다섯 서비스의 일반 배포 태그는 `v1.RUN.PATCH`에서 실행 회차별로 홀수 번호를 쓰고 다음 짝수 번호를 복구용으로 예약한다. 예를 들어 `govbiz-core/v1.123.1`이 실패하면 `govbiz-core/v1.123.2`로 복구한다. 같은 Actions 실행의 2회차는 `govbiz-core/v1.123.3`부터 시작한다. 최초 설치는 기존 태그 규칙을 유지한다.

`eks-release` 아티팩트의 `rollback-<서비스>.json`은 복구 사유와 실패·기준 리비전, 복구 커밋·태그 및 마지막 단계를 기록한다. `verified`만 복구 확인 완료를 뜻한다. `skipped`는 해당 실패를 다시 확인할 수 없거나 더 최신 태그가 있는 경우다. 중단 시에는 [Git에 남은 복구 기록](#단독-롤백-도중-actions가-중단된-경우)과 실제 Argo 상태를 확인한다.

최초 설치와 로컬 배포는 자동 롤백 대상에서 제외한다. Helm 배포는 아래 조건을 따른다. 단순 조회 오류, 다른 서비스 장애, 웹 검사 실패는 복구 사유가 아니다. DB 스키마·데이터·Secret 값은 복구하지 않으며 `prune: false`이므로 실패한 버전에서 새로 만든 리소스가 남을 수 있다. API와 DB는 직전 버전과 호환되도록 변경한다.

#### Helm 설정의 조건부 자동 롤백

[platform_release.py](../../gitops/scripts/release/platform_release.py)는 각 Application의 마지막 태그와 이번 커밋의 입력을 비교한다. 최초 설치는 기존 순서를 유지한다. 일반 배포에서는 `platform-publish` 발행 성공 후 [platform-rollout](../scripts/platform_rollout.py)과 `backend-deploy`를 각각 필요한 경우에만 병렬로 실행한다. 조건부 복구 대상이 없어도 직접 발행한 배포나 미완료 배포는 확인한다. 플랫폼 단독 배포는 `backend-deploy`를 생략한다. 기존 EKS 읽기 권한과 Git 발행 권한을 사용한다.

| 변경 범위 | 처리 |
|---|---|
| 자체 MySQL 3개·Redis·Elasticsearch·RabbitMQ | EKS values의 CPU·메모리 요청량 및 한도, `nodeSelector`만 허용 |
| Qdrant·Prefect Server·Langfuse | 해당 워크로드의 위 설정과 헬스체크의 초기 지연·주기·시간 제한·성공 및 실패 횟수만 허용 |
| Cluster Autoscaler | CPU·메모리와 노드 선택만 허용. 미설치 시 설정만 발행하고 설치된 경우에만 복구를 시도한다. 상태 이상은 기존처럼 경고로 처리한다. |
| 이미지, 차트 버전·템플릿, Secret 참조, PVC, 환경변수, 데이터 옵션, 복제본, PDB, RBAC, 네트워크 정책, 검사 명령 등 | 하나라도 함께 바뀌면 그 Application은 기존 발행 절차를 따르고 자동으로 되돌리지 않는다. |

`platform-publish`가 작성하는 `rollout_plan`은 한 줄짜리 JSON이다. `sourceSha`는 이번 소스 커밋, `runId`와 `attempt`는 계획을 만든 실행과 시도 번호다. `baselines`에는 대상별 직전 태그의 버전 번호와 커밋 SHA를 기록한다. 예를 들어 Redis의 직전 태그가 `govbiz-data-eks/redis/v1.11.1`이면 `baselines.redis.version`은 `[11,1]`이다. 대상이 없으면 `{}`를 전달한다. 직접 발행한 변경이나 미확인 리비전이 있으면 빈 계획이어도 검증한다. 최초 설치는 이 절차를 건너뛴다.

1. CodeBuild는 `PLATFORM_ROLLOUT_PLAN`을 읽고 실행 ID와 소스 SHA, 대상별 기준 태그와 커밋을 확인한다. 계획이 누락되거나 다른 실행의 태그로 바뀌면 배포를 차단한다. Helm 변경 범위와 복구 가능 여부는 다시 계산하지 않는다. 발행 직전 공식 차트의 values 브랜치, Application의 소스와 동기화 정책, `Synced`·`Healthy`·`Succeeded` 상태와 성공 리비전을 확인한다.
2. 대상별로 병렬 실행한다. 발행 직전 최신 main과 필수 CI 근거를 다시 확인한다. 배포 태그는 `v1.<실행 ID>.<시도 번호 × 2 − 1>`이며 다음 짝수 번호를 복구용으로 예약한다.
3. Argo CD가 최초 시도 후 최대 5회 재시도한다. 진행 중인 작업이 없고 이번 리비전의 동기화가 `Failed`·`Error`로 종료되거나 동기화 성공 후 배포 확인 기한인 30분(Langfuse 50분)이 지나도 `Degraded`·`Progressing`·`Missing`이면 한 번만 복구를 시도한다. 공식 차트는 차트 버전과 values 커밋이 모두 일치해야 한다. 조회 오류, 진행 중인 동기화, 다른 리비전의 실패나 새 배포가 확인되면 덮어쓰지 않는다.
4. 자체 차트는 이전 정상 커밋을 가리키는 새 태그를 발행한다. 공식 차트는 실패한 배포 커밋 위에 직전 정상 Git 트리를 담은 복구 커밋을 만든다. 제품별 values 브랜치와 이력 태그를 한 번의 원자적 Git 푸시로 갱신한다. 다음 배포도 이 이력을 유지하면서 검증된 소스 트리를 반영한다.
5. 복구 결과를 최대 30분(Langfuse 50분) 확인한다. 성공한 다른 Application은 유지한다. 필수 대상이 실패하면 복구에 성공해도 웹 전환을 차단한다. 동시에 실행 중인 업무 서비스와 Gateway는 각자 검증과 복구를 마치며 성공한 배포를 함께 되돌리지 않는다. `platform-rollout-<시도 번호>` 아티팩트의 제품별 JSON에서 `verified`는 배포 성공, `restored`는 이전 설정 복구 확인, `not-installed`는 미등록 Autoscaler의 설정 발행을 뜻한다.

같은 워크플로의 후속 시도에서 이전 계획을 재사용하면 이미 성공한 필수 대상은 배포 리비전과 Argo CD 정상 상태를 확인한 뒤 건너뛴다. 복구된 대상은 직전 설정과 일치하는 복구 태그를 기준으로 다시 배포한다. 공식 차트는 values 브랜치 이력을 보존하기 위해 커밋 SHA가 달라질 수 있어 이때 Git 트리도 대조한다. 설치가 선택적인 Autoscaler의 상태 이상은 경고로 처리한다.

설정 복구가 실제 Pod 복구를 보장하지는 않는다. 복구가 중단되면 Argo CD에서 실패 리비전, StatefulSet과 Pod 이벤트, 볼륨 연결 및 이미지 상태를 확인한다. PVC와 Secret을 삭제하거나 DB를 자동 복원하지 않는다.

#### API Gateway 자동 롤백

일반 배포에서는 `backend-deploy`가 배포 기록을 대조할 때 체크아웃한 SHA를 확인한다. 같은 작업에서 Gateway를 처리할 때는 이 검사를 반복하지 않는다. `target=platform`에서는 Gateway 단계가 직접 체크아웃 SHA를 확인한다. 두 경로 모두 최신 CI와 원격 태그, Core·Ops의 실제 리비전과 라우팅을 확인한다.

일반 배포와 `target=eks`에서 `release-plan`은 업무·평가 5개와 Gateway의 원격 태그를 한 번에 조회한다. Gateway의 Base·Overlay를 직전 배포와 비교하고 Markdown은 제외한다. 결과는 `plan.gateway`와 배포 기록의 `selection.gateway`에 변경 여부(`changed`), 기준 태그 버전(`version`), 커밋(`sha`)으로 기록한다. Gateway만 변경되면 업무 이미지 빌드는 생략한다.

[backend-deploy](../scripts/gitops.py)는 서비스 배포를 시작하기 전에 원격 태그를 다시 조회한다. Gateway가 미변경이어도 버전이나 커밋이 달라졌다면 중단한다. 같은 커밋에 새 태그가 붙은 경우도 포함된다. 이때는 전체 워크플로를 재실행해 계획을 갱신한다. Gateway가 변경됐다면 아래 선행 조건을 확인한 뒤 라우팅을 검증한다. 태그 발행 직전에는 원격 태그와 실제 Core·Ops 리비전을 다시 확인한다.

| 변경된 업무 대상 | Gateway 시작 조건 |
| --- | --- |
| Core·Ops 모두 미변경 | 플랫폼 발행 성공과 전체 이미지 준비, 설치 상태, 배포 기준을 확인한 뒤 시작한다. Catalog·AI·실행기 단독 배포나 Helm 작업은 기다리지 않는다. |
| Core 또는 Ops 변경 | 변경된 대상의 배포 및 리비전 검증 성공을 기다린다. 둘 다 바뀌면 양쪽 모두 확인한다. |
| Ops·실행기 공동 변경 또는 중단된 공동 배포 재개 | Ops가 다시 복구될 수 있으므로 실행기 PostSync와 검증까지 성공해야 한다. |

선행 작업이 실패하면 복구에 성공해도 Gateway 태그를 발행하지 않는다. 배포 계획에서 확인한 기존 리비전과 성공한 작업의 새 리비전을 실제 Core·Ops 상태와 대조한다. 독립적인 작업의 실패는 해당 작업에서 처리하고 웹 전환을 차단한다.

`target=platform`에서는 업무 배포를 생략하고 필요한 `backend-deploy`와 `platform-rollout`을 병렬로 실행한다. Gateway가 바뀌면 `backend-deploy`에서 업무 배포 계획이나 이미지 빌드 없이 현재 설치된 Core·Ops를 기준으로 라우팅을 검사하고 Gateway만 배포한다. 변경이 없으면 이 Job도 생략한다. 최초 설치는 `platform-publish`와 `bootstrap-backend`가 병렬 발행하고 `bootstrap.py`가 등록과 동기화를 확인한다.

1. Gateway의 최신 배포 태그가 Argo CD에서 `Synced`, `Healthy`, `Succeeded`인 직전 정상 커밋인지 확인한다. Core·Ops도 각각 성공한 동기화 리비전을 사용한다.
2. 직전 및 신규 Gateway와 현재 Core·Ops의 Kustomize 결과를 검사한다. Ingress의 `/api` 경로가 Gateway로 연결되고 NGINX가 `/api/v1/ops`와 하위 경로를 Ops로, 그 외 API를 Core로 전달해야 한다. Service DNS와 포트, Pod 선택자와 대상 포트, NetworkPolicy의 송신 규칙, NGINX 이미지 digest를 확인한다. 호환되지 않으면 새 태그를 발행하지 않는다. 이 검사는 실제 HTTP 응답이나 API 본문의 호환성까지 보장하지 않는다.
3. `govbiz-platform-eks/api-gateway/v1.RUN.PATCH`의 홀수 회차 태그로 배포한다. 해당 리비전의 동기화가 `Failed` 또는 `Error`로 종료되거나, 동기화 성공 후 최대 30분을 기다려도 `Degraded`, `Progressing`, `Missing`이면 복구를 시도한다. 실행 중인 작업이나 리비전이 다른 실패는 건드리지 않는다.
4. 최신 main과 필수 CI, Gateway 태그와 실패 상태, Core·Ops의 정상 상태와 리비전을 다시 확인한다. 조건이 유지되면 다음 짝수 태그를 직전 정상 커밋에 붙인다. Argo CD가 해당 커밋의 고정 NGINX 이미지, 설정, Ingress, Service, HPA와 NetworkPolicy를 함께 반영한다. Core·Ops는 그대로 유지한다.
5. 최대 30분간 복구를 확인한다. `gateway-<시도 번호>` 아티팩트의 `gateway.json`에 이전·신규 커밋과 이미지, 업무 서비스 리비전, 태그와 진행 상태를 남긴다. `restored`여도 배포 작업은 실패로 끝나며 웹 전환은 차단된다. 일반 배포와 `target=platform` 모두 중단된 Gateway 복구를 이어갈 수 있다. 복구 리비전 자체의 동기화가 실패하면 자동 재실행을 멈춘다.

#### 단독 롤백 도중 Actions가 중단된 경우

Core·Catalog·AI·Ops·평가 실행기를 각각 배포할 때와 API Gateway를 배포할 때 적용한다. 예를 들어 Core와 Catalog 복구 중 Core가 먼저 끝난 뒤 러너가 중단되면 새 러너는 Catalog 복구만 이어간다. 기존 Ops·평가 실행기 공동 롤백은 [별도의 순서](#공동-롤백-도중-actions가-중단된-경우)를 유지한다. 최초 설치, 로컬 배포, Helm 기반 플랫폼과 웹 배포는 이 재실행 대상에서 제외한다.

[`eks-rollback-watch.yml`](../../../.github/workflows/eks-rollback-watch.yml)은 원본 저장소의 `main` 배포가 종료되고 `backend-deploy`가 실패하거나 시간 초과됐을 때 동작한다. [감시기](../scripts/rollback_watch.py)는 로그나 아티팩트가 없어도 원격 Git 태그로 대상별 진행 상태를 확인한다. 현재 시도에 미완료 대상이 하나 이상이면 같은 실행의 `backend-deploy` 재실행을 한 번 요청한다. **실행 ID당 최대 두 번**으로, 1회차와 2회차가 끝날 때만 요청한다. 수동 재시도도 같은 시도 번호를 사용한다.

진행 태그는 `govbiz-rollback/<실행 ID>/<시도 번호>/<대상>/` 아래에 저장한다. Argo CD가 추적하는 배포 태그와 경로가 다르므로 진행 태그를 추가해도 Pod가 바뀌지 않는다.

| Git에서 확인한 상태 | 새 러너의 처리 |
| --- | --- |
| `pending/<소스 SHA>/<실패 패치 번호>/<실패 사유>` | 실패한 서비스 커밋과 직전 정상 태그를 대조한다. 이전 ECR 이미지와 배포 설정을 검증하고 복구 커밋을 준비한다. |
| `prepared`가 있고 서비스 복구 태그가 없음 | 저장된 복구 커밋의 파일 전체를 재구성한 결과와 비교한다. 원래 실패가 여전히 확인될 때만 예약된 짝수 태그를 발행한다. |
| 복구 태그가 이미 발행됨 | 같은 리비전의 동기화와 실제 이미지·소스 SHA·필수 훅을 확인한다. 새 이미지나 배포 태그를 만들지 않는다. |
| Gateway의 `pending` | 이 태그는 직전 정상 Gateway 커밋을 가리키며 경로 끝에 당시 Core·Ops 리비전을 기록한다. 두 서비스의 상태와 라우팅을 재검사한다. 기존 커밋을 그대로 사용하므로 `prepared`가 필요 없다. |
| `verified` 또는 `blocked` | 복구가 확인됐거나 검증이 거부된 대상은 건너뛴다. |

예를 들어 `govbiz-core/v1.123.1`이 실패했다면 2회차에서도 원래 복구 태그 `govbiz-core/v1.123.2`를 사용한다. 진행 기록만 새 시도 번호에 남긴다. Ops 또는 평가 실행기를 단독으로 복구할 때는 상대 서비스의 정상 리비전과 이미지, 접수 중지 ID도 확인한다. 이미 발행한 복구 훅을 다시 실행하지 않는다.

취소된 실행, 진행 태그가 없거나 모호한 대상, 더 최신 배포가 있는 대상은 자동 재실행하지 않는다. 새 러너는 최신 main과 필수 CI를 다시 확인한다. 복구 검증이 끝나면 `ROLLBACK_VERIFIED`를 남기고 원래 배포는 실패로 유지해 웹 전환을 차단한다. GitHub가 종료를 감지하고 새 러너가 준비돼야 재개할 수 있다. 진행 태그 발행 전 중단, `blocked` 또는 횟수 소진 시에는 운영자가 Argo CD 상태와 배포 이력을 확인한다.

실행 ID가 123이면 다음 명령으로 모든 시도의 단독 복구 기록을 조회할 수 있다.

```bash
git ls-remote --refs origin 'refs/tags/govbiz-rollback/123/*'
```

#### Ops와 평가 실행기 공동 복구

공동 배포의 Ops와 실행기는 직전 정상 버전이 서로 다를 수 있다. 두 Application의 배포 전 리비전을 각각 기록하고 실제로 발행된 태그와 Argo CD의 실패 리비전을 대조한다.

| 실패 지점 | 복구 순서 | 접수 복원 |
|---|---|---|
| 실행기 태그 발행 전 Ops 동기화 실패 | 실행기가 직전 정상 상태인지 확인하고 Ops API와 `ops-sync`만 복구 | Ops PostSync |
| 실행기 동기화 또는 PostSync 실패 | 두 이미지와 설정을 먼저 검증하고 Ops 복구 완료 후 실행기 복구 | 실행기 PostSync |
| 태그 발행 중 통신 오류 등으로 실패 리비전 미확인 | 자동 복구를 시작하지 않고 실제 태그와 Argo 상태 확인 | 기존 중지를 강제로 해제하지 않음 |

1. 두 서비스의 직전 정상 ECR digest를 확인한다. 복구할 각 서비스의 원래 소스 SHA와 Base·Overlay를 대조하고, 실행기 복구 훅에는 복구할 Ops의 이미지와 설정을 사용한다. 이전 DB 스키마로 되돌리지 않는다.
2. Ops 복구 PreSync는 접수 중지와 활성 평가만 확인한다. 실패한 배포가 남긴 접수 중지는 원래 ID로 유지한다. 실행기 PostSync가 이미 성공했다면 복구 ID로 새로 중지한다. 운영자의 중지·변경은 보호한다.
3. 두 서비스가 변경된 경우 Ops에는 PreSync만 둔다. Ops 복구 태그의 동기화, 훅, 이미지, 소스 SHA, 정상 상태와 최신 태그를 확인한 뒤에만 실행기 복구 태그를 발행한다. 실행기 PostSync가 평가 환경과 Prefect 등록을 확인한 뒤 접수를 이전 상태로 되돌린다.
4. 같은 Actions 실행에서 최초 공동 배포가 `v1.123.1`이면 각 서비스의 복구 태그는 `v1.123.2`다. Ops 성공 후 중단돼 2회차에서 원래 실행기 태그 발행을 이어가다가 실패하면 원래 접수 ID를 확인하고 `v1.123.4`로 복구한다.

#### 공동 롤백 도중 Actions가 중단된 경우

[격리형 GitHub Actions·kind 실증 절차와 측정 기준](../../gitops/scripts/smoke/joint_rollback/README.md)에서 Ops 복구 후 실행기 복구 직전에 일회성 러너 컨테이너를 강제 종료하고 자동 재시도와 평가 접수 복원을 확인한다. 별도 비공개 저장소에서만 실행한다.

[`eks-rollback-watch.yml`](../../../.github/workflows/eks-rollback-watch.yml)이 `EKS and Vercel release` 종료 이벤트를 받는다. 감시 작업은 GitHub 호스팅 러너에서 [`rollback_watch.py`](../scripts/rollback_watch.py)를 실행한다. EKS 배포가 활성화된 원본 저장소의 `main`만 대상으로 한다.

1. Ops와 실행기의 정상 이미지와 복구 설정을 모두 확인하면 첫 복구 태그 발행 전에 `govbiz-joint/<실행 ID>/<시도>/<소스 SHA>/<복구 패치 번호>/<Ops 복구 SHA>/<실행기 복구 SHA>` 태그를 만든다. 이 태그는 실패한 공동 배포 커밋을 가리킨다. Argo CD가 추적하는 서비스별 태그와 접두어가 달라 배포를 일으키지 않는다.
2. 두 서비스와 접수 복원을 검증한 시도에는 같은 실행 ID·시도 아래 `verified`를 기록한다. 복구 진행 중 영구 오류나 검증 거부가 발생하면 `blocked`를 기록한다. 중단이나 재시도 가능한 일시 오류는 진행 중으로 남는다.
3. 감시 작업은 해당 시도의 `backend-deploy` 실패·시간 초과를 확인한다. 공동 복구 로그가 없거나 로그 API를 읽을 수 없으면 현재 시도의 유일한 진행 태그를 찾는다. 최신 main, 원래 두 배포 태그와 실패 커밋, 발행된 복구 태그의 순서와 SHA를 대조한다. 로그에 완료나 거부가 명시됐거나 태그와 충돌하면 중단한다.
4. 조건을 만족하면 동일 실행의 실패한 Job만 재실행 요청한다. 최초 시도와 두 번째 시도 종료 후 한 번씩 최대 두 번이다. 수동 재실행도 같은 시도 번호를 쓴다. 감시 작업은 `contents: read`와 `actions: write`만 사용한다.
5. 새 러너는 원격 서비스 태그, CI, Argo CD 상태와 복구 대상을 다시 검증한다. Ops 복구가 끝났다면 기존 리비전을 재확인하고 남은 실행기 복구를 진행한다. 복구 성공 후에도 실패한 배포의 웹 전환은 차단한다.

취소, 진행 태그와 로그가 모두 없는 경우, 출처 불일치, 종료 표시, 다른 배포 개입은 자동 복구 대상에서 제외한다. GitHub가 작업 종료를 감지하고 감시 워크플로를 실행할 수 있어야 하며 새 러너도 필요하다. Git 또는 GitHub API 장애 시 감시 결과와 태그를 대조한 뒤 같은 실행의 실패한 작업을 수동 재실행한다. 진행 태그 발행 전 로그로 중단을 확인하는 기존 경로와 이미 존재하는 서비스 태그 재검증은 유지한다.

| 중단 지점 | 재실행 시 처리 |
| --- | --- |
| 실행기 동기화 실패 후 첫 복구 태그 발행 전 | 같은 실행의 공동 배포 리비전과 실패를 확인한 뒤 Ops부터 복구한다. 시간 초과만 의심되면 최대 20분 동안 상태를 다시 확인한다. |
| Ops 복구 태그 발행 후 | 발행된 태그의 설정과 원래 접수 ID를 확인한다. Ops 동기화와 PreSync가 정상일 때만 동일한 버전의 실행기 복구 태그를 발행한다. |
| 실행기 복구 태그 발행 후 | 태그를 다시 발행하지 않고 두 서비스의 동기화와 필수 훅, 이미지, 소스 SHA를 확인한다. |

접수 상태는 실행기 PostSync가 평가 환경을 검증한 뒤 원래 중지 ID로 복원한다. 배포 전부터 중지 상태였다면 계속 중지한다. 운영자가 접수 상태를 변경했거나 최신 태그·대상·CI 검증이 일치하지 않으면 강제로 덮어쓰지 않는다. 복구 자체가 실패한 경우에는 Argo CD 작업과 Ops 접수 이력을 확인한다.

첫 시도의 `eks-release`, 재실행의 `eks-release-<시도 번호>`에서 `rollback-evaluation.json`을 확인한다. `restored`는 확인한 서비스 목록이며 `verified`가 전체 복구 완료다. 복구가 끝나도 원래 배포는 실패로 유지하고 웹 전환을 차단한다. 복구 재실행의 로그에는 `JOINT_ROLLBACK_VERIFIED`가 남는다. 같은 실행을 다시 시도하면 복구 결과만 재확인한다. 새 배포는 새 워크플로에서 시작한다.

#### Ops 단독 복구와 접수 상태

1. 실행기의 최신 태그, 설치된 리비전, 이미지와 정상 상태를 다시 확인한다. 실행기가 변경됐거나 정상이 아니면 자동 복구를 중단한다.
2. 직전 정상 Ops 이미지와 배포 설정으로 API와 `ops-sync`를 함께 복구한다. Deployment의 `govbiz.io/ops-recovery-tag`는 PreSync 실패로 Pod가 교체되지 않은 경우에도 복구 동기화를 유도한다.
3. 복구 PreSync는 이전 Ops 이미지에서 지원하는 `argo_release prepare --runner-only`로 접수 중지 소유권과 활성 평가를 확인한다. DB 마이그레이션과 프롬프트 초기화를 재실행하지 않는다. 적용된 DB 변경은 유지한다.
4. 이전 Ops가 Readiness에서 스키마를 확인하고 Argo CD가 정상 상태를 확인한 뒤 PostSync가 평가 환경을 검사한다. 실패한 배포의 중지가 남아 있으면 같은 ID로 이전 접수 상태를 복원한다. 이미 PostSync를 마쳤다면 새 복구 ID로 접수를 제어한다. 운영자의 중지는 해제하지 않는다.
5. `rollback-ops-service.json`에서 `admissionTag`와 복구 상태를 확인한다. 복구 검증 실패 시 접수를 강제로 열지 않는다.

#### 평가 실행기 단독 복구와 접수 상태

Ops가 변경되지 않은 실행기 배포에 적용한다. 같은 워크플로에서 Core·Catalog·AI가 함께 배포돼도 각각 독립적으로 복구한다.

1. 복구 태그를 발행하기 전에 Ops의 최신 태그, 실제 리비전, 이미지와 정상 상태를 확인한다. 실행기 배포 시작 이후 Ops가 바뀌었다면 중단한다.
2. 직전 정상 실행기의 이미지와 Base·Overlay를 복원한다. 훅은 이번 배포에 사용한 Ops 설정과 현재 Ops 이미지로 다시 만든다. PreSync에서 실패해 기존 Pod가 그대로인 경우에도 동기화할 수 있도록 Deployment 메타데이터에 `govbiz.io/runner-recovery-tag`를 기록한다. 이 표식은 Pod 템플릿에 넣지 않는다.
3. 일반 태그가 `govbiz-evaluation-runner/v1.123.1`이고 복구 태그가 `govbiz-evaluation-runner/v1.123.2`여도, 접수 중지가 남아 있으면 두 복구 훅 모두 원래 ID `govbiz-eks/v1.123.1`을 사용한다. 이미 PostSync가 성공했다면 복구용 ID `govbiz-eks/v1.123.2`로 새로 중지한다.
4. PreSync는 `--runner-only`로 접수 소유권과 진행 중인 평가를 확인한다. DB 마이그레이션과 프롬프트 초기화는 실행하지 않는다. PostSync는 평가 환경과 Prefect 등록을 검증한 뒤 접수를 배포 전 상태로 되돌린다. 원래 중지 상태였다면 중지를 유지한다. 운영자가 접수 상태를 변경했거나 검증이 실패하면 강제로 열지 않는다.
5. `rollback-evaluation-runner.json`의 `admissionTag`로 Ops 접수 이력을 확인한다. 복구가 완료되지 않았다면 Argo CD 훅 결과와 접수 상태를 함께 확인한다.

### 부분 실패와 재시도

- 중단된 롤백이 있으면 같은 실행에서는 미완료 복구부터 처리한다. 복구 검증을 통과해도 해당 시도에서 신규 배포를 이어가지 않는다.
- `platform-publish`, `release-plan`의 업무 계획 단계 또는 필요한 `backend-build`가 실패하거나 취소되면 `backend-deploy`는 생략된다. 업무 계획이 성공하고 Vercel 조회만 실패하면 업무 빌드와 배포는 진행할 수 있다. 이때 워크플로는 실패하며 웹을 전환하지 않는다. 빌드나 업로드 실패 시 대기 중인 이미지 작업을 중지한다.
- 배포 도중 실패하면 후속 태그 발행과 웹 전환을 차단한다. 이미 발행된 태그의 동기화는 계속될 수 있다. 일부 서비스가 반영돼 설치 기준이 달라졌다면 전체 워크플로를 다시 실행해 배포 계획을 갱신한다.
- 같은 최신 main 커밋으로 배포를 다시 실행하면 서비스별 최신 태그의 배포 기록을 실제 동기화 커밋과 대조한다. 반영된 서비스는 건너뛰고 ECR에 남은 이미지는 재사용한다. 새 이미지가 필요한 서비스만 다시 빌드한다.
- Ops가 성공하고 실행기 태그 발행 전에 중단된 경우 기존 Ops 배포 커밋의 소스 SHA, 두 이미지, 실행기 설정과 이전 리비전을 대조한다. 일치하면 원래 배포 ID로 실행기 태그만 발행한다. 이때 PostSync가 원래 중지한 평가 접수를 복구할 수 있다.
- Git의 최신 태그가 아직 Argo CD에 반영되지 않았으면 동기화 결과를 먼저 확인한다. 서비스별 복구 조건을 충족하지 못했거나 평가 실행기 이미지가 일치하지 않으면 운영자가 원인을 확인한다. [배포 실패와 데이터 보호](#배포-실패와-데이터-보호)를 따른다.
- Actions의 `eks-release` 아티팩트(배포 재시도 시 `eks-release-<시도 번호>`)에는 배포 시 `backend-deploy`가, 변경이 없으면 `release-check`, `backend-reuse` 중 검증을 수행한 작업이 `release.json`을 보관한다. 일반 배포는 태그 발행 시도 전에 서비스별 `release-<서비스>.json`을 기록하며, 동기화 확인 후 `verified` 목록을 추가한다. Ops와 실행기를 묶어 배포하면 `release-ops-service.json`에 함께 기록한다. 파일 생성만으로 배포 성공을 판단하지 않는다.

Core와 Catalog는 컨테이너 내부의 `/root/.gradle` 경로를 유지한다. BuildKit 캐시 ID는
[Core](../../../backend/core-service/Dockerfile)의 `govbiz-core-gradle`과
[Catalog](../../../backend/catalog-service/Dockerfile)의 `govbiz-catalog-gradle`로 나눈다.
같은 서비스의 빌드끼리만 캐시 쓰기 잠금을 공유한다. 로컬 개발용 빌드 순서는 유지한다.

운영 배포 워크플로는 한 회차씩 실행하며 새 push로 진행 중인 배포를 취소하지 않는다. 회차 안에서는 동일한 CodeBuild 프로젝트의 두 실행기가 독립적으로 작업한다.
한 번의 실행 안에서는 준비된 Application부터 병렬로 동기화한다.
최초 설치에서는 [설치 도구](bootstrap.md#단계별-등록과-재시도)가 Ops·Catalog·AI·Core를 병렬 등록하고 네 서비스가 모두 정상일 때 평가 실행기를 등록한다. CodeBuild도 네 서비스의 리비전·이미지·필수 훅을 병렬로 검증한 뒤 실행기를 검증한다. 일반 배포에서 평가 실행기는 Ops와 함께 변경된 경우에만 Ops 완료를 기다린다.
오래된 SHA는 이미지·태그 발행 및 Vercel 전환 전에 거절한다. 같은 SHA의 이미지는 재사용하지만,
배포 입력이 동일하면 새 업무 태그를 만들지 않는다.
Argo CD가 Rollout과 Deployment의 준비 상태와 훅 성공 여부를 판정한다. `gitops.py deploy`는 Application의
`Synced`·`Healthy`와 작업의 `Succeeded`를 확인하고 두 리비전을 배포 기록과 대조한다.
동기화 결과에서 필수 Job의 이름과 훅 유형이 누락되면 다음 단계로 진행하지 않는다.
워크로드의 Pod 템플릿에 지정된 소스 SHA와 컨테이너별 이미지 digest도 배포 기록과 대조한다.
Secret 참조·PVC 연결·일반 환경변수·노드 배치가 배포 태그와 다른지는 Argo CD가 감지한다. 기존 Application이 `OutOfSync`이면 새 태그 발행을 중단한다.
Infra CI가 Secret 이름·키, 추가 PVC나 `envFrom` 유무와 평가 결과 PVC 이름을 검사한다. Catalog·Ops·평가 실행기의 렌더링 결과는 `replicas: 1`과 `Recreate`를 유지해야 한다.
기존 설치에서 배포 도구는 다섯 서비스의 목표 복제본 수(`spec.replicas`)가 양의 정수인지 배포 전에만 확인한다. Core·AI Rollout는 고정 복제본 수를 지정하지 않으며 Argo CD의 기본 비교 정책을 사용한다. Core·AI의 복제본 수는 Kubernetes HPA가 관리하고 나머지 세 서비스의 설정 차이는 Argo CD가 감지한다. 동기화 후에는 복제본 수를 다시 읽어 판정하지 않는다.
Core 문서 작업과 유료 평가 모드에 대한 운영 조건도 유지한다. 새 태그 자체의 환경변수와 노드 배치는 발행 전에 훅까지 포함해 검증한다.
실패·시간 초과·main 변경을 감지하면 남은 태그 발행과 Vercel 전환을 차단한다. 이미 발행한 태그의 Argo 실행은
workflow 종료만으로 취소되지 않으므로 실패 시 Argo operation과 Ops 접수 상태를 함께 확인한다.

### EKS 유료 평가와 실행기 외부 통신

기본 배포에서 평가 실행기는 DNS, Prefect, Ops, Langfuse에만 연결한다. 로컬과 통합 테스트의 설정은 독립적으로 유지한다.

1. 기존 클러스터에서는 `kubectl -n govbiz-evaluation get networkpolicy`로 실행기에 적용되는 정책을 확인한다.
   수동으로 설치했던 `evaluation-runner-openai-egress` 등 외부 통신을 허용하는 정책이 남아 있으면 별도로 정리한다.
   Kubernetes는 각 정책의 허용 범위를 합치므로 다른 정책이 허용한 통신까지 이 설정으로 막을 수 없다.
2. 유료 평가가 필요할 때만 [Ops](../../gitops/applications/overlays/eks/ops-service/kustomization.yaml)와
   [평가 실행기](../../gitops/applications/overlays/eks/evaluation-runner/kustomization.yaml) 양쪽에서
   `components: [live]`의 주석을 같은 커밋에서 해제한다. 두 설정이 다르면 검증이 실패한다. 기존 클러스터에서는 먼저
   `govbiz-evaluation/llmops-openai` Secret에 `OPENAI_API_KEY`가 있어야 한다.
   신규 설치는 bootstrap이 설정의 외부 입력에서 해당 Secret을 생성한다. 키 원문은 Git에 넣지 않는다.
3. [Ops Component](../../gitops/applications/overlays/eks/ops-service/live/kustomization.yaml)는 유료 평가를 활성화하고 강제 차단을 해제한다.
   [실행기 Component](../../gitops/applications/overlays/eks/evaluation-runner/live/kustomization.yaml)는 실행기의 `LLMOPS_LIVE_ENABLED`를 켠다.
   실행기에는 전용 Secret 참조를 추가하고 [HTTPS 규칙](../../gitops/applications/overlays/eks/evaluation-runner/live/live-network-policy.yaml)을
   기존 `evaluation-runner` NetworkPolicy에 추가한다. 사설·링크 로컬 등 지정한 대역을 제외한 IPv4 TCP 443이 허용된다.
   이 규칙은 OpenAI 도메인만으로 목적지를 제한하지 않는다.
4. 비활성화할 때는 양쪽의 해당 줄을 함께 주석 처리하고 새 태그로 배포한다. Argo CD는 같은 정책을 갱신하므로
   `prune`이 꺼져 있어도 HTTPS 규칙이 빠진다. 실행기에서 키 참조도 빠지며 기존 Secret과 PVC는 유지된다.
   동기화 후 `kubectl -n govbiz-evaluation get networkpolicy evaluation-runner -o yaml`로 규칙을 확인한다.

네트워크 권한은 Git 배포 설정에 따라 바뀐다. 관리자 화면에서 평가 접수만 중지해도 네트워크 정책은 바뀌지 않는다.
정기 실행 설정, 실행 계획, 모델 선택과 누적 예산은 별도로 관리한다. 실제 통신 제어에는 NetworkPolicy를 집행하는 CNI가 필요하다.

## 최초 연결 순서

빈 클러스터에서 시작할 때는 [신규 설치](bootstrap.md) 순서를 따른다. 아래 2·3·5·6·8단계의 AWS 및 GitHub 기반 설정을 준비한 뒤
[Terraform으로 Argo CD와 대시보드](../terraform/argocd/)를 설치한다.
`bootstrap.py --install`은 Argo CD 소유권과 준비 상태를 확인하고 [기반 리소스](../../gitops/cluster/eks/)와 배포 검증 권한의 동기화를 확인한 뒤 `target=bootstrap`을 한 번 요청한다. 플랫폼 설정과 업무 배포 설정을 같은 실행에서 병렬로 발행하고, DB·외부 솔루션 9개와 API Gateway를 병렬 등록한다. 10개가 같은 조회 회차에서 모두 동기화에 성공하고 정상 상태일 때 업무 Application을 등록한다. 일반 배포의 Gateway 라우팅 검증과 조건부 롤백 순서는 유지한다.
이 실행은 업무 Application 5개, Core·AI Rollout 2개와 Deployment 3개가 없는 환경에서만 이미지와 태그를 먼저 발행한다. CodeBuild는 클러스터를 읽기만 하며 설치 도구가 `services`를 등록하면 정확한 GitOps 커밋과 이미지, 훅을 확인한다.
`target=bootstrap`은 설치 도구 전용이다. 단독 실행하면 등록을 기다리다가 시간 초과될 수 있다.
기존 환경의 `target=eks`는 Argo 소유권 검사를 유지한다. 두 방식 모두 웹 전환을 제외한다. 일반 자동 배포와 `target=all`은 웹 전환까지 수행한다.

### CodeBuild 통신 준비

[실행기 보안 그룹](../terraform/release.tf)은 EKS 클러스터 보안 그룹으로 가는 TCP 443과
`deploy_https_cidrs`에 명시한 IPv4 목적지의 TCP 443만 허용한다. 기본값은 빈 목록이다.
이 상태에서는 외부 다운로드가 필요한 작업을 실행할 수 없고 배포 웹훅 활성화도 거부된다.

1. 배포 중에는 설정을 전환하지 않는다. GitHub Actions 실행기 연결과 소스 다운로드, AWS API·ECR·S3·로그,
   베이스 이미지와 패키지 저장소, 빌드 도구 다운로드에 필요한 경로를 사전에 확인한다.
2. [Terraform 입력](../terraform/terraform.tfvars.example)에 승인한 목적지의 네트워크 주소를
   `/16`에서 `/32` 범위로 지정한다. 고정 호스트는 `/32`를 우선한다. 기존 VPC 엔드포인트와 사내 미러를
   사용한다면 해당 사설 주소도 포함한다. 호스트명이 바뀌어도 주소 목록은 자동으로 갱신되지 않는다.
   [보안 그룹](https://docs.aws.amazon.com/vpc/latest/userguide/security-group-rules.html)은
   도메인을 구별하지 않으므로 공유 IP나 잦은 주소 변경으로 범위를 제한하기 어려운 경우에는
   [허용 도메인을 관리하는 프록시](https://docs.aws.amazon.com/codebuild/latest/userguide/use-proxy-server.html)와
   실행기·Docker의 프록시 설정을 별도로 준비한다. 이 구성은 프록시나 VPC 엔드포인트를 생성하지 않는다.
3. 계획에서 기존 전체 IPv4 송신 규칙의 삭제와 승인한 목적지만 추가되는지 검토한다.
   웹훅을 끈 상태에서 소스 접근, 등록한 경로의 HTTPS 연결, 사설 EKS 조회와 비허용 목적지 차단을
   확인한 뒤 연결 절차를 계속한다. 통신이 실패하면 목적지와 라우팅을 확인하고 웹훅을 끈 상태로 유지한다.

### 기존 설치의 배포 연결

1. [시드니 EKS 구성](sydney-demo.md)과 [최초 설치 안내](bootstrap.md)에 따라 백엔드를 준비한다. 웹은 Vercel에 배포한다.
2. 시드니 CodeConnections에서 GitHub 연결을 생성하고, AWS 콘솔의 **보류 중인 연결 업데이트**로
   GitHub 설치를 승인한다. 허용 저장소는 `ilil1/GovBiz`으로 제한한다.
   연결 상태가 `Available`인지 AWS API로 확인한다. CLI 로그인은 브라우저 콘솔 로그인을 대신하지 않는다.
3. [Terraform 설정](../terraform/README.md)에 연결 ARN, 운영자 숫자 ID와 AWS 계정을 지정한다. 사설 관리 경로와 [실행기 통신 경로](#codebuild-통신-준비)를 확인한다. VPC ID, 사설 서브넷 ID와 클러스터 보안 그룹은 [CodeBuild 설정](../terraform/release.tf)에서 직접 참조한다.
   처음에는 `enable_webhook = false`로 ECR 5개·CodeBuild·로그·전용 IAM 역할·SG·EKS access entry를 준비한다. 동명 자원이 남아 있으면 삭제하지 말고 인수 절차를 확인한다.
4. [최초 설치](bootstrap.md)에서 등록한 Argo CD와 AppProject·Application 상태를 확인한다.
   Argo CD가 [배포 검증용 RBAC](../../gitops/argocd/release-rbac/)를 먼저 동기화한다.
   CodeBuild 그룹은 지정한 Core·AI Rollout 2개와 Deployment 3개와 업무 Application 5개, 플랫폼 Application 10개, 선택 설치 대상인 `govbiz-cluster-autoscaler` Application 한 개만 `get`으로 조회한다. Gateway Deployment나 Secret 조회 권한은 부여하지 않는다.
   실제 CodeBuild 역할로 쓰기 권한이 거절되는지 확인한다.
5. 개인 GitHub 저장소 `ilil1/GovBiz`의 **Settings → Environments → `eks-production`**을 만들고
   deployment branch를 **`main`만** 허용한다. CodeBuild 프로젝트와 GitHub App도 이 저장소로 제한한다.
   main 보호 규칙의 필수 CI를 유지한다. 운영자 ID 필터를 통과하는 사용자만 배포를 시작한다.
   문서를 수정하는 것만으로 원격 environment·브랜치 보호가 설정되지는 않는다.
6. 아래 변수·Secret을 등록하고 Vercel 프로젝트를 같은 저장소에 연결한다. 처음 만드는 경우
   [Vercel 최초 설정](#vercel-최초-설정)을 먼저 따른다. Root Directory는
   `frontend/web`, 외부 workspace 소스 포함, Node 24.x, pnpm 11.22.x다. Vercel 운영 API 주소,
   Core/Ops 프록시와 OAuth·쿠키 설정은 [웹 연결 절차](sydney-demo.md#웹-배포와-api-연결)를 따른다.
   [외부 API 구성](api-entrypoint.md)을 검증한 뒤 `GOVBIZ_OPS_PROXY_ENABLED=true`로 열어야 한다.
   미연결 Ops의 기본 503 차단은 CD 추가만으로 해제되지 않는다.
7. CodeBuild의 읽기 전용 preflight로 GitHub 연결, Docker·Python·GitHub CLI·kubectl,
   AWS 계정, EKS 사설 API 연결과 제한된 RBAC를 확인한다. 이 단계에서는 이미지를 발행하거나
   애플리케이션을 교체하지 않는다. GitHub 변수 `EKS_DEPLOY_PROJECT`는 `terraform output -raw deploy_project_name`과 일치시킨다.
8. 기존 설치는 7단계를 통과한 뒤, 빈 클러스터는 2·3·5·6단계 준비 후 `enable_webhook = true`로 Terraform 변경을 적용하고 webhook의 운영자·workflow
   필터를 실제 조회한다. 이때 `EKS_RELEASE_ENABLED=false`를 유지한다.
   새 workflow·배포 코드가 main에 병합되고 필수 CI가 모두 통과한 뒤에만
   repository variable `EKS_RELEASE_ENABLED=true`로 활성화한다.
9. main에서 첫 workflow dispatch를 실행한다. CodeBuild job 기동 → 고정 digest ECR 발행 →
   Kustomize 렌더링·Git 태그 발행 → Argo 동기화·두 hook·실제 이미지 검증 → Vercel 빌드 → 신규 화면 검사 → 필수 인프라 최종 검사 → 운영 전환 → 운영 화면 검사까지 확인한다.
   이후 main 병합의 CI 완료 이벤트가 같은 경로를 실행한다. 오래된 SHA는 배포하지 않는다.

`workflow_run`의 실행 주체가 허용한 GitHub ID와 다르면 CodeBuild가 시작되지 않을 수 있다.
webhook 전달 기록의 sender·workflow·요청 label을 확인한다. 필터를 모든 사용자로 넓히는 대신
허용 운영자가 main의 배포 workflow를 수동 재실행한다. 실패한 CI를 이 방법으로 우회할 수는 없다.

## Vercel 최초 설정

아직 프로젝트가 없으면 AWS보다 먼저 웹 프로젝트와 운영 주소를 만들 수 있다.
이 단계에서는 웹 빌드와 화면 표시까지만 확인한다. EKS의 외부 API 연결 전에는 로그인·검색·Ops API가
503을 반환하며, 배포 화면의 Ready가 전체 서비스 연동 완료를 뜻하지 않는다.

1. [Vercel 새 프로젝트](https://vercel.com/new)에서 GitHub 계정으로 로그인한다.
   **Import Git Repository**의 계정 선택을 `ilil1`로 바꾸고 `GovBiz`를 선택한다.
   연결 대상은 `ilil1/GovBiz`이며 학교 조직을 선택하지 않는다.
   저장소가 보이지 않으면 **Adjust GitHub App Permissions**에서 개인 계정의 Vercel 앱에
   해당 저장소 접근을 허용한다. 개인 저장소 소유자 계정으로 연결해야 한다.
   [공식 개인 저장소 권한 안내](https://vercel.com/docs/git/vercel-for-github#personal-account-repositories)를 따른다.
2. 프로젝트 생성 화면을 다음과 같이 맞춘다. 이미 저장소의 `vercel.json`에서 읽은 값은 그대로 둔다.

   | 항목 | 값 |
   | --- | --- |
   | Project Name | 원하는 이름, 예: `govbiz-web` — 사용 가능 여부에 따라 실제 주소가 정해짐 |
   | Framework Preset | `Vite` |
   | Root Directory | `frontend/web` |
   | Include source files outside of the Root Directory in the Build Step | 켜기 — shared와 루트 workspace/lockfile 필요 |
   | Node.js Version | `24.x` — 생성 화면에 없으면 생성 후 Settings → Build and Deployment에서 확인 |
   | Install Command | `cd ../.. && pnpm --filter govbiz-web... install --frozen-lockfile` |
   | Build Command | `pnpm build` |
   | Output Directory | `dist` |

   pnpm 버전은 루트 `package.json`의 `packageManager`를 사용한다.
   외부 소스 포함 옵션은 [공식 monorepo 안내](https://vercel.com/docs/monorepos/monorepo-faq#can-i-share-source-files-between-projects-are-shared-packages-supported)를 참고한다.
3. Environment Variables에 `VITE_CORE_API_BASE_URL=/`를 추가하고 최초 **Deploy**를 실행한다.
   AWS 주소·비밀값은 아직 만들지 않았다면 임의 값이나 localhost로 채우지 않는다.
   첫 배포가 끝나면 Settings → Domains에서 실제 고정 `https://….vercel.app` 주소를 확인한다.
   프로젝트 이름과 도메인 이름이 항상 같다고 가정하지 않는다.
4. AWS API 진입점이 준비된 뒤 다음 **서버 전용 환경변수는 Production에만** 등록한다.
   값 변경은 다음 배포에 반영된다.

   | 이름 | 값 |
   | --- | --- |
   | `GOVBIZ_FRONTEND_ORIGIN` | `https://govbiz.vercel.app` — 마지막 `/` 없이 |
   | `GOVBIZ_API_ORIGIN` | 현재 미들웨어가 허용하는 실제 `https://….cloudfront.net` 주소 |
   | `GOVBIZ_PROXY_SECRET` | 백엔드와 동일한 64자리 hex 프록시 비밀값 |
   | `GOVBIZ_OPS_PROXY_ENABLED` | EKS Core/Ops 분기 검증 후에만 `true`, 그 전에는 `false` |

   AWS 자격 증명·OpenAI 키·DB 비밀번호는 웹 빌드 변수에 넣지 않는다.
   Core/Ops 라우팅과 인증 연결은 [EKS API 연결](sydney-demo.md#웹-배포와-api-연결)을 완료해야 한다.
5. GitHub Actions 연결에 사용할 값을 확인한다.
   프로젝트 Settings → General의 **Project ID**를 `VERCEL_PROJECT_ID`,
   소유 팀 Settings → General의 **Team ID**를 `VERCEL_ORG_ID`에 넣는다.
   [Vercel Account Tokens](https://vercel.com/account/settings/tokens)에서 해당 팀의 `govbiz` 프로젝트 범위 토큰을 만들고
   GitHub `eks-production` environment의 `VERCEL_TOKEN` **Secret**에 직접 저장한다.
   토큰을 채팅이나 Git에 붙여 넣지 않는다. 이 세 값은 Vercel 빌드 환경변수가 아니다.
6. Settings의 Production Branch가 `main`인지 확인한다. 이번 `vercel.json` 변경이 main에 반영되면
   기본 Git push의 main 자동 배포는 비활성화된다. **GitHub Actions가 CI 통과 후 배포를 담당**하며,
   `EKS_RELEASE_ENABLED=false` 상태에서는 운영 자동 배포도 시작하지 않는다.
   프로젝트 최초 생성·AWS 연결·환경변수 확인 후 위의 최초 연결 순서 마지막 단계에서 켠다.

Vercel 프로젝트 생성·요금제 선택은 개인 계정에서 진행한다. 요금제별 사용량과 협업 조건은
[Vercel Git 안내](https://vercel.com/docs/git)의 현재 정책을 확인한다.

### GitHub 변수와 Secret

| 위치 | 이름 | 값 |
| --- | --- | --- |
| Repository variable | `EKS_RELEASE_ENABLED` | 최초 연결 완료 전 `false`, 완료 후 `true` |
| `eks-production` variable | `AWS_ACCOUNT_ID` | 실제 AWS 계정 ID |
| 같은 위치 | `EKS_CLUSTER_NAME` | 생성한 EKS 이름 |
| Repository variable | `EKS_DEPLOY_PROJECT` | Terraform 출력 `deploy_project_name`을 runner 선택 전에 등록 |
| `eks-production` variable | `VERCEL_ORG_ID` | Vercel 소유 팀·계정 ID |
| 같은 위치 | `VERCEL_PROJECT_ID` | 위에서 만든 웹 프로젝트 ID |
| 같은 environment의 Secret | `VERCEL_TOKEN` | 해당 프로젝트 배포 권한의 토큰. Git·채팅에 기록하지 않음 |
| 같은 environment의 Secret | `VERCEL_AUTOMATION_BYPASS_SECRET` | 고유 URL이 보호된 경우에만 필요한 프로젝트의 자동화용 키. Playwright 신규 배포 검사 단계에만 전달 |

리전은 이 시연의 `ap-southeast-2`로 고정한다. CodeBuild·ECR·로그와 Vercel 이용량은
기존 EKS 노드 비용 외에 발생할 수 있으므로 시연 예산에 추가한다.

Vercel 도메인 전환은 개인 사용자 조회가 필요한 CLI `promote` 대신
[공식 REST API](https://vercel.com/docs/rest-api)에 팀·프로젝트 ID를 명시해 요청한다.
먼저 대상 배포의 소유 프로젝트·커밋 SHA·Production 빌드 완료 상태와 최신 main CI를 확인하고,
프로젝트 조회에 `rollbackInfo=true`를 포함해 전환 작업 상태를 받아야 한다.
실제 도메인 전환 작업 성공 및 운영 배포 ID 일치까지 확인한다. 요청 접수만으로 성공 처리하지 않는다.
개인 계정 전체 권한 토큰으로 교체할 필요는 없으며, 성공 기록은 `vercel-release` artifact에 남긴다.

## 배포 실패와 데이터 보호

- 빈 Ops DB에서는 테이블 생성과 최초 접수 중지를 마친 뒤 운영 프롬프트를 준비한다.
- 업무 서비스 Application은 기존 Secret과 PVC를 참조한다. DB는 별도 Application에서 관리한다.
- Ops 또는 평가 실행기가 변경되면 PreSync의 `manage.py argo_release prepare`가 접수를 중지하고 감사 이력을 커밋한다.
  접수·대기·실행·취소 중 평가가 있으면 migration과 평가 관련 앱 교체를 막고 종료 후 재시도를 기다린다.
  이미 태그가 발행된 Core·Catalog·AI의 동기화는 독립적으로 진행된다.
- 평가 실행기만 배포하면 PreSync에 `--runner-only`를 추가한다. DB 스키마는 Ops Readiness가 확인한다.
  실행기 태그 발행 직전에 Ops Application이 `Synced`·`Healthy`이고 마지막 동기화가 성공했는지 확인한다.
  PreSync는 스키마를 재검사하지 않으며 접수 중지 후 활성 평가와 중지 소유권을 확인한다.
- Ops를 정방향으로 배포할 때는 평가가 모두 끝난 뒤 `bootstrap_ops --migrate`가 기존 `migrate_deployment`를 실행하고 Langfuse의
  운영 프롬프트를 확인한다. 이력이 비었을 때만 기본 프롬프트를 v1으로 등록한다. 앱 갱신 전에
  두 절차가 모두 성공해야 하며, 기존 앱과 공존할 수 있는 스키마 변경만 이 경로에 포함한다.
  파괴적 migration·DB 역방향 rollback은 자동 실행하지 않는다.
- Argo가 앱 갱신과 Healthy를 확인하면 PostSync가 새 자료·Prefect·보고서 연결을 검사한다.
  이후 해당 태그가 만든 접수 중지 버전만 이전 상태로 복구한다. 운영자의 기존 중지와 이후 변경은 유지한다.
- 평가 접수 중지 후 실행기 태그 발행이나 평가 관련 동기화·연결 검사가 실패하면 접수가 중지된 채로 남을 수 있다.
  독립적으로 진행된 다른 서비스의 실패만으로 이미 복구된 평가 접수를 다시 중지하지 않는다.
  다른 태그가 실패한 태그의 접수 중지를 인수하지 않는다. 같은 태그를 재시도하거나,
  원인을 복구한 운영자가 기존 접수 관리 명령으로 상태를 정리한 뒤 새 태그를 발행한다.
- 자동 prune·selfHeal은 비활성이다. 리소스 삭제·설치된 기반 도구 업그레이드·데이터 이전은 별도 절차다.

## 검증 범위

`test_eks_rollback_watch.py`는 GitHub API 응답을 모의해 대상별 진행 태그, 로그 유실, 재실행 한도와 중복 요청 방지를 검사한다. `test_eks_incremental.py`와 `test_eks_gateway_rollback.py`는 임시 Git 원격 저장소에서 복구 태그 발행 전후의 중단, 완료 대상 제외, 기존 태그 재사용과 변경된 배포 기준 거부를 검사한다. Infra CI는 감시기를 외부 패키지 없이 실행해 세 번째 시도 종료 후 추가 요청이 없는지도 확인한다. 단독 복구 검증에는 실제 GitHub 재실행이나 EKS 배포가 포함되지 않는다.

`test_eks_release.py`는 허용 저장소·브랜치·CI·ECR·소스 archive·workflow/IAM과 직접 배포 차단을 검사한다.
`test_eks_image_builds.py`는 먼저 완성된 이미지부터 업로드하고 빌드 2개와 업로드 2개를 동시에 처리하는지 검사한다.
완료 순서가 달라도 서비스와 digest가 일치하는지, 일부 업로드 후 빌드가 실패하면 전체 이미지 기록 생성을 중단하고 재시도 때 기존 이미지를 재사용하는지 검증한다.
Gradle 캐시 분리와 이미지별 CI 재확인도 검사한다.
`test_eks_incremental.py`는 임시 Git 저장소와 실제 Kustomize 렌더링으로 전체 이미지 준비 후 서비스별 병렬 배포, 독립 롤백과 설정 복구, 실행기 단독 복구 시 Ops 이미지와 접수 ID 유지, 서로 다른 두 기준 리비전의 공동 복구와 훅 순서, 복구 실패·태그 충돌 방지, 두 이미지 준비 후 Ops 선행 배포, 중단된 실행기 태그 발행 재개와 재시도 시 이전 배포 재검증을 확인한다. AWS와 클러스터 응답은 모의 처리한다.
`test_eks_service_releases.py`는 임시 Git 저장소에서 서비스별 기준 SHA, 파일 이동·삭제, 공통 의존성 변경과 이미지 재사용, 평가 훅 배치, 서비스별 태그 발행을 검사한다.
`test_eks_parallel_release.py`는 변경 조합 32가지와 동시 상태 조회, Ops 선행 조건, 실패 시 후속 발행 차단을 검사한다.
`test_eks_gitops.py`는 실제 Kustomize 렌더링, 서비스별 Application 경로와 env/PVC 보존, 잘못된 배포 대상·이미지 override 차단,
정확한 Argo revision·hook·이미지·시간 초과 및 Vercel 차단 조건을 검사한다.
Ops의 `test_local_release.py`는 local·EKS 두 태그에 대해 접수 보호·재시도·관리자 중지 보존을 검증한다.
실제 MySQL 8.4 감사 이력·트랜잭션 검증은 Ops CI에서 실행한다.
기존 Infra CI의 `test_*.py` 탐색에 포함되며, 공통 CI gate의 회귀 테스트는 기존 GovBiz CI에서도 수행한다.
Infra CI는 [Terraform 검사](../scripts/check_terraform.sh)로 포맷, 스키마, [AWS 모의 계획](../terraform/tests/sydney.tftest.hcl)의 권한과 연결 조건, [Argo CD 소유권 보호](../terraform/argocd/tests/argocd.tftest.hcl)와 Helm 후처리 결과를 확인한다.
모의 계획과 단위 테스트는 실제 AWS 역할 인수, ECR push, 사설망 접속, MySQL migration,
Vercel 프로젝트 배포를 대신하지 않는다. 최초 실배포 후 정확한 SHA의 배포 이력을 별도로 확인해야 한다.

참고: [CodeConnections GitHub 연결](https://docs.aws.amazon.com/codebuild/latest/userguide/connections-github-app.html),
[CodeBuild 임시 Actions 실행기](https://docs.aws.amazon.com/codebuild/latest/userguide/action-runner.html),
[CodeBuild VPC 연결](https://docs.aws.amazon.com/codebuild/latest/userguide/vpc-support.html),
[Vercel staged production](https://vercel.com/docs/cli/deploy#skip-domain),
[Vercel Git trigger 설정](https://vercel.com/docs/project-configuration/git-configuration).
