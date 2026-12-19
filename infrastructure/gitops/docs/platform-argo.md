# API Gateway·DB·외부 서비스의 Argo CD 자동 동기화

[EKS](../argocd/applications/eks/)와 [로컬](../argocd/applications/local/) 배포 선언을 [AppProject](../argocd/projects/)와 함께 검증합니다.
MySQL 3개, Redis, Elasticsearch, RabbitMQ, Qdrant, Prefect는 [공통 AppProject](../argocd/projects/common/)를 참조합니다. Langfuse는 네임스페이스 안에서 관리하는 리소스가 달라 EKS와 로컬의 권한을 따로 관리합니다.

[앱 자동 배포](../README.md#argo-cd-배포-단위)와 별도로 기존 리소스를 관리합니다. [생성 도구](../scripts/argocd/platform_argo.py)는
내보낸 JSON과 로컬 Git 커밋·태그를 읽습니다. 클러스터에 접속하거나 리소스를 적용하지 않습니다.
검토한 커밋에서 자체 차트의 `values.schema.json`에 선언된 프로필, 환경별 `values.yaml`의 이미지 설정과 [외부 제품의 인계 대상](../official-charts/profiles.yaml)을 읽습니다.
EKS는 기존 운영 저장소에서, 로컬은 해당 클러스터의 승인된 포크에서 생성합니다. `repoURL`은 체크아웃의 `origin`입니다.

| 프로필 | Application 이름 | 범위 |
|---|---|---|
| `core-mysql`, `catalog-mysql`, `ops-mysql` | `govbiz-data-<프로필>` | 각 MySQL의 StatefulSet·Service |
| `qdrant` | `govbiz-data-qdrant` | 기존 단일 노드 StatefulSet·Service와 데이터 PVC 참조 |
| `redis`, `elasticsearch`, `rabbitmq` | `govbiz-data-<프로필>` | 저장소별 StatefulSet·Service. RabbitMQ는 설치한 경우만 포함 |
| `prefect` | `govbiz-evaluation-prefect` | Prefect 서버·Service·NetworkPolicy와 SQLite PVC 참조 |
| `langfuse` | `govbiz-observability` | Langfuse 웹·worker, PostgreSQL·ClickHouse·Redis·MinIO, 기존 네트워크 정책·ClickHouse 메모리 설정 |
| `--gateway` | `govbiz-api-gateway` | 기존 EKS API Gateway·Ingress·ConfigMap·Service·HPA·NetworkPolicy |

## 기존 데이터 서비스의 차트 구성

| 차트 | Application별 프로필 | 배포 범위 |
|---|---|---|
| [govbiz-mysql](../charts/govbiz-mysql/) | `core-mysql`, `catalog-mysql`, `ops-mysql` | 공통 템플릿을 재사용하고 DB별 설정과 PVC를 분리 |
| [govbiz-redis](../charts/govbiz-redis/) | `redis` | 업무용 Redis |
| [govbiz-elasticsearch](../charts/govbiz-elasticsearch/) | `elasticsearch` | 검색용 Elasticsearch |
| [govbiz-rabbitmq](../charts/govbiz-rabbitmq/) | `rabbitmq` | 설치된 RabbitMQ |

각 Application은 StatefulSet 하나와 Service 하나만 관리합니다. 기존 설치에서 추출한 리소스와 Helm 렌더링 결과가 일치해야 인계할 수 있습니다.
기존 PVC는 Bound 상태와 단독 사용 여부를 확인합니다. Secret과 PVC는 새로 만들거나 삭제하지 않습니다.
각 차트의 `environments/<eks|local>/<프로필>/values.yaml`에서 실행 인자, 환경변수, Secret 이름과 키,
CPU·메모리, 노드 배치 및 기존 PVC 이름을 관리합니다. Secret 값은 Git에 저장하지 않습니다.
MySQL은 세 프로필이 공통 템플릿을 사용합니다. EKS는 EBS 볼륨의 하위 디렉터리에서 MySQL을 실행합니다.
로컬은 기존 데이터 경로를 사용합니다.

EKS 최초 설치와 로컬 환경 모두 각 Application의 `helm.valueFiles`에 해당 파일을 지정합니다.
`statefulset.yaml`은 `image.repository`와 `image.digest`를 `@`로 연결합니다. 설치 스크립트가 준비한 PVC 이름과 렌더링된 참조가
다르면 설치를 중단합니다. 로컬 임시 볼륨·복원 PVC 연결 처리와 Langfuse 전용 Redis는 이 전환 범위에 포함되지 않습니다.

## 공식 차트와 기존 운영 설정

[Argo CD Multiple Sources](https://argo-cd.readthedocs.io/en/release-3.5/user-guide/multiple_sources/)를 사용합니다.
첫 번째 source는 공식 저장소의 고정 버전 차트이고, 두 번째는 `ref: values`로 지정한 Git 저장소입니다.
`$values/infrastructure/gitops/official-charts/<제품>/<환경>/values.yaml` 한 파일만 전달합니다.
기존 설정을 자동으로 덮어쓰거나 차트 템플릿을 수정하지 않습니다.

| 제품 | 고정 차트 버전 | 기존 GovBiz 설치 예시에서 전환을 차단하는 차이 |
|---|---|---|
| [Qdrant](https://github.com/qdrant/qdrant-helm) | [1.17.1](../official-charts/qdrant/chart.lock.yaml) | StatefulSet의 `volumeClaimTemplates`가 기존 데이터 PVC 직접 연결과 다름 |
| [Prefect Server](https://github.com/PrefectHQ/prefect-helm) | [2026.9.14141910](../official-charts/prefect/chart.lock.yaml) | SQLite PVC 이름이 `prefect-sqlite`로 고정되고 기존 NetworkPolicy가 렌더링되지 않음 |
| [Langfuse](https://langfuse.com/self-hosting/deployment/kubernetes-helm) | [2.1.3](../official-charts/langfuse/chart.lock.yaml) | 기존 설치와 Secret, Worker Service 및 네트워크 정책의 관리 범위가 다름 |

Langfuse 공식 설치 가이드가 안내하는 [커뮤니티 관리 차트](https://github.com/langfuse/langfuse-k8s)를 사용합니다.
[제품별 원본 패키지](../official-charts/)는 로컬 및 CI에서 SHA-256과 버전을 검증하고 렌더링하는 용도입니다.
Argo CD는 배포 시 외부 저장소에서 고정 버전을 직접 가져옵니다. 오프라인 검증은 원격 패키지의 불변성을 보장하지 않습니다.

**기존 데이터를 인계하는 방식은 현재 세 제품의 설치 예시에서 모두 차단됩니다.** 데이터를 이전할 필요가 없으면 아래 신규 설치 절차를 사용합니다.
실제 인벤토리와 렌더링 결과가 일치해야 전환 파일을 생성합니다. 다른 제품은 `--profile`로 따로 검증할 수 있습니다.

## 어떤 변경이 자동으로 반영되는가

[운영](../../../.github/workflows/eks-release.yml)과 [로컬](../../../.github/workflows/local-release.yml)의
`platform` 작업은 각 환경의 배포 조건과 최신 커밋의 필수 CI 결과를 확인합니다.
[태그 발행기](../scripts/release/platform_release.py)는 대상별로 직전 태그와 입력을 비교하고 발행 직전에 CI를 다시 확인합니다.
처음에는 모든 프로필의 기준 태그를 발행합니다. 클러스터에는 등록된 Application만 반영됩니다.

| 변경 | 새 태그를 추적하는 대상 |
|---|---|
| `infrastructure/eks/api-gateway/`의 Kustomize 설정·프록시 파일 | EKS의 `govbiz-api-gateway` |
| `charts/<차트>/environments/<환경>/<프로필>/values.yaml` | 해당 환경의 해당 프로필만 갱신 |
| 자체 차트 루트 `values.yaml` | 차트를 공유하는 모든 프로필 |
| `official-charts/<제품>/<환경>/values.yaml` | 해당 제품의 해당 환경만 갱신 |
| 공식 차트 버전 변경 | 새 버전 전용 브랜치 발행 후 전환 재검토 |
| `govbiz-mysql` 템플릿·스키마 | Core·Catalog·Ops MySQL 세 대상 |
| Redis·Elasticsearch·RabbitMQ 전용 템플릿·스키마 | 해당 제품만 갱신 |
| `kind/`·업무 코드·평가 실행기 코드·안내 문서만 변경 | 위 대상의 태그 유지 |

Gateway는 `govbiz-platform-eks/api-gateway/`, 위 데이터 서비스는 `govbiz-data-<환경>/<프로필>/`에서 `>=1.0.0 <2.0.0` 태그를 추적합니다.
Qdrant·Prefect Server·Langfuse는 `deploy/values/<환경>/<제품>/<차트 버전>` 브랜치를 추적합니다.
`platform` 작업은 검증한 소스 커밋에 해당 브랜치와 이력 태그 `govbiz-values-<환경>/<제품>/v1.<실행 ID>.<시도 번호>`를
한 번에 발행합니다. 기존 `release/official/` 경로를 읽던 세 제품의 태그는 갱신하지 않습니다.
같은 버전의 values 변경은 전환된 Application에 자동 반영됩니다. 기존 설치와의 비교는 최초 전환 시에 수행합니다.
새 차트 버전을 발행해도 기존 Application은 검토 후 변경할 때까지 기존 버전과 브랜치를 유지합니다.

GitHub에서 위 브랜치와 태그의 쓰기 권한을 배포 작업으로 한정하고 강제 푸시와 태그 수정·삭제를 제한합니다.
태그 발행 결과와 각 Application의 `Synced/Healthy` 상태는 따로 확인합니다.

## 인계 전에 확인할 사항

- 데이터 백업과 복원 경로를 확인합니다. 변경 작업을 멈추고 현재 리소스·이전 Application·PVC와 PV의 연결을 기록합니다.
  각 클러스터의 kubeconfig와 namespace를 확인하고, Argo CD의 annotation 기반 리소스 추적 설정을 확인합니다.
  같은 오브젝트에 기존 Helm release, 다른 Argo Application 또는 제어기가 남아 있으면 먼저 관리권을 검토합니다.
  기존 Argo Application에서 이전할 때는 리소스를 유지하는 방식으로 관리권을 넘깁니다.
- 아래 명령은 저장소 루트와 승인된 대상 context에서 실행합니다. `python3`, PyYAML, Helm 4.3.0과 Gateway 검사용
  `kubectl`이 필요합니다. 작업 중인 파일은 렌더링에 쓰이지 않습니다. 운영은 `EKS_RELEASE_ENABLED`,
  개인 포크의 로컬 환경은 `MSA_RELEASE_ENABLED`와 `LOCAL_ARGO_RELEASE_ENABLED`가 켜져 있어야 태그가 발행됩니다.
  전환 중에는 새 배포 입력 변경을 멈추고, 승인된 저장소의 최신 태그가 모두 있는 깨끗한 체크아웃을 사용합니다.
  선택한 대상별로 `--revision`과 최신 태그의 배포 입력이 일치해야 파일을 생성합니다.
- 내보낸 파일에는 내부 주소와 환경 설정이 포함될 수 있습니다. Secret을 내보내지 않습니다.
  평문 자격 증명이 없고 필요한 값이 Secret 참조인지 검토합니다. 입력·출력은 Git·로그·CI 산출물에 넣지 않습니다.

## 공식 차트 신규 설치

`--fresh`는 한 제품씩 새 AppProject와 Application을 만듭니다. 기존 설치의 데이터와 설정을 복사하지 않습니다.
기존 Application과 AppProject, 새 차트와 이름이 겹치는 워크로드·Service·PVC 등은 먼저 별도로 정리해야 합니다.
기존 관리자가 리소스를 다시 만들지 않는지 확인합니다. 도구는 삭제·강제 교체·클러스터 변경을 수행하지 않습니다.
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
profile=qdrant
case "$profile" in
  qdrant) ns=govbiz-msa ;;
  prefect) ns=govbiz-evaluation ;;
  langfuse) ns=govbiz-observability ;;
  *) exit 1 ;;
esac
kubectl get namespace "$ns" -o json > "$dir/namespace.json"
kubectl -n "$ns" get deployment,statefulset,service,serviceaccount,configmap,pvc,networkpolicy,job -o json > "$dir/resources.json"
kubectl -n argocd get applications.argoproj.io,appprojects.argoproj.io -o json > "$dir/argo.json"
set --
if [ "$profile" = langfuse ]; then
  kubectl -n "$ns" get secrets -o name > "$dir/names.txt"
  set -- --secret-names "$dir/names.txt"
fi
python3 -B infrastructure/gitops/scripts/argocd/platform_argo.py --environment "$environment" \
  --fresh --profile "$profile" --revision "$(git rev-parse HEAD)" \
  --inventory "$dir/namespace.json" "$dir/resources.json" "$dir/argo.json" \
  "$@" --output "$dir/$profile.yaml"
kubectl create --dry-run=server -f "$dir/$profile.yaml"
```

위 명령은 파일 생성과 서버 측 검토까지만 진행합니다. 권한 범위와 두 소스를 검토하고 승인한 신규 설치에만
`kubectl create -f "$dir/$profile.yaml"`을 사용합니다. Application 등록 후에는 자동 동기화가 시작됩니다.

## 기존 Helm Application 인계

```sh
umask 077
dir="$(mktemp -d)"
git fetch origin --tags 'refs/heads/deploy/values/*:refs/remotes/origin/deploy/values/*'
environment=eks  # 개인 포크의 로컬 클러스터는 local
revision="$(git rev-parse HEAD)"
kubectl -n govbiz-msa get deployment,statefulset,service,pvc -o json > "$dir/stores.json"
kubectl -n govbiz-evaluation get deployment,statefulset,service,networkpolicy,pvc -o json > "$dir/evaluation.json"
kubectl -n govbiz-observability get deployment,statefulset,service,networkpolicy,pvc -o json > "$dir/observability.json"
kubectl -n govbiz-observability get configmap clickhouse-memory -o json > "$dir/clickhouse.json"
python3 -B infrastructure/gitops/scripts/argocd/platform_argo.py --environment "$environment" \
  --revision "$revision" \
  --inventory "$dir/stores.json" "$dir/evaluation.json" "$dir/observability.json" "$dir/clickhouse.json" \
  --output "$dir/platform.yaml"
```

한 저장소만 인계할 때는 `--profile core-mysql --inventory "$dir/stores.json"`처럼 범위를 좁힙니다.
여러 `--profile`을 지정할 수 있습니다. 기본값은 RabbitMQ를 제외한 모든 프로필을 요구하고,
RabbitMQ가 발견되면 이 저장소도 검증합니다.

전환 도구는 `govbiz-msa`에서 프로필과 이름이 같은 Service와 StatefulSet을 찾아 현재 이미지 주소와 digest를 읽고 Git에 있는 환경별 values로 차트를 렌더링합니다.
기존 PVC 이름이나 Secret 참조 등이 다르면 해당 환경의 파일과 설치 내역을 대조한 뒤 변경이 필요한 설정을 Git에서 검토합니다.
실제 PVC와 Secret을 변경하지 않습니다.
Helm 렌더링과 입력을 대조할 때 Kubernetes의 상태·리소스 버전·기존 관리 도구의 기록은 제외합니다.
리소스가 없거나 렌더링 결과가 다르면 파일 생성을 중단합니다. 기존 데이터 서비스의 경우 API 서버가 추가한 기본값도 `spec`에 남아 있으면 차이로 감지할 수 있습니다.

저장소와 Prefect의 각 데이터 볼륨은 같은 namespace의 기존 `Bound` PVC를 직접 참조해야 합니다.
일치하는 마운트와 연결된 PV 이름이 필요합니다. 다른 writer와 PV가 겹치거나 PVC가 삭제 중이거나
`volumeClaimTemplates`·삭제 정책을 사용하면 중단합니다. 해당 검사는 제공된 목록 안에서만 수행합니다.
PVC의 실제 데이터, 백업, 노드 접근성과 실행 중인 외부 writer는 별도 확인합니다.
평가 실행기의 결과 PVC는 앱 Application이 참조합니다. 기존 설치 인계 모드에서는 PVC·PV·Secret을 생성하거나 관리하지 않습니다.

## EKS Gateway의 Kustomize Application 생성

기존 [Gateway 구성](../../eks/api-gateway/)은 앱 태그와 독립적으로 관리합니다. 위와 같은 커밋을 체크아웃하고
기존 클러스터의 배포·Ingress·설정이 일치할 때만 다음 명령을 사용합니다.

```sh
kubectl -n govbiz-msa get -k infrastructure/eks/api-gateway -o json > "$dir/gateway.json"
python3 -B infrastructure/gitops/scripts/argocd/platform_argo.py --environment eks --gateway \
  --revision "$revision" --inventory "$dir/gateway.json" --output "$dir/gateway.yaml"
```

기존 Ingress가 없으면 인계하지 않습니다. Gateway의 replica 수는 HPA가 관리하므로 Argo CD에서
`/spec/replicas`를 비교·동기화 대상에서 제외합니다. 실제 Ingress 변경은 AWS 리소스와 비용에 영향을 줄 수 있습니다.

## 최초 등록과 기존 Application 전환

신규 등록 시 `0600`으로 생성된 비공개 파일에서 AppProject의 namespace·리소스 권한과
Application의 저장소·태그·워크로드 설정·PVC 이름을 대조합니다. 승인한 파일만 기존 클러스터에 등록합니다.
등록 직후부터 Argo CD가 자동으로 동기화할 수 있습니다.

### 기존 단일 소스에서 Multiple Sources로 전환

환경별 최신 이력 태그와 values 브랜치의 커밋이 같고 검토한 입력과 일치해야 진행합니다.
이전 Application이 `Synced`·`Healthy`이고 마지막 동기화가 성공한 시점에 한 제품씩 전환합니다.

| 프로필 | 기존 Application | 위에서 준비한 입력 파일 |
|---|---|---|
| `qdrant` | `govbiz-data-qdrant` | `stores.json` |
| `prefect` | `govbiz-evaluation-prefect` | `evaluation.json` |
| `langfuse` | `govbiz-observability` | `observability.json`과 `clickhouse.json` |

```sh
profile=qdrant
app=govbiz-data-qdrant
kubectl -n argocd get application "$app" -o json > "$dir/$profile-current.json"
python3 -B infrastructure/gitops/scripts/argocd/platform_argo.py --environment "$environment" \
  --profile "$profile" --revision "$revision" --inventory "$dir/stores.json" \
  --current-application "$dir/$profile-current.json" --output "$dir/$profile-patch.json"
kubectl -n argocd patch application "$app" --type=json --patch-file "$dir/$profile-patch.json" --dry-run=server
```

위 예에서 제품별로 `profile`·`app`·`--inventory`를 표에 맞게 변경합니다. 비공개 JSON Patch는
`resourceVersion`을 검사하고 `spec.source`를 제거한 뒤 `spec.sources`와 자동 동기화 설정을 적용합니다.
검증이 실패하면 패치 파일이 생성되지 않습니다. 이때는 후속 명령을 실행하지 않습니다.
검증을 통과한 경우 기존 AppProject의 `spec.sourceRepos`에 Git URL을 유지하고 해당 제품의 `chart.lock.yaml`에 있는
`repository` 주소만 추가합니다. repo-server의 공식 저장소 접근도 확인합니다. 승인한 뒤에만 마지막 명령에서
`--dry-run=server`를 뺍니다. 동기화가 끝나면 기존 PVC·PV 이름, Pod의 마운트와 데이터 접근을 대조합니다.

### 기존 데이터 서비스와 Gateway의 Application 전환

이 절차는 커밋에 고정된 수동 Application을 서비스별 태그 추적과 자동 동기화로 전환합니다.
데이터 서비스는 환경별 `helm.valueFiles`가 일치해야 합니다.
기존 Application의 `spec.source.helm.parameters`에 문자열 `image`가 남으면 새 이미지 객체를 덮어써 렌더링이 실패합니다.
새 태그를 발행하기 전에 기존 저장소와 digest를 Git 설정과 대조하고 해당 매개변수를 제거하는 전환을 준비합니다.
기존 차트는 이미지 매개변수가 필요하므로 전환 시 새 차트 버전과 매개변수 제거를 함께 적용합니다.
이전 `valuesObject.resources`로 Service와 StatefulSet 전체를 넘기는 구성은 렌더링과 자동 전환을 지원하지 않습니다.
이런 Application이 남아 있다면 새 태그를 발행하기 전에 현재 설정을 환경별 파일과 대조하고 배포 소스를 정리합니다.
아래는 Core MySQL의 예입니다. 다른 저장소는 Application 이름과 `--profile`을 함께 바꿉니다.

```sh
app=govbiz-data-core-mysql
kubectl -n argocd get application "$app" -o json > "$dir/current.json"
python3 -B infrastructure/gitops/scripts/argocd/platform_argo.py --environment "$environment" \
  --profile core-mysql --revision "$revision" --inventory "$dir/stores.json" \
  --current-application "$dir/current.json" --output "$dir/sync-patch.json"
kubectl -n argocd patch application "$app" --type=merge --patch-file "$dir/sync-patch.json" --dry-run=server
```

서버 검토 후 승인된 전환 시에만 마지막 명령에서 `--dry-run=server`를 뺍니다.
Gateway는 `--gateway`와 `gateway.json`을 사용합니다. 기존 Application은 동기화와
상태 확인을 마쳤고 마지막 동기화가 성공했어야 합니다. 현재 설정·대상·PVC 참조가 다르면 생성을 중단하며,
패치에는 `resourceVersion`을 넣어 검토 이후 수정된 Application에 덮어쓰지 않도록 합니다.
비공개 Helm 값, Gateway의 HPA 설정과 기존 AppProject는 패치에 포함하지 않습니다.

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
