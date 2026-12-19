# API Gateway·DB·외부 서비스의 Argo CD 자동 동기화

[EKS](../argocd/applications/eks/)와 [로컬](../argocd/applications/local/) 배포 선언을 [AppProject](../argocd/projects/)와 함께 검증합니다.
제품별 AppProject는 [EKS](../argocd/projects/eks/)와 [로컬](../argocd/projects/local/)로 분리합니다. EKS에서만 MySQL 3개, Redis, Elasticsearch, RabbitMQ, Qdrant, Prefect가 각각 PDB 하나를 관리합니다. [기존 설치 전환 순서](../../eks/docs/autoscaling.md#기존-설치의-pdb-관리-주체-변경)를 먼저 확인하세요.

CI는 DB 차트 경로·values 파일·태그 규칙, 공식 차트의 버전·저장소·values 브랜치, Gateway 경로를 검증합니다.
[EKS 초기 설치](../../eks/docs/bootstrap.md)는 [단계별 등록 절차](../argocd/README.md#등록-절차)에 따라 빈 단계는 Git 경로에서 `kubectl create -k`로 등록하고, 일부만 등록된 단계에서는 빠진 항목만 개별 생성합니다.
등록 전에는 설치할 커밋의 배포 입력이 최신 발행 태그와 일치하는지, 공식 차트별 원격 values 브랜치가 해당 태그와 같은 커밋을 가리키는지 확인합니다.
Gateway는 [EKS 전용 선언](../argocd/applications/eks/gateway/govbiz-api-gateway.yaml)을 사용합니다. 복제 수는 HPA가 관리합니다.
Base만 변경해도 Gateway 태그를 발행합니다.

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

[운영](../../../.github/workflows/eks-release.yml)과 [로컬](../../../.github/workflows/local-release.yml)의
`platform` 작업은 각 환경의 배포 조건과 최신 커밋의 필수 CI 결과를 확인합니다.
[태그 발행기](../scripts/release/platform_release.py)는 대상별로 직전 태그와 입력을 비교하고 발행 직전에 CI를 다시 확인합니다.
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
`platform` 작업은 검증한 소스 커밋에 해당 브랜치와 이력 태그 `govbiz-values-<환경>/<제품>/v1.<실행 ID>.<시도 번호>`를
한 번에 발행합니다. 같은 버전의 values 변경은 등록된 Application에 자동 반영됩니다.
새 차트 버전을 발행해도 기존 Application은 검토 후 변경할 때까지 기존 버전과 브랜치를 유지합니다.

GitHub에서 위 브랜치와 태그의 쓰기 권한을 배포 작업으로 한정하고 강제 푸시와 태그 수정·삭제를 제한합니다.
태그 발행 결과와 각 Application의 `Synced/Healthy` 상태는 따로 확인합니다.

## 공식 차트 신규 설치

`--fresh`는 선택한 제품의 AppProject와 Application만 서버에서 사전 검사합니다. 기존 설치의 데이터와 설정을 복사하지 않습니다.
등록할 이름과 충돌하는 Application·AppProject·워크로드·PVC가 있으면 중단합니다.
저장소 루트에서 승인한 클러스터의 리소스 목록을 준비합니다. 입력과 출력은 Git에 추가하지 않습니다.
이 도구는 kubectl의 내장 Kustomize로 등록 YAML을 구성하고 Secret 이름과 입력한 리소스 목록을 읽습니다. 클러스터를 변경하지 않으며 Helm CLI가 필요하지 않습니다.
CI가 통과한 커밋을 체크아웃하고 로컬 YAML을 변경하지 않은 상태에서 실행합니다. CI는 차트가 생성하는 리소스 이름과 권한, Qdrant의 자동 생성 PVC 이름을 확인합니다.
설치 도구는 이 이름을 실제 목록과 대조합니다. Langfuse는 EKS의 저장소 PVC 상태 또는 로컬의 기존 서비스 포트와 필수 Secret 이름도 확인합니다.
검사는 제공한 목록을 기준으로 하므로 등록 직전 새 목록으로 다시 확인합니다.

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

```sh
set -e
umask 077
dir="$(mktemp -d)"
git fetch origin --tags 'refs/heads/deploy/values/*:refs/remotes/origin/deploy/values/*'
environment=eks
context=$(kubectl config current-context)
echo "$context"  # 선택한 환경의 컨텍스트인지 확인합니다.
profile=qdrant
case "$profile" in
  qdrant) ns=govbiz-msa ;;
  prefect) ns=govbiz-evaluation ;;
  langfuse) ns=govbiz-observability ;;
  *) exit 1 ;;
esac
kubectl --context "$context" get namespace "$ns" -o json > "$dir/namespace.json"
kubectl --context "$context" -n "$ns" get deployment,statefulset,service,serviceaccount,configmap,pvc,networkpolicy,job,pdb -o json > "$dir/resources.json"
kubectl --context "$context" -n argocd get applications.argoproj.io,appprojects.argoproj.io -o json > "$dir/argo.json"
set --
if [ "$profile" = langfuse ]; then
  kubectl --context "$context" -n "$ns" get secrets -o name > "$dir/names.txt"
  set -- --secret-names "$dir/names.txt"
fi
registration=$(python3 -B infrastructure/gitops/scripts/argocd/registration_checks.py --environment "$environment" \
  --context "$context" --fresh --profile "$profile" --revision "$(git rev-parse HEAD)" \
  --inventory "$dir/namespace.json" "$dir/resources.json" "$dir/argo.json" \
  "$@" --print-path)
```

검증이 통과하면 `registration`은 Git의 `argocd/applications/<환경>/platform/<제품>`을 가리킵니다. 위 명령은 서버 측 사전 검사까지만 진행합니다. 권한 범위와 두 소스를 검토하고 승인한 신규 설치에만
`kubectl --context "$context" -n argocd create -k "$registration"`을 사용합니다. Application 등록 후에는 자동 동기화가 시작됩니다.

## Application 최초 등록

신규 등록은 `--print-path`가 반환한 Git 디렉터리를 사용합니다. 도구는 `kubectl create --dry-run=server -k` 결과로 대상과 저장소를 확인하고 배포 브랜치와 태그를 검증합니다. 설정을 검토할 때는 `kubectl kustomize "$registration"`을 사용합니다.
등록 전에 AppProject의 네임스페이스와 리소스 권한, Application의 저장소와 대상 버전, 환경별 설정의 PVC 이름을 확인합니다.
등록 직후 Argo CD가 자동으로 동기화할 수 있습니다.

이미 등록한 Application은 Git에서 해당 배포 설정을 변경합니다. 생성 도구는 기존 Application을 수정하는 패치를 만들지 않습니다.

## 운영 중 변경

- 공식 차트를 갱신할 때는 공식 저장소 인덱스와 패키지의 SHA-256 및 버전을 대조하고 해당 제품의 `.tgz`와
  `chart.lock.yaml`을 함께 교체합니다. 새 버전에 적용할 환경별 values를 검토하고 검증 후 두 source를 함께 변경합니다.
- `automated.enabled=true`로 새 배포 입력을 자동 반영합니다. `prune=false`, `selfHeal=false`,
  `retry.limit=0`을 유지합니다. 이전 Gateway ConfigMap 등 불필요해진 리소스는 사용 여부를 확인한 뒤 따로 정리합니다.
  다른 Application이 추적 중인 리소스는 `FailOnSharedResource=true`로 보호합니다.
- 자체 차트는 `charts/<차트>/environments/<환경>/<프로필>/values.yaml`에서 이미지를 변경합니다.
  `image.repository`에는 태그나 digest가 없는 저장소 주소를, `image.digest`에는 `sha256:`과 소문자 16진수 64자리를 입력합니다.
  버전만 변경할 때는 digest만 갱신합니다. 로컬 전용 Elasticsearch 이미지는 대상 노드에 같은 이름과 digest로 준비합니다.
  EKS에서는 레지스트리 접근 권한과 `analysis-nori` 플러그인을 확인합니다.
- 공식 차트의 이미지 설정은 각 제품의 환경별 `values.yaml`에서 관리합니다.
- 변경 전 DB 버전 호환성과 복원 방법을 검토하고, 동기화 후 Ready 상태·기존 데이터·PVC/PV 연결과 통신을 확인합니다.
  문제가 있으면 이전 설정을 복구하는 커밋으로 새 태그를 발행합니다. 데이터 복원은 별도로 진행합니다.
