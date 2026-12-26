# GovBiz Kubernetes · GitOps

[Prometheus 지표 수집](docs/prometheus.md) · [Grafana 배포 품질 대시보드](docs/grafana.md) · [Argo CD 설정](argocd/README.md) · [EKS Application](argocd/applications/eks/) · [로컬 Application](argocd/applications/local/) · [AppProject](argocd/projects/)

애플리케이션과 배포 설정은 통합 저장소의 `infrastructure/gitops/`에서 함께 관리합니다.
EKS의 [기반 리소스](cluster/eks/)와 [검증 권한](argocd/release-rbac/)은 각각 전용 브랜치에서 동기화합니다. 개발은 `skn-* → main` PR 흐름을 사용하며,
필수 CI와 이미지 발행 검증은 유지합니다. [제거 범위와 현재 상태](docs/deployment-candidates.md)를 참고하세요.
LLMOps 개발 순서는 [후속 개발 전략](../../docs/llmops-next-development-plan.md)을 따릅니다.

EKS는 서비스마다 Kustomize Overlay와 Argo CD Application이 하나씩 있습니다.
예를 들어 [Core Application](argocd/applications/eks/services/core-service/govbiz-core.yaml)은
`govbiz-core/` 태그의 [Core Overlay](applications/overlays/eks/core-service/kustomization.yaml)를 직접 읽습니다.
이 Overlay가 [Core Base](applications/base/core-service/)에 운영 설정과 HPA, PDB를 결합합니다.

[상위 EKS Kustomization](applications/overlays/eks/kustomization.yaml)은 5개 서비스의 Overlay만 나열합니다. CI는 렌더링한 Secret 이름·키와 결과 PVC를 승인된 목록과 대조합니다. Argo CD가 배포 태그와 실제 Deployment의 참조·환경변수·노드 배치 차이를 감지합니다. Argo CD가 Deployment 준비 상태와 훅 성공 여부를 판정합니다. 배포 도구는 동기화 결과와 배포 기록을 대조하고 필수 훅의 이름과 유형을 확인합니다.

기존 EKS 배포를 갱신할 때는 다섯 서비스 모두 목표 복제본 수가 0보다 큰지 사전에 확인합니다. Core·AI는 EKS Overlay에서 고정 복제본 수를 제거하고 Argo CD의 기본 비교 정책을 사용합니다. 복제본 수는 Kubernetes HPA가 조정합니다. Catalog·Ops·평가 실행기는 CI가 `replicas: 1`과 `Recreate`를 검사하고 Argo CD가 실제 설정과의 차이를 감지합니다. [복제본 설정과 배포 전 점검](../eks/docs/argo-cd.md#복제본-설정과-배포-전-점검)
[서비스별 변경 대상 선정](../eks/docs/argo-cd.md#서비스별-배포)은 마지막 배포 소스와 현재 소스의 `git diff`를 사용합니다. 공통 빌드 입력은 이를 사용하는 서비스 모두에 반영하고, Base나 EKS Overlay만 바뀌면 해당 서비스의 기존 이미지를 재사용합니다.
[EKS 배포 도구](../eks/scripts/gitops.py)는 기존 설치 확인에서는 Kustomize를 실행하지 않습니다. 태그 생성 시 배포 대상의 원본만 서비스별로 렌더링하고 같은 입력의 결과를 재사용합니다. 평가 실행기 단독 배포는 두 훅을 생성하기 위해 Ops 원본이 추가로 필요합니다. 이때 Ops는 재배포하지 않습니다. 이미지 digest와 훅을 반영한 최종 배포 설정은 선택한 서비스별로 한 번씩 렌더링해 검증합니다.
[로컬](applications/overlays/local/kustomization.yaml)은 웹을 포함한 6개 Deployment를 한 Application으로 관리합니다.

[Core 데이터 및 서비스 복구 실증](docs/core-recovery.md)은 임시 kind에서 MySQL 삭제 직전 시점 복구, Pod 교체와 Service 연결 복구를 공고 상세 API로 확인합니다.

[공고 복구 검증](tests/eks-mysql.sh)은 격리된 MySQL 8.4에서 [삭제 기록](reliability/overlays/eks/deletions.py)으로 찾은 시점과 수동 GTID로 복원한 결과를 비교합니다. [개별 선택](../eks/docs/reliability.md#삭제된-공고만-선택-복구)의 후보 조회·페이지 이동·충돌 검증과 [일괄 복구](../eks/docs/reliability.md#선택한-삭제-트랜잭션-일괄-복구)를 함께 검사합니다. 한 트랜잭션에서 삭제한 150건 중 이미 복구한 2건과 별도로 삭제한 공고를 건드리지 않고 나머지 148건을 복구하는지, 승인 대상 변경이나 삽입 실패 시 일부만 저장되지 않는지 확인합니다.

[AI Canary와 자동 롤백 실증](docs/ai-canary.md)은 별도 kind에서 Gov 에이전트 API의 503 오류와 지연, 정상 승격을 검증합니다.

[Core Canary와 자동 롤백 실증](docs/core-canary.md)은 별도 kind 클러스터에서 Prometheus와 Argo Rollouts로 오류·지연·정상 응답을 판정합니다. 개발용 로컬 배포는 기존 방식을 유지합니다. [EKS 운영 설정](../eks/docs/reliability.md)은 Core·AI Rollout과 MySQL 백업·복구를 별도로 구성합니다.

저장소 루트에서 다음 명령으로 Core의 배포 구성을 확인할 수 있습니다.

```bash
kubectl kustomize infrastructure/gitops/applications/overlays/eks/core-service
```

`main`에서는 이미지에 `unpublished`가 표시됩니다. 배포 태그에는 검증한 ECR 이미지 digest와 소스 SHA가 들어갑니다.
[서비스별 태그 발행과 검증](../eks/docs/argo-cd.md#서비스별-배포)에서 각 경로와 동기화 순서를 확인할 수 있습니다.

| Core Service 구성 | 파일 |
|---|---|
| 공통 설정 | [base/core-service/deployment.yaml](applications/base/core-service/deployment.yaml) |
| EKS 설정 | [overlays/eks/core-service/deployment-patch.yaml](applications/overlays/eks/core-service/deployment-patch.yaml) |
| 로컬 설정 | [overlays/local/core-service/deployment-patch.yaml](applications/overlays/local/core-service/deployment-patch.yaml) |
| EKS 자동 확장 | [overlays/eks/core-service/hpa.yaml](applications/overlays/eks/core-service/hpa.yaml) |

서비스별 `deployment-patch.yaml`에서 환경변수, 노드 배치, CPU·메모리와 Secret 참조를 관리합니다.
결과 PVC 이름은 [EKS 실행기](applications/overlays/eks/evaluation-runner/deployment-patch.yaml)와
[로컬 실행기](applications/overlays/local/evaluation-runner/deployment-patch.yaml)의 `claimName`에 지정합니다.
Secret 원문과 PVC 자체는 별도로 준비합니다.

## 어디를 수정해야 하나요?

| 작업 | 경로 |
|---|---|
| 업무 서비스·평가 실행기·로컬 웹 | [applications/base](applications/base/)에서 공통 설정, [applications/overlays](applications/overlays/)에서 EKS·로컬 차이 관리 |
| MySQL·Redis·Elasticsearch·RabbitMQ | [charts](charts/)의 자체 Helm 차트와 환경별 values |
| Qdrant·Prefect Server·Langfuse | [official-charts](official-charts/)의 공식 차트 버전과 환경별 values |
| EKS API Gateway | [공통 Base](applications/base/api-gateway/)와 [EKS Overlay](applications/overlays/eks/api-gateway/) |
| 로컬 초기 실행·격리 검증 | [서비스 렌더링](scripts/local/bootstrap_apps.py) · [저장소 렌더링](scripts/local/bootstrap_data.py) · [용도별 설정](kind/README.md) |
| 개인 포크·kind·격리 검증 | [kind 설정](kind/local.yaml), [격리 검증](docs/msa-local.md), [로컬 자동 동기화](docs/local-auto-sync.md) |
| 실행·검증 도구와 테스트 | [scripts](scripts/)에서 실행하고 [tests](tests/)에서 동작 검증 |
| 설치·운영 절차 | [docs](docs/)의 실행 안내와 검증 기록 |

로컬 자동 동기화는 [로컬 Overlay](applications/overlays/local/)를 사용합니다.
개인 개발 상태와 kubeconfig는 Git에서 제외한 `.local/fork/`에 그대로 보관합니다.

## 작업별 실행 도구

| 작업 | 디렉터리 | 주요 파일 |
| --- | --- | --- |
| 배포 설정 발행 | [release](scripts/release/) | [local_release.py](scripts/release/local_release.py), [platform_release.py](scripts/release/platform_release.py) |
| 공식 Helm 차트 검증·렌더링 | [scripts/helm](scripts/helm/) | [official_charts.py](scripts/helm/official_charts.py) |
| Argo CD Application·AppProject 등록 준비 | [registration_checks.py](scripts/argocd/registration_checks.py) · [환경별 Kustomization](argocd/applications/) · [평가 SHA 반영](scripts/release/evaluation_release.py) | [EKS 초기 설치](../eks/scripts/bootstrap.py)와 [로컬 등록](docs/local-auto-sync.md)의 `kubectl create -k` |
| 배포 전 설정 검증 | [validation](scripts/validation/) | [check_kubernetes.py](scripts/validation/check_kubernetes.py) |
| 로컬 kind 환경 관리 | [local](scripts/local/) | [fork_cluster.py](scripts/local/fork_cluster.py) |
| 로컬 실행 상태와 서비스 연결 비교 | [local](scripts/local/) | [gitops_runtime.py](scripts/local/gitops_runtime.py), [gitops_service.py](scripts/local/gitops_service.py) |
| 배포 후 동작 확인 | [smoke](scripts/smoke/) | [smoke_msa.py](scripts/smoke/smoke_msa.py) |
| Compose 유지보수 | [compose/scripts](../compose/scripts/) | [ops_compose_maintenance_operation.py](../compose/scripts/ops_compose_maintenance_operation.py) |
| 데이터 백업·복원 | [backup/scripts](../backup/scripts/) | [ops_state_snapshot.py](../backup/scripts/ops_state_snapshot.py) |

관련 테스트는 [tests](tests/)에서 관리합니다. 저장소 루트에서 `PYTHONPATH=. python3 -B -m unittest discover -s infrastructure/gitops/tests -p 'test_argocd_registration_checks.py'`처럼 대상 파일을 지정합니다.

## Argo CD 배포 단위

[EKS용 Terraform](../eks/terraform/argocd/)과 [개인 kind](docs/local-auto-sync.md#개인-kind에-argo-cd와-대시보드-설치)는 같은 공식 차트로 Argo CD와 대시보드를 설치합니다. 로컬에서는 `fork_cluster.py argocd`를 선택적으로 실행합니다.

필수 CI를 통과한 커밋에서 배포 태그를 발행합니다. 각 Application을 등록한 뒤에는 Argo CD가 설정된 태그 또는 브랜치를 자동 추적합니다.

| 배포 대상 | 구성 도구 | 추적하는 Git 참조 |
|---|---|---|
| [EKS 업무 서비스 4개·평가 실행기·PDB 5개](../eks/docs/argo-cd.md#서비스별-배포) | Kustomize, Application 5개 | `govbiz-ops/`, `govbiz-catalog/`, `govbiz-ai/`, `govbiz-core/`, `govbiz-evaluation-runner/` |
| [로컬 업무 서비스·실행기·웹](docs/local-auto-sync.md) | Kustomize | `govbiz-local/` |
| [EKS API Gateway](applications/overlays/eks/api-gateway/) | Kustomize | `govbiz-platform-eks/api-gateway/` |
| [EKS MySQL 정기 백업](reliability/overlays/eks/) | [백업 전용 Application](argocd/applications/eks/mysql-backup/) 1개와 Kustomize, [복구 절차](../eks/docs/reliability.md) | `deploy/eks/mysql-backup` |
| [Core·Catalog·Ops MySQL](charts/govbiz-mysql/) | MySQL 공통 Helm 차트, Application 3개 | `govbiz-data-<환경>/<서비스>-mysql/` |
| [Redis](charts/govbiz-redis/) · [Elasticsearch](charts/govbiz-elasticsearch/) · [RabbitMQ](charts/govbiz-rabbitmq/) | 제품별 독립 Helm 차트 | `govbiz-data-<환경>/<제품>/` |
| [Qdrant·Prefect Server·Langfuse](docs/platform-argo.md#공식-차트와-기존-운영-설정) | [공식 Helm 저장소와 Git values](official-charts/) | `deploy/values/<환경>/<제품>/<차트 버전>` |

[Cluster Autoscaler](../eks/docs/autoscaling.md)는 EKS 설치 도구가 AWS 준비를 확인해 등록하며 별도 Argo CD Application에서 배포 브랜치를 자동 동기화합니다. [Argo CD 대시보드](../eks/docs/argocd-dashboard.md)는 EKS 최초 설치 시 Argo CD와 같은 Helm 릴리스에 포함합니다. 클러스터 범위의 설치 권한을 업무 Application에 부여하지 않습니다.

MySQL·Redis·Elasticsearch·RabbitMQ의 운영 설정은 각 차트의 `environments/<환경>/<프로필>/values.yaml`에서 관리합니다.
[Core MySQL EKS 설정](charts/govbiz-mysql/environments/eks/core-mysql/values.yaml)과
[로컬 설정](charts/govbiz-mysql/environments/local/core-mysql/values.yaml)을 비교할 수 있습니다.

네 차트 모두 [service.yaml](charts/govbiz-elasticsearch/templates/service.yaml)에 접속 포트와 Pod 선택 조건을,
[statefulset.yaml](charts/govbiz-elasticsearch/templates/statefulset.yaml)에 컨테이너와 기존 PVC 연결을 정의합니다.
[환경별 설정](charts/govbiz-elasticsearch/environments/eks/elasticsearch/values.yaml)을 바꿀 때는
[values.schema.json](charts/govbiz-elasticsearch/values.schema.json)에서 허용하는 항목을 확인합니다.
각 환경의 `image.repository`와 `image.digest`가 컨테이너 이미지를 결정합니다.
예를 들어 [EKS의 Ops MySQL](charts/govbiz-mysql/environments/eks/ops-mysql/values.yaml)에서 digest만 바꾸면 해당 환경의 Ops MySQL만 배포 대상으로 선택됩니다.

Argo CD는 `helm.valueFiles`로 환경별 파일을 읽습니다. 이미지 매개변수를 별도로 전달하지 않습니다.

[공식 차트 설치 조건](docs/platform-argo.md#공식-차트-신규-설치)에서 EKS 일괄 등록과 로컬 설치 범위를 확인합니다.
[Application 최초 등록](docs/platform-argo.md#application-최초-등록) 전에 자동 동기화 대상과 권한을 확인합니다.

## 초기 실행과 평가 배포

| 대상 | 설정 |
| --- | --- |
| 로컬 초기 실행·격리 검증 | [서비스 Base](applications/base/)와 [로컬 Overlay](applications/overlays/local/)를 [검증용 Overlay](applications/overlays/integration-test/README.md)와 조합하고 [테스트 실행 설정](scripts/smoke/config/README.md)은 별도 관리 |
| [독립 통합 테스트](applications/overlays/integration-test/README.md) | 업무 검증은 Qdrant를 사용합니다. 평가 검증은 [Prefect](official-charts/prefect/integration-test/values.yaml)와 [평가 실행기](applications/overlays/integration-test/evaluation-runner/)를 따로 실행합니다. |
| 임시 DB | [로컬 Helm 차트](charts/)와 [업무 검증용 공식 Qdrant 차트 설정](official-charts/qdrant/integration-test/values.yaml)로 저장소별 임시 PVC 생성 |
| EKS | [업무 서비스와 평가 실행기 Overlay](applications/overlays/eks/)와 [공식 Prefect Helm 차트 설정](official-charts/prefect/eks/) |
| 로컬 독립 평가 배포 | [공식 Prefect 차트의 기존 PVC 설정](official-charts/prefect/local/existing-pvc.yaml)과 [평가 실행기 Overlay](applications/overlays/local/evaluation-runner/) |
| Langfuse의 PostgreSQL·Redis·ClickHouse·MinIO | [Langfuse 공식 차트의 EKS 설정과 Sync Wave](official-charts/langfuse/eks/values.yaml) |

독립 평가 배포는 공식 Helm 차트로 Prefect를 렌더링하고, 실행기는 Kustomize로 구성합니다. 두 Deployment는 기존 SQLite·결과 PVC에 각각 연결하고 복제 수 0으로 시작합니다. Argo CD Multiple Sources로 공식 차트와 Git의 배포 설정을 직접 연결합니다. 신규 설치에는 `local/values.yaml`을 사용하고 기존 SQLite를 연결할 때는 `local/existing-pvc.yaml`을 추가로 적용합니다. Git 소스는 두 설정 파일과 [NetworkPolicy](official-charts/prefect/local/networkpolicy.yaml)를 함께 제공합니다. [로컬 통합 배포](applications/overlays/local/kustomization.yaml)는 실행기 Overlay만 포함하고 복제 수를 1개로 지정합니다. Prefect는 별도로 관리합니다. [평가 배포 절차](docs/evaluation-kubernetes.md)에서 실행 조건과 Secret 참조를 확인합니다.
로컬 평가 상태 조회와 백업은 각 Application이 해당 배포 경로를 가리키는지 확인합니다. 경로가 다르면 상태 조회에 주의가 표시되고 백업은 중단됩니다. 기존 Application이나 PVC를 자동으로 변경하지 않습니다.

## 최종 배포 목표와 완료 기준

**최종 목표는 우리가 운영하는 전체 실행 구성을 Kubernetes로 통일하는 것입니다.**
Kubernetes와 Compose를 함께 쓰는 구조는 로컬 개발용입니다. 개인 배포 환경의 실행 서비스는
2026-10-11 웹 전환까지 Kubernetes에 모았으며, AWS 운영 배포의 완료와는 구분합니다.

| 배포 범위 | 최종 기준 |
| --- | --- |
| 웹·업무 서비스 | 배포용 웹과 Core·Catalog·AI·Ops API/sync를 Kubernetes에서 실행하고 외부 접근·인증 경로 검증 |
| 평가 실행 | Prefect와 evaluation-runner를 독립 배포하고 실행기가 Ops에 결과 전송 |
| 관측 | Langfuse 웹·worker와 PostgreSQL·ClickHouse·Redis·객체 저장소까지 이전 |
| 업무 데이터·기반 서비스 | 서비스별 MySQL, 검색·벡터 저장소, 캐시와 사용하는 큐의 영속성·복원·접근 제어 검증 |
| 배포·복구 | 검증된 이미지·설정을 Argo CD로 관리하고 migration·중지·재개·백업 복원·재시작 후 보존을 검증 |

단계별 완료는 `구성 코드 → 격리 Kubernetes 검증 → 실제 이전 → Compose 의존 제거`로 구분합니다.
배포 대상이 로컬 Compose, 호스트 데이터 마운트 또는 Windows/WSL 중계에 의존하지 않고,
기존 Compose 배포 인스턴스가 꺼진 상태에서 업무·평가·보고서·관측·복구가 검증돼야 전체 이전 완료입니다.
로컬 개발용 Compose는 유지하며 원본 볼륨 삭제는 별도의 데이터 보존 판단입니다.
OpenAI·공공 데이터 등 외부 API는 기존 서비스 계약을 유지합니다.

`bootstrap_data.py`는 격리 검증용 PVC만 생성합니다. 운영 DB의 PVC 참조는 환경별 Helm values에서 관리합니다.

개인 환경의 평가 저장소·실행기·Ops 연결은 2026-10-10에 실제 전환했습니다.
새 Kubernetes 평가 데이터의 암호화 백업·격리 복원까지 완료했습니다. Langfuse와 관련 저장소
6개도 실제 전환해 원본 Compose 중지 상태에서 무료 평가·점수 저장·보고서 조회를 확인했습니다.
최신 데이터 복원과 실제 전환 상태는
[Langfuse Kubernetes 이전 기록](docs/langfuse-kubernetes.md)에서 관리합니다.
웹도 공개 digest로 실제 배포하고 관리자 로그인·공고·평가 이력·보고서 보존을 확인했습니다.
[웹 Kubernetes 배포](docs/web-kubernetes.md)에 실제 Argo 인계와 접속 기록이 있습니다.
EKS는 [최초 설치 안내](../eks/docs/bootstrap.md)에 따라 구성합니다.

## 현재 상태

| 항목 | 지원 범위 |
| --- | --- |
| 서비스 | 자동 배포용 Kustomize Deployment·Service, Ops PreSync·PostSync Job |
| 로컬 Kubernetes | 로컬 소스의 `up --local-images` 또는 현재 CI·발행·receipt를 검증하는 GHCR `up` |
| 이미지 발행 | 개인 포크의 같은 소스 SHA에 대한 필수 CI와 이미지 검증 후 GHCR 발행 |
| 별도 배포 PR | 제거. 자동 브랜치 생성·PR 생성·검사 dispatch 없음 |
| Argo 입력 준비 | `deployment.py plan-gitops`: 검증된 공개 이미지·소스 SHA로 고정한 수동 동기화 계획 출력 |
| 평가 Argo 최초 동기화 요청 | `evaluation_release.py --request-dormant-sync`: 검증한 Prefect와 평가 실행기 두 Application에 replica 0 수동 sync 요청. 완료·실행 검증은 별도 |
| 평가 Argo 적용 완료 확인 | `evaluation_dormant_status.py`: 같은 발행본의 Synced/Healthy·실제 선언·보존 PVC·Pod 부재를 읽기 전용으로 대조. 기동 승인은 별도 |
| 평가 저장 서비스 기동 요청 | `evaluation_storage_start.py --request-start`: 데이터·원본·인증·정책 재검증 후 Prefect만 replica 1로 수동 sync 요청. 실행기·Ops 전환과 rollout 검증은 별도 |
| 평가 저장 서비스 기동 관측 | `evaluation_storage_start.py --verify-started`: 수동 동기화 완료·두 Ready Pod·Service 연결 대조. 실행기는 replica 0 유지, 실제 HTTP·데이터 검증과 Ops 전환은 별도 |
| 평가 저장 서비스 HTTP 검증 | `evaluation_storage_start.py --verify-http`: 검증된 Pod의 임시 loopback 포워딩으로 결과 인증·보고서 해시·Prefect 완료 이력을 백업과 대조. 클러스터 내부 통신·실행기 활성화·Ops 전환은 별도 |
| 발행본 기준 연결 설정 비교 | [deployment.py review-published-runtime --state-dir ...](docs/image-promotion.md#검증된-공개-발행본으로-기존-연결-설정-비교하기)로 검증된 공개 발행본과 로컬 실행 설정의 차이를 확인합니다. |
| Ops 백업 전 중지·복구 계획 | `ops_maintenance_plan.py`: dev 또는 안정된 수동 Argo 환경에서 대상·원래 실행 상태를 조회. `--runtime-keys`는 로컬 Ops 이미지 일치도 확인. 접수 중지·백업·서비스 변경 없음 |
| 개인 환경 Argo 인계 | 2026-10-07 공개 이미지 4개를 수동 동기화해 `Synced/Healthy` 확인. 아래 실행 기록 참고 |
| 전환 후 평가 데이터 백업 | `ops_db_snapshot.py backup --kubernetes-evaluation` → 기존 통합 백업. 새 PVC 데이터의 실제 MySQL·임시 Kubernetes PVC 복원 완료 |
| 개인 환경 평가 서비스 이전 | 2026-10-10 Prefect·실행기·결과 서버와 Ops 연결을 실제 전환. 무료 평가 6사례·보고서 조회 성공, 원본 Compose 평가 서비스 3개 중지·볼륨 보존 |
| 개인 환경 Langfuse 이전 | 2026-10-10 web/worker·저장소 4개 기동 및 실행기의 내부 Service 연결 완료. 무료 평가 6사례·점수 22개 갱신 확인. 원본 Compose 6개 중지·볼륨 보존. 새 설치의 기본 replica는 0 유지 |
| 웹 배포 구성 | 정적 웹 이미지·Core/Ops 프록시·웹 Kustomize Base. 개인 환경의 실제 웹 주소 전환과 공개 이미지 발행은 후속 단계 |
| Argo 자동 배포 | `Local Argo release`: 같은 최신 main의 CI·6개 이미지 receipt 검증 → 불변 배포 태그 → 웹·업무·평가 6개 Deployment의 단일 Application 자동 sync. 기존 환경의 최초 인계 필요. prune·selfHeal 비활성 |
| 기존 수동 Argo 환경 | 상태 조회·백업과 로컬 실행 기록을 통한 발행본 검증 |

GHCR `up`은 별도 배포 브랜치 없이
[현재 발행 검증 경로](docs/image-promotion.md)로 초기화합니다.
상시 자동 배포는 [로컬 자동 동기화 설정](docs/local-auto-sync.md)을 따릅니다.
개인 환경 1곳은 검증된 `e7898ec` 공개 발행본으로 최초 수동 인계를 마쳤습니다.
이후 Ops와 평가 서비스는 검증된 `2cab488` 발행본으로 전환했으며 Core·Catalog·AI는 기존 배포를 유지합니다.
[실제 백업·migration·Argo 인계 기록](../../docs/ops-upgrade-runbook.md#개인-환경-공개-이미지의-argo-인계--2026-10-07)을 참고하세요.
`plan-gitops`는 자동 동기화를 끈 검토용 구성을 출력하며, 개인 환경 호환성 확인이나 실제 배포를 수행하지 않습니다.
공개 발행본이 없거나 소스·CI 검증에 막히면 `publicationBlocker`에 현재 기본 브랜치의 원본 병합·필수 CI·
발행 단계 진단을 표시합니다. 진단 결과는 배포 승인이 아니며 기존 차단과 종료 코드 1을 유지합니다.
`--state-dir`을 지정하면 먼저 개인 연동 설정·네 서비스의 Deployment·Service·연결된 Ops·sync 구성을 읽어 충돌을 차단합니다.
보고서에는 개인 연동 기능과 현재 checkout의 서비스별 기본 환경 대비 변경·추가·누락된 설정 이름을 값 없이 표시합니다.
같은 checkout의 Base를 임시 경로에서 렌더링해 저장소·실행 명령·초기화 컨테이너·복제 수·배포 전략 차이도 차단합니다.
probe·자원 요청/한도·Pod 및 컨테이너 보안·서비스 계정·DNS 설정 차이도 값 없이 보고하며, 실제 건강 상태나 RBAC 권한 검증은 별도입니다.
노드 선택·affinity·toleration·배치 분산·scheduler·우선순위·RuntimeClass·scheduling gate·resource claim의
선언 차이도 정책 차단에 포함합니다. 실제 노드 조회나 스케줄링 가능 여부 검증은 수행하지 않습니다.
Service의 selector·포트·노출 설정과 Deployment 라벨·selector를 비교하고, Pod 선택 및 이름 기반 targetPort의 선언상 연결도 검사합니다.
자동 할당 IP·기본값은 차이에서 제외하며, EndpointSlice·실제 통신·NetworkPolicy 검증은 포함하지 않습니다.
이 제한된 사전 검사는 전체 실행 환경의 호환성 검증을 대신하지 않습니다.
현재 Service의 실제 연결 대상은 `fork_cluster.py status --json --network-details`로 별도 확인할 수 있습니다.
EndpointSlice와 준비된 Pod의 UID·IP·포트를 대조하며 HTTP 통신 성공은 검증하지 않습니다.
[연결 대상 진단 안내](../../docs/local-fork-development.md#kubernetes-service의-실제-연결-대상-확인)를 참고하세요.
`status --json`의 `argocd.evaluation`은 Prefect와 평가 실행기 두 Application의 누락·선언·동기화 상태를 별도로
표시합니다. replica 0의 준비 상태도 관찰 대상이며 실제 실행·이전 완료를 증명하지 않습니다.
[평가 Application 진단 범위](docs/evaluation-kubernetes.md#평가-argo-application-상태-조회)를 참고하세요.

## 팀원 시작 경로

[Windows 수동 설치 안내](../../docs/windows-kubernetes-setup.md)의 소스 이미지 빌드와
`up --local-images` 경로를 사용합니다. [공통 개발 안내](../../docs/local-fork-development.md)의
개발 감시·웹 연결은 유지합니다. 소스 이미지 경로에는 GHCR 계정이나 PAT가 필요하지 않습니다.
검증된 GHCR 이미지를 사용할 때는 `gh` 로그인과 해당 이미지의 pull 권한을 준비하고 일반 `up`을 실행합니다.

로컬 개발용 Compose는 유지합니다. 개인 배포 환경의 Prefect·평가 실행기·결과 저장소와
Langfuse·전용 저장소는 Kubernetes에서 실행되며, 원본 Compose 서비스 9개는 중지되어 있습니다.
[실제 이전 기록과 남은 완료 기준](docs/evaluation-kubernetes.md)을 참고하세요.
[Ops 연결 계약](docs/ops-runtime.md)과 [스키마·migration 계약](docs/ops-migration.md)을 따릅니다.
전환 전 원본 볼륨은 보존하지만, 전환 후 생성된 데이터는 새 Kubernetes PVC에 있습니다.

GitHub Actions는 저장소 루트의 [infra-ci.yml](../../.github/workflows/infra-ci.yml)에 둡니다.
중첩 `.github/workflows`와 앱 submodule은 경계 검사에서 거절합니다.

## 정적 검증

저장소 루트에서 아래 디렉터리로 이동합니다. Python 3.13, Helm 4.3.0,
kubectl 1.36 계열이 필요합니다. 클러스터 생성이나 기존 컨텍스트 접근은 하지 않습니다.

```bash
cd infrastructure/gitops
python3 -m venv .tools/venv
.tools/venv/bin/python -m pip install -r scripts/requirements.txt
.tools/venv/bin/python -B scripts/validation/check_repository.py
.tools/venv/bin/python -B scripts/validation/check_kubernetes.py
.tools/venv/bin/python -B scripts/validation/check_msa.py
.tools/venv/bin/python -B scripts/validation/check_portfolio.py
PYTHONPATH=../.. .tools/venv/bin/python -B -m unittest discover -s tests -p 'test_*.py'
git diff --check
```

Infra CI의 `kubernetes-manifests` 작업에서 `tests/test_*.py` 전체를 **한 번** 실행합니다.
저장소 경계·발행본·복원·Helm 렌더링 테스트가 모두 포함되므로 `repository`와 `helm-gitops`에서
같은 테스트를 다시 검색하지 않습니다. 두 작업은 각각 문서·경계 검사와 Chart 검증·lint를 맡습니다.
Infra CI의 필수 테스트에 포함된 [정책 테스트](tests/test_check_kubernetes.py)는 로컬과 EKS의 렌더링 결과를 테스트 간에 공유합니다. 통합 테스트 Overlay와 격리 실행 설정도 여기서 대조합니다. CI에서 동일한 검사를 별도 명령으로 반복하지 않습니다.
정책만 따로 확인할 때 사용하는 [check_kubernetes.py](scripts/validation/check_kubernetes.py)는 테스트용 이미지 digest로 로컬 6개와 EKS 5개 Deployment를 렌더링합니다. EKS에서는 HPA·PDB, 노드 배치, 필수 환경변수와 Secret 참조, 결과 PVC, 유료 평가 설정과 NetworkPolicy의 일치 여부를 확인합니다.
`helm-gitops`는 Python 설치 없이 Helm CLI로 두 환경의 데이터 서비스 6개씩을 `helm lint --strict`로 검사합니다.
통합 테스트용 설정은 각 로컬 values에 추가해 `helm template`으로 렌더링합니다. AppProject 권한과 PVC 연결 등 GovBiz 정책은 `kubernetes-manifests`에서 검증합니다.
두 렌더링 작업에는 각각 Helm 4.3.0을 설치하고, 아카이브 체크섬·실행 버전을 해당 검사 전에
확인합니다. 다른 작업의 설치 결과나 GitHub 호스트 기본 Helm 버전에 의존하지 않습니다.

`test_ci_toolchain.py`는 설치·버전 검사 순서, 전체 테스트의 단일 실행, 다른 Helm 버전과 CLI 실패의
거절을 확인합니다. 필수 CI 요약은 기존 네 작업을 모두 요구하며 이미지 발행 차단 조건도 유지합니다.
기존 Helm 렌더링 테스트와 유료 실행 설정 거절 검증은 유지합니다. 이는 오프라인 렌더링이며
실제 배포나 동기화가 아닙니다.

Windows에서는 Docker Desktop Linux 컨테이너와 WSL2를 사용합니다.
**팀원 Windows에서 전체 절차가 검증되었다는 뜻은 아닙니다.** 위 POSIX 명령은 WSL용이며
네이티브 PowerShell 자동 설치 도구는 없습니다. Intel Mac과 Linux amd64 이미지가 기준입니다.

## 실제 격리 클러스터 검증

[네 서비스 실행 안내](docs/msa-local.md)에 따라 저장소 루트에서 서비스 이미지를 빌드한 뒤
이 디렉터리의 `scripts/smoke/smoke_msa.py`를 실행합니다. 임의 이름의 새 kind 클러스터만 만들며,
성공·실패 후 자신이 만든 클러스터와 테스트 데이터를 삭제합니다. 기존 Compose 볼륨·RDS·실제
환경 파일·유료 AI는 사용하지 않습니다. 기존 개발 컨테이너를 임의 중지하지 않습니다.

이 smoke 도구는 임시 클러스터용입니다. 상시 로컬 실행은 `fork_cluster.py`, 저장 감지·로컬 재빌드는
`dev.py`를 사용합니다. `up --local-images <JSON>`은 명시적인 로컬 이미지 검증 모드로, private GHCR pull 성공을
의미하지 않습니다. 유료 AI·외부 데이터 수집·메일 발송은 기본으로 꺼져 있습니다.

## 서비스명과 배포 식별자

| 서비스 | 통합 저장소의 소스 | Kubernetes 이름 |
| --- | --- | --- |
| Core | [backend/core-service](../../backend/core-service) | `core-service` |
| Catalog | [backend/catalog-service](../../backend/catalog-service) | `catalog-service` |
| AI | [backend/ai-service](../../backend/ai-service) | `ai-service` |
| Ops | [backend/ops-service](../../backend/ops-service) | `ops-service` |

저장소를 통합해도 프로세스·DB 소유권은 합치지 않습니다. Catalog는 공고 원본을 소유하고 Core는
인증된 HTTP snapshot으로 자체 조회용 복제본을 갱신합니다. Ops 관리자 인증·LLMOps 업무,
전체 내부 인증·NetworkPolicy 집행·운영 HA·백업은 별도 과제입니다.

## 과거 검증과 다음 작업

2026-09-19~20 실행 결과는 **원본 GovBiz/GovBiz-infra 및 기존 Mac 환경의 기록**입니다.
통합 저장소·새 팀원 계정·Windows·교육기관 GHCR의 배포 성공 증거가 아닙니다.

- [네 서비스 실행·GitOps 기록](docs/msa-validation-20260920.md)
- [기존 Mac portfolio 기록](docs/portfolio-validation-20260920.md)
- [로컬 Kubernetes 실행 경로](docs/portfolio-gitops.md)
- [개인 이미지 발행·승격 정책](docs/image-promotion.md)
- [서비스·데이터 경계](docs/service-boundaries.md)
- [기존 저장소 전환 기록](docs/repository-transition.md)

공통화된 코드가 있어도 각 팀원의 Actions 권한, PAT 만료, Docker 자원, Windows 실제 실행은 별도로 확인해야
합니다. 토큰·비밀번호·kubeconfig는 Git에 넣지 않습니다. 원본 교육기관의 GHCR 권한은 필요하지 않습니다.
