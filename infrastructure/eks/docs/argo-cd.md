# 시드니 EKS의 Argo CD 자동 배포

[EKS Application](../../gitops/argocd/applications/eks/)과 [AppProject](../../gitops/argocd/projects/eks/)에 배포 대상과 권한을 선언합니다. [등록 절차](../../gitops/argocd/README.md)를 참고하세요.

[자동 배포 전체 흐름](continuous-deployment.md) · [운영 대시보드 접속](argocd-dashboard.md) · [EKS 안내](../README.md)

CodeBuild는 이미지 빌드·ECR 발행·검증된 Git 배포 태그 발행을 담당합니다.
클러스터 앱 변경은 Argo CD가 수행하며 CodeBuild는 결과만 조회합니다.
웹은 Vercel을 유지하고, Argo의 서비스별 배포 revision·해당 hook·앱 이미지가 확인돼야 전환합니다.

## 현재 배포 대상

Core·Catalog·AI·Ops·평가 실행기를 각각 독립된 Application과 AppProject로 관리합니다.
각 서비스는 자체 [PodDisruptionBudget(PDB)](autoscaling.md#pdb와-autoscaler-적용)을 함께 동기화합니다.
Argo CD는 서비스별 배포 태그에서 `infrastructure/gitops/applications/overlays/eks/<서비스>/kustomization.yaml`을 직접 렌더링합니다. 웹은 Vercel이 담당합니다.
[DB·Prefect·Langfuse](../../gitops/docs/platform-argo.md)는 Helm, API Gateway는 Kustomize로 별도 Application에서
관리합니다. Gateway는 `govbiz-platform-eks/api-gateway/`, MySQL 3개와 Redis·Elasticsearch·RabbitMQ는 각각 `govbiz-data-eks/<프로필>/` 태그를 추적합니다.
Qdrant·Prefect Server·Langfuse는 공식 Helm 저장소의 고정 버전과 `deploy/values/eks/<제품>/<차트 버전>`의
values를 연결합니다. 신규 설치 시 기존 리소스와의 이름 충돌을 검사합니다.
빈 EKS에서는 [신규 설치 도구](bootstrap.md)가 단일 워크플로로 플랫폼과 업무 배포 설정을 함께 발행합니다.
DB·외부 솔루션 9개와 API Gateway를 병렬 등록합니다. 10개가 모두 정상 동기화되면 최초 태그 5개를 검증하고 인프라 상태를 재확인한 뒤 [서비스별 Application](../../gitops/argocd/applications/eks/services/) 중 Ops·Catalog·AI·Core를 병렬 등록합니다. 네 서비스가 모두 정상화되면 평가 실행기를 등록합니다.
평가 실행기 준비 후 [MySQL 백업 전용 Application](../../gitops/argocd/applications/eks/mysql-backup/)이 `deploy/eks/mysql-backup`의 [EKS Overlay](../../gitops/reliability/overlays/eks/)를 동기화합니다. 백업은 웹 전환용 15개 Application과 별도로 관리합니다.
제품별 필수 Secret과 PVC는 [공식 차트 설치 조건](../../gitops/docs/platform-argo.md#공식-차트-신규-설치)을 참고합니다.

[자동 배포 workflow](../../../.github/workflows/eks-release.yml)는 `ilil1/GovBiz`의 `main`과
`EKS_RELEASE_ENABLED=true`를 요구합니다.
운영 저장소에 해당 코드가 반영되고 같은 SHA의 필수 CI를 통과한 뒤 전환합니다.
아래의 과거 배포 기록은 당시 구성을 기준으로 합니다.

기존 환경 전환 시 평가 접수를 잠시 중지하고 진행 중인 실행이 끝난 뒤
[파일 기반 결과의 DB 이관](../../../backend/ops-service/README.md#기존-평가-결과-db-이관)을 확인합니다.
자동 삭제가 꺼져 있으므로 기존 조회 전용 Deployment·Service·전용 네트워크 정책과
PDB·Secret은 새 Ops에서 과거 이력까지 조회되는지 확인하고 별도로 정리합니다.
실행기와 Prefect의 PVC 및 원본 파일은 보존합니다. 전환 후 동기화 상태와 평가 접수 상태를 확인합니다.

## 서비스별 배포

아래 경로는 저장소 루트 기준입니다. 각 Application의 `spec.source.path`와 일치합니다.

| 최초 설치 단계 | Application과 태그 접두사 | Git 경로 |
| --- | --- | --- |
| 1 · 병렬 | `govbiz-ops/` | [`infrastructure/gitops/applications/overlays/eks/ops-service`](../../gitops/applications/overlays/eks/ops-service/kustomization.yaml) |
| 1 · 병렬 | `govbiz-catalog/` | [`infrastructure/gitops/applications/overlays/eks/catalog-service`](../../gitops/applications/overlays/eks/catalog-service/kustomization.yaml) |
| 1 · 병렬 | `govbiz-ai/` | [`infrastructure/gitops/applications/overlays/eks/ai-service`](../../gitops/applications/overlays/eks/ai-service/kustomization.yaml) |
| 1 · 병렬 | `govbiz-core/` | [`infrastructure/gitops/applications/overlays/eks/core-service`](../../gitops/applications/overlays/eks/core-service/kustomization.yaml) |
| 2 · 후속 | `govbiz-evaluation-runner/` | [`infrastructure/gitops/applications/overlays/eks/evaluation-runner`](../../gitops/applications/overlays/eks/evaluation-runner/kustomization.yaml) |

1. 일반 배포에서는 CI 통과 후 GitHub-hosted Runner에서 `platform-publish`와 `release-plan`이 동시에 시작됩니다. 자동 실행에서 이미 성공한 동일 SHA는 생략합니다. 업무 서비스와 플랫폼의 마지막 검증 회차는 각각 관리합니다. `release-plan`은 각 서비스의 최신 Git 배포 태그에서 배포 기록을 읽습니다. 실제 EKS 리비전과 설치 이미지 대조는 CodeBuild에서 수행합니다. 최초 설치는 `bootstrap-backend`가 다섯 개 모두 처리합니다.
2. 각 서비스 배포 기록의 `sourceSha`와 CI를 통과한 소스 SHA 사이에서 `git diff`로 변경된 파일을 찾습니다. 빌드 입력이 바뀐 서비스만 이미지를 빌드합니다. AI 런타임은 AI와 실행기, 평가 계약 패키지는 Ops와 실행기가 공유합니다. 공통 코드 변경은 해당 소비자를 모두 선택합니다.
3. 빌드 입력이 같으면 변경된 파일이 해당 서비스의 `applications/base/<서비스>/` 또는 `applications/overlays/eks/<서비스>/` 아래에 있는지 확인합니다. 예를 들어 Core HPA만 바뀌면 기존 이미지를 재사용하고 Core만 배포합니다. 변경된 대상이 없으면 업무 이미지 빌드와 업무 태그 발행을 생략합니다.
4. 검증된 기준이 있는 자동 첫 빌드에서는 EKS 설치 조회를 생략하고 권한 검사와 배포 태그 대조를 유지합니다. `backend-build`는 이미지 입력이 변경된 경우에만 CodeBuild에서 [새 이미지가 필요한 서비스](continuous-deployment.md#이미지-빌드와-서비스-배포-순서)를 최대 2개씩 병렬 빌드합니다. 빌드가 끝난 이미지부터 CI를 재확인하고 ECR에 최대 2개씩 병렬 업로드합니다.
5. 업무·평가 서비스 또는 Gateway에 변경이 있으면 플랫폼 발행과 필요한 이미지 준비가 성공한 뒤 `backend-deploy`를 실행합니다. 설정만 변경한 경우 빌드를 생략하고 `release-plan`이 전달한 기존 이미지 digest를 사용합니다. 5개 서비스의 배포 리비전이나 설치 이미지가 그사이에 바뀌었다면 태그 발행을 중단합니다. 변경된 Core·Catalog·AI는 병렬로 설정을 검증하고 각각 태그를 발행합니다. Argo CD는 각 Application의 태그를 감지해 동기화합니다.
   업무 서비스와 Gateway 배포를 생략하면 웹 배포 여부에 따라 검증 위치가 달라집니다. 웹을 배포할 때는 `release-check`에서 기존 설치를 확인합니다. 웹 변경이 없고 자동 첫 시도에서 이전 검증 기록과 태그 6개가 유효하면 GitHub 실행기의 [backend-reuse](continuous-deployment.md)가 최신 CI와 원격 태그를 확인하고 계획에서 검증한 기록을 재사용합니다. 검증 이력이 부족하거나 재시도라면 CodeBuild의 `release-check`가 EKS 상태를 확인합니다. 각 경로는 `release.json`을 보관합니다.
6. **Ops와 평가 실행기가 함께 변경되면** 두 이미지가 모두 준비된 뒤 하나의 Git 커밋에 두 서비스의 설정을 담습니다. Ops 태그를 먼저 발행합니다. PreSync가 평가 접수를 중지하고 DB를 준비합니다. Argo CD가 Ops 동기화 성공과 정상 상태를 보고하면 배포 리비전, 필수 PreSync 기록과 이미지를 대조한 뒤 같은 커밋으로 실행기 태그를 발행합니다. 실행기의 PostSync가 연결을 확인하고 접수를 복구합니다. 둘 중 하나만 변경되면 해당 Application이 두 작업을 맡습니다. Core·AI·Catalog만 변경되면 평가 접수를 중지하지 않습니다.
7. `platform-publish`가 자동 복구 가능한 Helm 변경을 한 번만 선정하고 대상별 직전 태그와 커밋을 `rollout_plan`에 담습니다. [platform-rollout](continuous-deployment.md#helm-설정의-조건부-자동-롤백)은 이 계획과 현재 배포 상태를 대조한 뒤 업무 서비스 배포와 병렬로 Helm 설정을 발행합니다. 다른 Helm 변경은 `platform-publish`가 직접 발행합니다.
8. 플랫폼 단독 배포에서는 `platform-publish`가 Gateway 변경을 감지하면 `backend-deploy`에서 Gateway만 배포합니다. 일반 배포에서 `release-plan`이 Gateway의 Base·Overlay 변경 여부와 기준 태그를 배포 계획에 담습니다. `backend-deploy`는 기준 태그가 바뀌면 서비스 배포 전에 중단합니다. Gateway만 변경됐다면 플랫폼 발행과 이미지 준비가 끝난 뒤 라우팅을 검증합니다. 변경된 Core·Ops가 있으면 해당 배포가 성공할 때까지 기다립니다. Ops와 평가 실행기 공동 배포 및 중단 후 재개 시에는 실행기 검증까지 기다립니다. [Gateway 자동 복구](continuous-deployment.md#api-gateway-자동-롤백)는 발행 전에 확인한 Core·Ops 리비전이 유지될 때만 진행합니다.
9. `platform-rollout`은 웹 변경과 관계없이 일반 Helm 배포와 이전 미완료 배포의 리비전도 확인합니다. 이전 검증이 최신 태그를 모두 포함하고 변경이 없으면 자동 배포 첫 시도에 생략할 수 있습니다. 최초 설치에서는 업무 서비스 등록과 동기화를 마친 뒤 이 작업에서 플랫폼 10개 리비전과 15개 상태를 확인합니다.
10. 웹 배포가 필요할 때만 [release-check](continuous-deployment.md#웹-빌드-전-상태-및-배포-리비전-검증)가 플랫폼 10개와 업무·평가 5개를 병렬 조회합니다. `Progressing`이면 최대 30분 동안 15초마다 전체를 다시 확인합니다. 같은 회차에 모두 `Healthy`여야 빌드합니다. `web-build`는 `release-plan`의 검증 모드가 `web`이고 `release-check`가 성공한 경우에만 실행합니다. [Cluster Autoscaler](continuous-deployment.md#cluster-autoscaler-경고)는 선택 설치 대상이며 비정상 상태는 경고로 표시합니다.
11. 운영 웹과 빌드 입력이 같으면 웹 빌드와 전환을 생략합니다. 웹 변경이 있거나 수동으로 다시 빌드하면 `web-build`에서 [Playwright로 Vercel 신규 배포](continuous-deployment.md#운영-웹-화면-검증)를 먼저 확인합니다. 통과하면 `final-health-check`에서 CodeBuild가 플랫폼 10개와 업무·평가 5개를 한 번씩 병렬 조회합니다. 15개 모두 `Healthy`일 때만 `web-promote`가 검사한 배포 ID, 최신 main과 필수 CI, 최종 검사 회차와 시각을 확인합니다. [도메인 전환](continuous-deployment.md#웹-빌드-후-최종-상태-확인과-도메인-전환) 후에는 운영 주소에서 화면과 버전을 다시 확인합니다.

| 일반 배포에서 변경된 대상 | 태그 발행과 동기화 |
| --- | --- |
| Core · Catalog · AI | 세 서비스가 서로 기다리지 않고 배포됩니다. |
| AI와 실행기가 공유하는 AI 런타임 | AI와 실행기는 이미지 준비 후 병렬로 배포합니다. 실행기가 평가 접수 중지와 복구를 맡습니다. |
| Core · Ops · 평가 실행기 | Core는 독립적으로 배포합니다. Ops와 실행기는 두 이미지가 준비되면 Ops부터 배포합니다. |

기존 클러스터에 다른 경로를 참조하는 Application이 있다면 일반 배포의 사전 검사가 중단됩니다. 이전 태그에는 새 Overlay 경로가 없으므로 등록된 경로만 먼저 바꾸지 마세요. 새 경로가 들어 있는 검증된 배포 태그와 Application 설정을 함께 전환해야 합니다. 최초 설치에서는 위 경로로 바로 등록합니다.

서비스마다 태그 발행 시점과 Pod 교체가 끝나는 시점이 다릅니다. API와 DB 변경은 기존 소비자와 호환되는 변경을 먼저 배포하고, 모든 소비자가 전환된 뒤 구버전 필드를 제거합니다.

## 구현과 실제 적용 상태

- [gitops.py](../scripts/gitops.py)는 검증된 소스에서 서비스별 배포 설정과 태그를 발행하고 각 Application의 동기화 결과를 조회합니다.
- [배포 검증용 RBAC](../../gitops/argocd/release-rbac/)는 전용 Application이 최초 배포 요청 전에 동기화합니다. CodeBuild에는 Core·AI Rollout 2개와 Deployment 3개, 필수 Application 15개와 선택 설치 대상인 `govbiz-cluster-autoscaler` Application의 `get`만 허용합니다. 필수 Application 조회가 거부되면 웹 전환을 중단합니다.

### 2026-10-12 당시 배포 기록

- 2026-10-12 최초 점검에서는 앱 6개가 Ready 1/1이었지만 Application CRD가 없었습니다.
  자동 배포 workflow가 이미 활성화돼 있어 Argo 소유권 사전 검사에서 실패했습니다.
- 같은 날 시드니 `govbiz-eks`에 체크섬을 확인한 Argo CD Core 3.5.3을 설치하고
  컨트롤러·ApplicationSet 컨트롤러·repo-server·Redis 4개 Pod의 Ready를 확인했습니다.
  기존 환경을 다시 수집해 `govbiz-eks` AppProject·Application을 등록했습니다.
- CodeBuild의 기존 두 Role을 읽기 전용으로 축소하고 Application 조회 Role을 추가했습니다.
  배포 그룹의 Deployment 조회 허용·수정 거절, 추가 EKS access policy 부재를 확인했습니다.
  첫 자동 실행에서 실제 CodeBuild 역할의 Argo 소유권·읽기 전용 사전 검사도 통과했습니다.
- 인계 중 `EKS_RELEASE_ENABLED=false`로 실행을 보류한 뒤 `true`로 복구했습니다.
  등록 직후에는 `govbiz-eks/*` 태그가 없어 비교 오류로 대기했지만, 첫 검증 태그가 발행되자
  Argo가 주기적 조회로 감지해 자동 동기화했습니다. 수동 sync는 실행하지 않았습니다.
- 개인 main `0a523e5e555e5daec8425312977a9abd0342a18c`의 필수 CI 5개가 모두 성공했고,
  CI 완료 이벤트(`workflow_run`)로 시작된
  [첫 자동 배포 38193929451](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/38193929451)의
  `gate`·`backend-build`·`backend-deploy`·`web-promote` 작업이 모두 성공했습니다.
  ECR 이미지 5개, Git 태그 `govbiz-eks/v1.38193929451.1`, GitOps revision
  `74a37973deec0f4e45fd34450aefd02d57179dfc`가 배포 근거입니다.
- Argo `Synced / Healthy`, operation `Succeeded`, PreSync·PostSync 성공을 확인했습니다.
  앱 6개 모두 위 source SHA와 Ready 1/1이며 관측 generation이 실제 generation과 일치했습니다.
  성공한 hook Job은 정리 정책에 따라 삭제되므로 결과는 Application의 operation 기록으로 확인합니다.
- 같은 SHA의 Vercel 운영 전환도 완료했습니다. 운영 웹(`/`)과 Core health·AI health·Ops session은
  배포 후 모두 HTTP 200이었습니다. 모델 호출이나 사용자 데이터 변경을 추가로 실행하지 않았습니다.
  복구 작업용으로 추가한 이 PC의 임시 EKS `/32` 허용은 제거했고, 기존 허용 목록과
  public/private endpoint 설정을 유지했습니다. main 병합 보류도 해제할 수 있습니다.

### 현재 Argo 자원 배치

`govbiz-gitops`의 Argo CD Pod 5개와 Argo Rollouts 컨트롤러 1개는 모두 [관측 노드를 우선](autoscaling.md#관측-노드-우선-배치)합니다. 관측 노드에 장애가 생기면 여유 자원이 있는 application 노드에도 배치할 수 있습니다.

```sh
kubectl get nodes -L govbiz.io/workload-pool
kubectl -n govbiz-gitops get pods -o wide
```

새 노드나 외부 LoadBalancer는 만들지 않았습니다. 설치 manifest의 기본값에는 자원 제한이 없어
아래 값을 적용했습니다. 재설치할 때도 같은 배치·자원 설정을 유지합니다.

| 구성 요소 | CPU 요청 / 제한 | 메모리 요청 / 제한 |
|---|---|---|
| application-controller | 50m / 1 | 256Mi / 768Mi |
| repo-server | 25m / 1 | 256Mi / 768Mi |
| ApplicationSet controller | 25m / 200m | 64Mi / 128Mi |
| Redis | 25m / 200m | 64Mi / 128Mi |
| argocd-server 대시보드 | 50m / 500m | 128Mi / 384Mi |

초기화 컨테이너는 25m/64Mi 요청, 200m/128Mi 제한을 사용합니다.
서비스별 Application을 등록한 뒤 controller와 repo-server의 배포 중 CPU 사용량을 확인합니다.
평가 접수를 제어하는 `prepare`·`resume` Job은 [Ops의 EKS 배치 설정](../../gitops/applications/overlays/eks/ops-service/deployment-patch.yaml)을 상속해
확장 가능한 `govbiz.io/workload-pool=application` 노드에서 실행합니다.

### 2026-10-13 운영 대시보드 추가

- 기존 Core와 같은 3.5.3의 `argocd-server` Deployment·ClusterIP Service·RBAC와
  직접 인입 차단 NetworkPolicy만 당시 별도 매니페스트로 추가했습니다. 현재 신규 설치는 [통합 Helm 설정](../../gitops/official-charts/argo-cd/eks/values.yaml)을 사용합니다.
  전체 Argo 설치 정의를 다시 적용하지 않았습니다.
- observability 노드에서 서버 `Ready 1/1`을 확인했습니다. 기존 Core 4개 Pod의 UID·재시작
  횟수와 `govbiz-eks` Application spec 해시는 설치 전후 같고 `Synced / Healthy`를 유지했습니다.
- 초기 설치 시 EC2는 2대였습니다. 설치 직후 서버 관측값은 CPU 2m·메모리 40Mi이며,
  이 값은 최대 부하나 장기 사용량을 뜻하지 않습니다.
- 관리자 PC의 `127.0.0.1:18443 → Service 443 → Pod 8080` 터널에서 서버 인증서 검증,
  HTML 200, 비인증 Application 조회 401, admin 로그인 200과 `govbiz-eks` 리소스 트리를
  확인했습니다. 기존 EKS 접속 허용 CIDR·외부 로드밸런서는 변경하지 않았습니다.
- 위 터널의 서버 검증은 성공했지만 앱 내 브라우저는 자체 서명 인증서를
  `ERR_CERT_AUTHORITY_INVALID`로 차단했습니다. 이를 브라우저 접속 완료로 기록하지 않습니다.
- 기존 CloudFront의 `/argocd/` → 내부 ALB → API Gateway → Argo HTTPS 경로를 실제 적용했습니다.
  관리자 IPv4와 Argo 전용 origin 비밀값을 검사하고, Gateway는 서버 인증서를 고정해 검증합니다.
  Service의 여러 포트를 하나의 targetPort에 연결하면 CNI PolicyEndpoint에 첫 포트만 반영되어
  차단되는 문제를 확인해 `8080 → 8080` 단일 TLS 포트로 정리했습니다.
- 당시 CloudFormation `UPDATE_COMPLETE`와 CloudFront `Deployed`, 공인 TLS 인증서 검증을 확인했습니다. 이후 도입한 [Terraform 구성](../terraform/README.md)의 적용 결과는 별도로 확인해야 합니다.
  앱 내 브라우저에서 [운영 주소](https://d1kn7p1kr532sh.cloudfront.net/argocd/)의 Argo 로그인 화면을
  직접 확인했고, 사용자 로그인 후 Applications 화면의 `govbiz-eks` 타일에 `Healthy / Synced`가
  표시되는 것까지 확인했습니다. 인증서 예외나 localhost 터널은 필요하지 않습니다.
- HTTPS HTML 200, 로그인 전 Application 조회 401, admin API 로그인 200과 로그인 후
  `govbiz-eks`의 `Synced / Healthy`, 리소스 트리 15개를 확인했습니다. 암호·토큰은 출력하거나 저장하지 않았습니다.
- 기존 Vercel Core health는 200, CloudFront 직접 `/api` health는 403으로 기존 API 접근 제한을 유지했습니다.
  배포된 LIVE Function 시험에서 비허용 IP가 보낸 위조 허용·Host 헤더가 제거되는 것을 확인했습니다.
  다른 공인 IP에서 전체 HTTPS 경로를 재접속한 결과로 확대해 해석하지 않습니다.
- 별도 ALB·프록시 Pod나 EC2를 수동으로 추가하지 않았습니다. 최종 확인 시에는 기존 Cluster Autoscaler가
  확장한 EC2 3대가 관측됐으므로 기본 2대로 복귀했다고 기록하지 않습니다.
  로그인·접근 제한·진단 절차는 [접속 안내](argocd-dashboard.md)를 따릅니다.

## 최초 설치와 배포 검증

[전용 Terraform 구성](../terraform/argocd/)으로 Argo CD와 대시보드를 설치합니다. 설치 후 Namespace와 서버 Service의 소유권, CRD와 서버 준비 상태를 확인합니다.

[bootstrap.py](../scripts/bootstrap.py)는 Git에 선언된 AppProject와 Application을 [기반 리소스](../../gitops/cluster/eks/), 배포 검증 권한, 플랫폼과 Gateway 병렬 등록, 업무 서비스 순서로 등록합니다.
최초 태그는 대상 Application 5개, Core·AI Rollout 2개와 Deployment 3개가 클러스터에 하나도 없을 때만 발행합니다.
다른 설치가 같은 이름을 사용하면 등록을 중단합니다. 중간에 실패하면 [같은 설치 설정으로 재시도](bootstrap.md#단계별-등록과-재시도)합니다.

- [release.py](../scripts/release.py)는 CI 결과와 소스 커밋을 확인하고 이미지를 ECR에 발행합니다. 배포 대상 계정, 리전, 클러스터와 이미지 digest도 검증합니다.
- [gitops.py](../scripts/gitops.py)의 `deploy`는 먼저 배포 권한과 설치 상태를 확인하고, 빌드 기록과 설치 상태를 대조한 뒤 서비스별 태그를 발행하고 Argo CD 동기화를 확인합니다. 사전 점검만 따로 실행하려면 `preflight --sha <커밋> --plan <파일>`을 사용합니다.
- 일반 배포에서는 현재 Application이 `Synced`·`Healthy`이고 마지막 동기화가 성공했는지 확인합니다. `OutOfSync`이면 기존 배포 상태를 복구한 뒤 다시 시도합니다.

### 업무 서비스 배포 완료 조건

Argo CD가 Rollout과 Deployment의 준비 상태와 PreSync·PostSync의 실행 성공 여부를 판단합니다.
배포 도구는 Application이 `Synced`·`Healthy`이고 동기화 작업이 `Succeeded`인지 확인합니다.
현재 동기화 리비전과 마지막 작업 리비전이 모두 발행한 배포 커밋과 일치해야 합니다.

- 배포 대상별 필수 Job의 이름과 `hookType`이 해당 작업의 결과에 있어야 합니다. 같은 이름의 일반 Job은 인정하지 않습니다.
- Ops와 실행기를 함께 배포할 때는 Ops의 PreSync와 실행기의 PostSync를 각 Application에서 확인합니다. 단독 배포에서는 한 Application에 두 기록이 모두 필요합니다.
- Rollout과 Deployment에서는 Pod 템플릿의 소스 SHA, 컨테이너별 이미지 digest와 운영 플래그를 확인합니다. 개별 훅의 `hookPhase`와 Deployment의 세대·Ready 수치는 다시 판정하지 않습니다.

## 환경변수 관리

CodeBuild는 필수 CI를 통과한 커밋에서 [서비스별 Base](../../gitops/applications/base/)와 [EKS Overlay](../../gitops/applications/overlays/eks/)를 읽습니다.
[Infra CI](../../../.github/workflows/infra-ci.yml)는 [상위 Kustomization](../../gitops/applications/overlays/eks/kustomization.yaml)에서 다섯 서비스의 리소스, HPA·PDB, 환경변수와 Ops·실행기의 유료 평가 설정을 함께 검사합니다.
기존 설치를 확인할 때 CodeBuild는 Kustomize를 실행하지 않습니다. 배포 결과 검증에 필요한 유료 평가 모드는 Ops와 평가 실행기의 `kustomization.yaml`에서 읽습니다. CI는 `hpa.yaml`의 최소·최대 복제본 수와 렌더링 결과를 대조합니다. 배포 대상은 Git 경로로 선정합니다. 주석만 바꿔도 해당 서비스가 배포 대상에 포함됩니다. 실행 중 바뀔 수 있는 CI 결과, ECR digest, Argo CD 상태와 실제 워크로드는 발행 직전에 다시 조회합니다.
배포 커밋에는 선택한 서비스의 Base와 Overlay를 원래 경로에 보관합니다. 태그의 서비스별 Kustomization에 이미지 digest와 소스 SHA를 고정하고, 평가 배포는 해당 훅을 맡은 서비스에만 `hooks.yaml`을 연결합니다. Ops를 배포할 때는 PreSync에서 마이그레이션을 처리하므로 기본 마이그레이션 Job은 중복 실행하지 않습니다.

태그 생성 단계에서는 배포 대상의 Base와 Overlay만 서비스별로 렌더링합니다. 같은 프로세스에서 해당 서비스의 파일 내용이 같으면 원본 렌더링 결과를 재사용합니다.
평가 실행기만 배포할 때는 PreSync·PostSync에 필요한 마이그레이션 Job과 환경 설정을 얻기 위해 Ops 원본도 렌더링합니다. 훅은 설치된 Ops 이미지를 사용하며 Ops Deployment나 Ops 태그는 발행하지 않습니다.
이때 PreSync는 `argo_release prepare --release <태그> --runner-only`로 평가 접수를 중지하고 진행 중인 평가가 없는지 확인합니다.
DB 스키마는 Ops Readiness가 검사합니다. 배포 도구는 실행기 태그를 발행하기 직전에 Ops의 `Synced`·`Healthy` 상태와 마지막 동기화 성공 여부를 다시 확인합니다.
실행기 단독 PreSync는 테이블 목록이나 스키마를 조회하지 않고 마이그레이션과 운영 프롬프트 초기화도 생략합니다.
접수 상태와 감사 이력은 기록합니다. 활성 평가가 남아 있으면 접수 중지를 유지하고 같은 태그로 재시도할 수 있습니다.
PostSync는 기존처럼 평가 환경을 검증한 뒤 해당 배포가 중지한 접수만 복원합니다.
최초 설치에서는 다섯 서비스를 모두 배포합니다. 발행 전에는 배포 커밋에 담을 파일만 별도 경로에 놓고 선택한 서비스의 최종 Overlay를 각각 한 번 렌더링합니다.
예를 들어 Core만 바뀌면 Core 원본과 이미지 digest·소스 SHA를 반영한 최종 Core 설정을 각각 한 번 렌더링합니다. 예상과 다른 리소스가 생기거나 PDB가 빠지면 태그를 발행하지 않습니다.
이후 Argo CD가 서비스 태그에서 해당 Overlay를 읽어 클러스터에 적용합니다.
`release-record.json`에는 소스 SHA, 이미지 digest와 배포 대상을, `source-checks.json`에는 CI 통과 근거를 보관합니다. Argo CD는 각 태그에서 서비스별 Overlay를 직접 읽습니다.

| 항목 | 관리 위치 |
|---|---|
| 공통 환경변수와 서비스 주소 | [서비스별 Base](../../gitops/applications/base/)의 `deployment.yaml` |
| 환경별 변수·Secret 참조·노드 선택자·CPU·메모리 | [EKS Overlay](../../gitops/applications/overlays/eks/)의 서비스별 `deployment-patch.yaml` |
| DB와 같은 노드에 배치할 조건 | [Catalog](../../gitops/applications/overlays/eks/catalog-service/deployment-patch.yaml) · [Ops](../../gitops/applications/overlays/eks/ops-service/deployment-patch.yaml) |
| 롤링 업데이트와 분산 배치 | [Core](../../gitops/applications/overlays/eks/core-service/deployment-patch.yaml) · [AI](../../gitops/applications/overlays/eks/ai-service/deployment-patch.yaml) |
| HPA 범위와 CPU 목표 | [Core HPA](../../gitops/applications/overlays/eks/core-service/hpa.yaml) · [AI HPA](../../gitops/applications/overlays/eks/ai-service/hpa.yaml) |
| 실행기의 결과 PVC 이름 | [평가 실행기](../../gitops/applications/overlays/eks/evaluation-runner/deployment-patch.yaml)의 `claimName` |
| 비밀번호와 API 키 원문 | 각 namespace의 Kubernetes Secret |

[Infra CI](../../gitops/scripts/validation/check_kubernetes.py)는 서비스별 환경변수에 연결된 Secret 이름·키와 실행기 결과 PVC(`restored-results`)를 승인된 목록과 대조합니다. 연결을 변경하려면 Overlay와 CI의 허용 목록을 함께 검토해야 합니다. Secret 원문이나 볼륨 내용은 읽지 않습니다.

### 복제본 설정과 배포 전 점검

기존 설치를 업데이트할 때 `gitops.py`는 다섯 서비스 모두 워크로드의 목표 복제본 수(`spec.replicas`)가 양의 정수인지 확인합니다. 관리자가 서비스를 중지했거나 값을 확인할 수 없으면 배포를 중단합니다.

| 서비스 | Infra CI에서 검사하는 설정 | 운영 중 복제본 관리 |
|---|---|---|
| Core·AI | HPA 최소·최대 범위와 CPU 목표, 워크로드의 고정 복제본 수 미지정 | EKS Overlay가 Base의 `replicas`를 제거하고 Kubernetes HPA가 조정 |
| Catalog·Ops·평가 실행기 | `replicas: 1`과 `Recreate` 전략 | Argo CD가 Git과 실제 워크로드의 목표 복제본 수를 비교 |

Core·AI는 `deployment-patch.yaml`의 `replicas: null`로 최종 워크로드에서 고정 복제본 수를 제거합니다. 별도 플랫폼 배포 대상인 API Gateway는 [Base](../../gitops/applications/base/api-gateway/gateway.yaml)부터 고정 복제본 수가 없습니다. 세 Application 모두 별도 비교 예외 없이 기본 동기화 방식을 사용합니다. Gateway의 [HPA](../../gitops/applications/overlays/eks/api-gateway/hpa.yaml)는 nginx 컨테이너의 CPU 사용률 목표 60%를 기준으로 Pod를 1~3개로 조절합니다.

예를 들어 운영자가 Ops를 2개로 늘리면 Argo CD가 차이를 감지해 `OutOfSync`로 표시합니다. 이 상태에서는 새 배포 태그를 발행하거나 배포 성공으로 처리할 수 없습니다. `selfHeal: false`이므로 수동 변경만으로 즉시 1개로 복구되지는 않습니다. 배포 후에는 복제본 수를 직접 재검사하지 않으므로 변경 감지 시점은 Argo CD의 상태 갱신에 따릅니다.
Ops API의 환경변수와 노드 선택자는 `ops-sync`와 두 Job에도 적용됩니다. 참조가 누락되거나 추가 PVC나 `envFrom`이 있으면 CI가 실패합니다.
새 환경에서는 먼저 해당 namespace에 Secret과 결과 PVC(`restored-results`)를 준비합니다. 앱 태그에는 참조만 포함됩니다.
기존 데이터와 PVC는 [플랫폼 배포](../../gitops/docs/platform-argo.md)에서도 생성·삭제 대상에서 제외합니다.

워크로드의 Secret 참조, PVC 연결, 일반 환경변수와 노드 선택자가 현재 태그와 일치하는지는 Argo CD가 판단합니다. `selfHeal`이 꺼져 있어 수동 변경으로 발생한 차이는 자동 복구되지 않습니다.
새 태그를 발행하기 전에는 최종 Overlay와 훅의 환경변수·노드 배치를 소스 설정과 대조합니다. 노드 배치 변경만으로 과거 커밋을 다시 렌더링하지 않습니다.
CI는 유료 평가를 켰을 때만 실행기의 `llmops-openai` Secret에서 `OPENAI_API_KEY`를 참조하도록 검사합니다. 배포 후에는 유료 평가 설정과 Core 문서 작업 활성화 여부도 확인합니다.

## 실패 시

동기화 실패, 시간 초과, main 변경을 감지하면 후속 태그 발행과 웹 전환을 중단합니다.
이미 발행된 태그는 다른 서비스가 실패해도 Argo CD가 계속 동기화할 수 있습니다. 정상 배포된 서비스는 유지합니다.
일반 EKS 배포 중 이번 리비전의 실패가 확인되면 [배포 단위별 자동 롤백](continuous-deployment.md#서비스별-자동-롤백)합니다. CodeBuild가 직전 정상 이미지와 설정으로 새 태그를 발행하고 Argo CD가 동기화합니다. 복구가 성공해도 이번 웹 전환은 중단합니다.

Core·Catalog·AI·Ops·평가 실행기 단독 배포 또는 API Gateway의 [롤백 도중 러너가 중단](continuous-deployment.md#단독-롤백-도중-actions가-중단된-경우)되면 감시 워크플로가 Git의 진행 태그를 확인합니다. 같은 실행에서 `backend-deploy`를 최대 두 번 재실행하고 미완료 대상만 처리합니다. 복구 태그가 이미 발행됐다면 새 러너는 해당 리비전의 적용 결과를 검증합니다. Argo CD의 동기화 재시도 횟수는 그대로입니다.

Core·Catalog·Ops는 CI와 서비스별 배포 대상 선정 단계에서 [DB 하위 호환성](continuous-deployment.md#db-하위-호환성-검사)을 검사합니다. 롤백해도 DB는 되돌리지 않습니다.

Ops 단독 실패 시 기존 실행기의 리비전과 정상 상태를 확인하고 Ops API와 `ops-sync`를 함께 복구합니다. 복구 훅은 Ops 단독 복구 시 직전 정상 Ops 이미지를, 실행기 단독 복구 시 현재 Ops 이미지를 사용합니다. PreSync에서 마이그레이션과 프롬프트 초기화를 건너뜁니다. 실패한 배포가 중지한 접수는 같은 접수 ID로 유지하고, 실행 환경 검증을 통과하면 이전 상태로 돌립니다. 이미 접수가 복원됐다면 새 ID로 중지하고 복원합니다. 운영자의 변경은 덮어쓰지 않습니다.

[Ops와 평가 실행기 공동 복구](continuous-deployment.md#ops와-평가-실행기-공동-복구)에서는 두 서비스의 직전 정상 리비전을 각각 확인합니다. 실행기까지 배포했다면 Ops PreSync가 접수 중지를 유지하고 Ops API와 `ops-sync`를 먼저 복구합니다. 복구된 Ops의 이미지와 리비전, 정상 상태가 확인돼야 실행기 복구 태그를 발행합니다. 실행기 PostSync에서 평가 환경을 검사한 뒤 접수를 복원합니다. Ops 단계에서 실패해 실행기 태그가 발행되지 않았다면 기존 실행기를 유지하고 Ops의 PostSync가 접수를 복원합니다.

[같은 커밋으로 재시도](continuous-deployment.md#부분-실패와-재시도)하면 배포된 서비스는 건너뛰고 누락된 대상만 처리합니다.
Ops 성공 후 실행기 태그가 누락된 경우에는 원래 배포 커밋을 검증해 실행기만 이어서 배포합니다.
이미 발행한 태그의 동기화가 실패했다면 먼저 해당 Argo 작업과 Ops 접수 상태를 확인합니다. 다른 배포 ID가 기존 중지를 해제할 수 없습니다.

### 배포 확인 오류 읽기

`gitops.py`는 실패하면 `eks_gitops_error` JSON 한 줄을 stderr에 남기고 종료 코드 1을 반환합니다.
`stage`로 실패 위치, `error_type`으로 예외 종류, `code`로 오류 분류를 확인합니다.
개별 워크로드 조회 실패에는 고정된 서비스 이름인 `resource`도 포함됩니다.

| stage | 확인할 대상 |
|---|---|
| `wait.receipt` / `wait.connect` / `wait.settings` | 배포 증거 파일, AWS·kubeconfig 연결, 해당 커밋의 설정 |
| `wait.initial_ci` / `wait.source` | 시작 시 필수 CI와 대기 중 main 커밋 변경 여부 |
| `deploy.baseline` | `SERVICE_TAG_PENDING`으로 표시된 앱의 최신 태그와 실제 동기화 리비전 |
| `deploy.group` / `wait.publish` | 대상 서비스의 배포 기록, 이미지 digest, CI, Git 태그 및 평가 배포 재개 조건 |
| `wait.application` / `wait.deployment` | Argo Application 또는 표시된 앱 조회 |
| `wait.verify` / `wait.timeout` | 실제 revision·hook·이미지·준비 상태 검사 또는 대기 시간 초과 |
| `rollback` / `rollback.application` | `rollback-<서비스>.json`의 마지막 단계, 기존 ECR 이미지, 이전 배포 설정 및 복구 태그 상태 |
| `wait.final_ci` | Argo 배포 확인 후 마지막 필수 CI 재검사 |

오류 코드 `ROLLBACK_VERIFIED`와 `JOINT_ROLLBACK_VERIFIED`는 복구를 확인하고 원래 배포의 웹 전환을 차단했다는 뜻입니다. `ROLLBACK_CONFLICT`나 `JOINT_ROLLBACK_CONFLICT`가 기록되면 실패한 커밋, 진행 태그, 최신 배포 태그와 이번 실행의 배포 계획을 대조합니다.

예를 들어 `code=RATE_LIMITED, tool=gh, http_status=403`은 GitHub가 요청 제한을 보고한 경우이며,
같은 403이어도 요청 제한 문구가 없으면 `ACCESS_DENIED`로 기록합니다. 429는 `RATE_LIMITED`,
5xx는 `REMOTE_SERVER_ERROR`, 프로세스 시간 초과는 `COMMAND_TIMEOUT`입니다.
분류할 근거가 없는 명령 실패는 `COMMAND_FAILED`로 남기며 네트워크 장애로 단정하지 않습니다.
진단 JSON에는 명령 인자·응답 본문·원문 stderr·예외 메시지·환경변수·전체 Application을 넣지 않습니다.

`eks_gitops_checkpoint`의 `stage=wait.argo_verified` 뒤에 `wait.final_ci` 오류가 있다면
Argo 배포 검사는 통과했지만 최종 CI 검사는 실패한 것입니다. 이 checkpoint만으로 전체 배포 성공을
판정하지 않습니다. 오류를 자동 재시도하거나 성공으로 바꾸지 않으며 Vercel 전환 차단을 유지합니다.
이 진단 추가는 과거 로그에서 숨겨진 원인을 소급해 복원하지 않습니다.

## 검증

Infra CI는 ECR·CI 검증, 앱·Gateway Kustomize 렌더링과 DB·외부 서비스 Helm 렌더링, 태그 불변성, 관리권·설정 제한,
동기화 revision·hook·이미지·시간 초과와 읽기 전용 RBAC를 검사합니다.
Ops CI는 MySQL 8.4에서 local·EKS 태그의 접수 보호·migration 실패·재시도·관리자 중지 보존을 검사합니다.
오프라인 테스트와 실제 Argo 설치·자동 배포 검증은 별도로 보고합니다.

### 2026-10-12 로컬 확인

| 검증 | 결과 |
|---|---|
| `test_eks_gitops`·`test_eks_release` | 최신 main 리베이스 후 29개 통과. 실제 Helm·Kustomize 렌더링, CI·ECR 재검사, 태그 불변성, 동기화·이미지 및 Vercel 승격·상태 조회 검증 포함 |
| 기존 `test_local_release` | 6개 통과. 공유 함수 변경 후 로컬 자동 배포 회귀 확인 |
| Ops local·EKS 단위 테스트 | DB 없는 8개 통과. MySQL 통합 검증을 대신하지 않음 |
| 수집한 EKS 설정과 오프라인 대조 | 앱 6개의 selector·노드 배치/affinity·자원·환경/Secret 참조·PVC 이름 보존 확인. 실제 적용 전에는 최신 상태를 다시 수집해야 함 |
| Ruff·actionlint·문서·구성도 | 정적 검사, 변경 링크, 이미지 로고 26개·텍스트 경계, `git diff --check` 확인 |

Ops 검사는 기존 Python 3.12 가상환경에서 수행했습니다. `uv run --locked`의 의존성 동기화는
PyPI 연결 실패로 당시 로컬에서 완료하지 못했습니다. 이후 위 배포 SHA의 필수 CI 5개가 모두 성공해
잠금 환경·MySQL 8.4·컨테이너 전체 검증을 확인했습니다.
추가로 실행된 기존 EKS 백업 테스트 1건은 macOS `tar`가 `--sparse`를 지원하지 않아 실패했습니다.
해당 코드와 테스트는 변경하지 않았고 Linux Infra CI의 검증을 유지합니다.

[Argo 태그 추적](https://argo-cd.readthedocs.io/en/stable/user-guide/tracking_strategies/) ·
[동기화 단계](https://argo-cd.readthedocs.io/en/stable/user-guide/sync-waves/)
