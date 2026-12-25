# API Gateway·DB·외부 서비스의 Argo CD 자동 동기화

[EKS](../argocd/applications/eks/)와 [로컬](../argocd/applications/local/) 배포 선언을 [AppProject](../argocd/projects/)와 함께 검증합니다.
제품별 AppProject는 [EKS](../argocd/projects/eks/)와 [로컬](../argocd/projects/local/)로 분리합니다. EKS에서만 MySQL 3개, Redis, Elasticsearch, RabbitMQ, Qdrant, Prefect의 Application이 각각 [PDB 한 개](../../eks/docs/autoscaling.md#pdb와-autoscaler-적용)를 동기화합니다.

CI는 DB 차트 경로·values 파일·태그 규칙, 공식 차트의 버전·저장소·values 브랜치, Gateway 경로를 검증합니다.
[EKS 초기 설치](../../eks/docs/bootstrap.md)는 [단계별 등록 절차](../argocd/README.md#등록-절차)에 따라 빈 단계는 Git 경로에서 `kubectl create -k`로 등록하고, 일부만 등록된 단계에서는 빠진 항목만 개별 생성합니다.
등록 전에는 설치할 커밋의 배포 입력이 최신 발행 태그와 일치하는지, 공식 차트별 원격 values 브랜치가 해당 태그와 같은 커밋을 가리키는지 확인합니다.
Gateway는 [EKS 전용 선언](../argocd/applications/eks/gateway/govbiz-api-gateway.yaml)을 사용합니다. 최종 Deployment에는 `spec.replicas`를 지정하지 않습니다. Argo CD는 Core·AI와 같은 기본 비교 정책을 사용하고 [Gateway HPA](../applications/overlays/eks/api-gateway/hpa.yaml)가 복제본 수를 조절합니다. CI는 Application의 동기화 옵션과 해당 경로에서 렌더링한 Deployment·HPA의 연결을 검사합니다.
일반 EKS 배포에서는 GitHub-hosted Runner의 `release-plan`이 직전 Gateway 태그의 Base·Overlay와 현재 소스를 비교합니다. 변경 여부와 태그 버전, 커밋 SHA는 `plan.gateway`로 전달합니다. Gateway만 변경되면 `backend-build`를 생략합니다. Gateway 변경 감지는 `release-plan`이 전담합니다. 최초 설치에서는 `platform-publish`가 Gateway 태그까지 발행하고, 플랫폼 단독 배포에서는 `platform-publish`가 변경 여부를 `backend-deploy`에 전달합니다.

Base만 변경해도 Gateway를 배포 대상으로 선택합니다. 기준 태그의 버전과 SHA는 배포 시 `backend-deploy`에서, 업무·Gateway 배포를 생략하면 `verify-unchanged` 또는 이전 검증을 재사용하는 `backend-reuse`에서 다시 확인합니다. Gateway 변경 시에는 변경된 Core·Ops의 배포 성공을 확인한 뒤 기존·신규 Gateway의 라우팅을 검증합니다. 둘 다 변경되지 않으면 플랫폼 설정 발행과 전체 이미지 준비, 최신 CI를 확인한 직후 검증합니다. Ops와 평가 실행기를 함께 배포하거나 공동 배포를 재개하면 실행기까지 확인합니다. 플랫폼 단독 배포에서는 `backend-deploy`의 Gateway 전용 단계가 현재 Core·Ops를 기준으로 검증합니다. 동기화 실패 시 [이전 Gateway 커밋으로 자동 복구](../../eks/docs/continuous-deployment.md#api-gateway-자동-롤백)를 시도합니다.
`platform-rollout`은 웹 배포 여부와 무관하게 직접 발행한 설정과 미완료 플랫폼 배포의 리비전을 확인합니다. 공식 차트는 차트 버전과 values 브랜치 커밋을 함께 확인합니다. 동기화 대기는 기본 30분이며 이번 배포나 미완료 동기화 대상인 Langfuse만 남으면 최대 50분입니다. 최초 설치에서는 업무 서비스 배포 후 15개 상태와 플랫폼 10개 리비전을 확인합니다.
웹을 배포할 때만 [release-check](../../eks/docs/continuous-deployment.md#웹-빌드-전-상태-및-배포-리비전-검증)가 플랫폼 10개와 업무·평가 5개를 병렬 조회합니다. `Progressing`이면 15초마다 최대 30분까지 다시 조회하며 같은 회차에 모두 `Healthy`여야 통과합니다. [Cluster Autoscaler](../../eks/docs/continuous-deployment.md#cluster-autoscaler-경고)는 미등록 시 건너뛰며 비정상 상태나 조회 실패는 경고만 표시합니다.
웹 빌드 후에는 [최종 검사](../../eks/docs/continuous-deployment.md#웹-빌드-후-최종-상태-확인과-도메인-전환)에서 Prefect Server와 Langfuse를 포함한 플랫폼 10개와 Core·Catalog·AI·Ops·평가 실행기를 한 번씩 병렬 조회합니다. 15개 모두 `Healthy`일 때만 웹을 전환합니다. 이때는 `Progressing`도 기다리지 않고 전환을 차단합니다.

필요하면 아래 명령으로 클러스터에 연결하지 않고 두 배포 결과를 확인할 수 있습니다. 저장소 루트에서 실행합니다.

```bash
kubectl kustomize infrastructure/gitops/applications/overlays/eks/api-gateway
chart=infrastructure/gitops/charts/govbiz-mysql
helm template govbiz-data-core-mysql "$chart" -n govbiz-msa -f "$chart/environments/eks/core-mysql/values.yaml"
```

공식 차트의 `sources`는 Helm 저장소와 Git values를 함께 지정합니다. CI에서 같은 버전의 보관된 차트를 렌더링합니다. 실제 동기화는 Argo CD가 등록된 Application을 따라 수행합니다.

## 데이터 서비스의 차트 구성

| 차트 | Application별 프로필 | 배포 범위 |
|---|---|---|
| [govbiz-mysql](../charts/govbiz-mysql/) | `core-mysql`, `catalog-mysql`, `ops-mysql` | 공통 템플릿을 재사용하고 DB별 설정과 PVC를 분리 |
| [govbiz-redis](../charts/govbiz-redis/) | `redis` | 업무용 Redis |
| [govbiz-elasticsearch](../charts/govbiz-elasticsearch/) | `elasticsearch` | 검색용 Elasticsearch |
| [govbiz-rabbitmq](../charts/govbiz-rabbitmq/) | `rabbitmq` | 설치된 RabbitMQ |

각 Application은 StatefulSet 하나와 Service 하나를 관리합니다.
환경별 `values.yaml`에 이미지 저장소와 digest, 리소스, 노드 배치, Secret 참조와 PVC 이름을 지정합니다.
CI는 렌더링된 PVC 이름이 각 DB의 프로필 이름과 일치하는지 확인합니다. EKS 초기 설치는 같은 이름으로 PVC를 준비합니다.
로컬 kind 개발과 통합 테스트에는 각 실행 환경에 맞는 볼륨 설정을 사용합니다.

## 공식 차트와 기존 운영 설정

Qdrant·Prefect Server·Langfuse는 공식 Helm 저장소의 고정 버전과 Git의 환경별 values를 함께 참조합니다.
[Helm 검증 모듈](../scripts/helm/official_charts.py)은 패키지와 잠금 파일을 대조하고 렌더링 결과를 검사합니다.
이미 등록된 애플리케이션은 기존 설정과 PVC 연결을 유지합니다. 신규 설치 도구는 기존 리소스를 인수하지 않습니다.

## 어떤 변경이 자동으로 반영되는가

[운영](../../../.github/workflows/eks-release.yml)의 `platform-publish`와 [로컬](../../../.github/workflows/local-release.yml)의 `platform`은 각 환경의 배포 조건과 최신 커밋의 필수 CI 결과를 확인합니다.
[태그 발행기](../scripts/release/platform_release.py)는 대상별로 직전 태그와 입력을 비교하고 발행 직전에 CI를 다시 확인합니다.
EKS 일반·플랫폼 단독 배포에서 자동 복구 가능한 Helm 변경은 [배포 계획](../../eks/docs/continuous-deployment.md#helm-설정의-조건부-자동-롤백)으로 전달합니다. `platform-rollout`은 변경 대상을 다시 선정하지 않고 계획의 기준 리비전과 실제 Git·Argo CD 상태를 확인합니다.
처음에는 모든 프로필의 기준 태그를 발행합니다. 클러스터에는 등록된 Application만 반영됩니다.

| 변경 | 새 태그를 추적하는 대상 |
|---|---|
| [Gateway Base](../applications/base/api-gateway/)와 [EKS Overlay](../applications/overlays/eks/api-gateway/) | EKS의 `govbiz-api-gateway` |
| `charts/<차트>/environments/<환경>/<프로필>/values.yaml` | 해당 환경의 해당 프로필만 갱신 |
| `official-charts/{qdrant,prefect}/eks/pdb/` | 해당 제품의 EKS values 브랜치와 태그만 갱신 |
| 자체 차트 루트 `values.yaml` | 차트를 공유하는 모든 프로필 |
| `official-charts/<제품>/<환경>/values.yaml` | 해당 제품의 해당 환경만 갱신 |
| 공식 차트 버전 변경 | 새 버전 전용 브랜치 발행 후 전환 재검토 |
| `govbiz-mysql` 템플릿·스키마 | Core·Catalog·Ops MySQL 세 대상 |
| Redis·Elasticsearch·RabbitMQ 전용 템플릿·스키마 | 해당 제품만 갱신 |
| `kind/`·업무 코드·평가 실행기 코드·안내 문서만 변경 | 위 대상의 태그 유지 |

Gateway는 `govbiz-platform-eks/api-gateway/`, 위 데이터 서비스는 `govbiz-data-<환경>/<프로필>/`에서 `>=1.0.0 <2.0.0` 태그를 추적합니다.
Qdrant·Prefect Server·Langfuse와 [EKS 전용 Cluster Autoscaler](../../eks/docs/autoscaling.md#cluster-autoscaler-설치)는 `deploy/values/<환경>/<제품>/<차트 버전>` 브랜치를 추적합니다.
배포 작업은 검증한 Git 트리를 사용해 해당 브랜치와 이력 태그 `govbiz-values-<환경>/<제품>/v1.<실행 ID>.<번호>`를 한 번에 발행합니다.
일반 EKS 배포에서 CPU·메모리, 노드 선택, 일부 헬스체크 설정만 변경된 대상은 [조건부 자동 복구](../../eks/docs/continuous-deployment.md#helm-설정의-조건부-자동-롤백)를 적용합니다. 자체 차트는 이전 커밋을 새 태그로 가리키고 공식 차트는 이전 설정을 담은 새 커밋으로 values 브랜치와 태그를 함께 갱신합니다. 기존 태그나 브랜치 이력은 덮어쓰지 않습니다. 같은 버전의 values 변경은 등록된 Application에 자동 반영됩니다.
새 차트 버전을 발행해도 기존 Application은 검토 후 변경할 때까지 기존 버전과 브랜치를 유지합니다.

GitHub에서 위 브랜치와 태그의 쓰기 권한을 배포 작업으로 한정하고 강제 푸시와 태그 수정·삭제를 제한합니다.
태그 발행 결과와 각 Application의 `Synced/Healthy` 상태는 따로 확인합니다.

## 공식 차트 신규 설치

[EKS 최초 설치](../../eks/docs/bootstrap.md)는 `bootstrap.py`가 발행 태그와 values 브랜치, 리소스 충돌을 확인한 뒤 플랫폼을 일괄 등록합니다.
로컬 kind 초기 설치는 Qdrant가 없을 때 공식 차트를 렌더링해 직접 생성합니다. 이미 설치한 Qdrant를 Argo CD에 다시 등록하지 않습니다.
[로컬 업무 서비스](local-auto-sync.md)와 [독립 평가 환경](evaluation-kubernetes.md)은 각각 전용 등록 절차를 사용합니다.

| 제품 | 설치 조건 | 설치 후 |
|---|---|---|
| Qdrant | `govbiz-msa`에서 StatefulSet이 `qdrant-storage-qdrant-0` 볼륨을 새로 생성할 수 있어야 함 | 빈 10Gi 데이터 볼륨에서 시작하며 검색용 공고 재색인 필요 |
| Prefect Server | `govbiz-evaluation`에 `prefect-sqlite` PVC가 없어야 함 | 1Gi SQLite 볼륨으로 시작. 실행기 재등록과 기존 정기 일정 재설정 필요 |
| Langfuse EKS | `govbiz-observability`의 Secret 2개와 postgres·redis·clickhouse·minio PVC | Argo CD가 저장소와 정책을 관리하고 버킷 생성 후 Web·Worker 배포 |
| Langfuse 로컬 | 기존 PostgreSQL·Redis·ClickHouse·MinIO와 Secret 2개 | 기존 서비스에 Web·Worker 연결 |

EKS는 `govbiz-ebs-gp3`, 로컬은 기본 StorageClass를 사용합니다. [Langfuse EKS 설정](../official-charts/langfuse/eks/values.yaml)은 저장소에 필요한 NetworkPolicy를 포함합니다. 기존에 같은 이름의 저장소나 정책이 있으면 신규 설치를 중단합니다. 로컬은 통신 정책과 MinIO 버킷을 미리 준비합니다.
Langfuse의 접근 URL은 환경별 `langfuse.nextauth.url`로 지정합니다. 기본값은 `http://localhost:13000`입니다.
새 차트는 DB 마이그레이션을 실행할 수 있으므로 새 설치 전용 저장소를 준비합니다.
EKS에서는 PVC 이름과 Sync Wave 순서를 확인하고, 로컬에서는 기존 Service와 포트를 확인합니다. 두 환경 모두 Secret 이름을 확인합니다. Secret 본문은 내보내지 않습니다.

## Application 최초 등록

로컬에서 추가로 필요한 미설치 제품만 [제품별 디렉터리](../argocd/applications/local/platform/)에서 확인합니다.
저장소 루트에서 CI를 통과한 커밋을 기준으로 다음과 같이 검토합니다. 아래 예시는 Prefect가 없는 로컬 환경에만 해당합니다.

```sh
registration=infrastructure/gitops/argocd/applications/local/platform/prefect
kubectl kustomize "$registration"
kubectl --context "${context:?로컬 kind 컨텍스트 지정 필요}" -n govbiz-gitops create --dry-run=server -k "$registration"
```

서버 사전 검사는 AppProject와 Application에만 적용됩니다. 차트가 생성할 워크로드와 PVC 충돌은 검사하지 않습니다.
등록 전에 대상 네임스페이스가 활성 상태인지, 기존 앱·워크로드·PVC와 이름이 겹치지 않는지, 위 표의 설치 조건을 충족하는지 직접 확인합니다.
Git 저장소와 권한을 검토하고 제품의 values 브랜치와 최신 발행 태그가 같은 커밋을 가리키는지도 확인합니다.
모든 조건을 충족한 경우에만 같은 컨텍스트에서 `kubectl --context "$context" -n govbiz-gitops create -k "$registration"`을 실행합니다. 등록 직후 자동 동기화가 시작됩니다.

이미 등록한 Application은 Git에서 해당 배포 설정을 변경합니다. 생성 도구는 기존 Application을 수정하는 패치를 만들지 않습니다.

## 운영 중 변경

- 공식 차트를 갱신할 때는 공식 저장소 인덱스와 패키지의 SHA-256 및 버전을 대조하고 해당 제품의 `.tgz`와
  `chart.lock.yaml`을 함께 교체합니다. 새 버전에 적용할 환경별 values를 검토하고 검증 후 두 source를 함께 변경합니다.
- `automated.enabled=true`로 새 배포 입력을 자동 반영합니다. `prune=false`, `selfHeal=false`를 유지합니다.
  이전 Gateway ConfigMap 등 불필요해진 리소스는 사용 여부를 확인한 뒤 따로 정리합니다.
  다른 Application이 추적 중인 리소스는 `FailOnSharedResource=true`로 보호합니다.
- EKS의 API Gateway, MySQL 3개, Redis, Elasticsearch, RabbitMQ, Qdrant, Prefect, Langfuse와 설치된 Cluster Autoscaler는 동기화 실패 시 Argo CD가 최대 5회 추가 시도합니다. 첫 시도를 포함하면 최대 6회이며 간격은 30초, 1분, 2분, 4분, 5분입니다. 로컬 정책은 유지합니다.
- Langfuse의 Sync 훅은 이전 Job을 정리한 뒤 `mc mb --ignore-existing local/langfuse`로 버킷이 없을 때만 생성합니다. 기존 객체나 PVC를 지우지 않습니다. Job 내부의 Pod 재시도 한도(`backoffLimit: 5`)는 Argo CD 재시도와 별개입니다. CI는 EKS 차트 10개의 Job 목록과 버킷 생성 명령, 자격 증명 참조, 실행 제한을 검사합니다.
- 최초 등록에는 Git의 Application 설정이 적용됩니다. 이미 등록된 Application은 배포 태그만 바꿔도 재시도 정책이 갱신되지 않으므로 해당 Application의 소유권을 확인하고 `spec.syncPolicy.retry`를 별도로 반영합니다.
- 자체 차트는 `charts/<차트>/environments/<환경>/<프로필>/values.yaml`에서 이미지를 변경합니다.
  `image.repository`에는 태그나 digest가 없는 저장소 주소를, `image.digest`에는 `sha256:`과 소문자 16진수 64자리를 입력합니다.
  버전만 변경할 때는 digest만 갱신합니다. 로컬 전용 Elasticsearch 이미지는 대상 노드에 같은 이름과 digest로 준비합니다.
  EKS에서는 레지스트리 접근 권한과 `analysis-nori` 플러그인을 확인합니다.
- 공식 차트의 이미지 설정은 각 제품의 환경별 `values.yaml`에서 관리합니다.
- 변경 전 DB 버전 호환성과 복원 방법을 검토하고, 동기화 후 Ready 상태·기존 데이터·PVC/PV 연결과 통신을 확인합니다.
  문제가 있으면 이전 설정을 복구하는 커밋으로 새 태그를 발행합니다. 데이터 복원은 별도로 진행합니다.
