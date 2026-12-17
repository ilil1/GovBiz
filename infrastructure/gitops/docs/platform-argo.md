# API Gateway·DB·외부 서비스의 Argo CD 자동 동기화

[앱 자동 배포](../README.md#argo-cd-배포-단위)와 별도로 기존 리소스를 관리합니다. [생성 도구](../scripts/platform_argo.py)는
내보낸 JSON과 로컬 Git 커밋·태그를 읽습니다. 클러스터에 접속하거나 리소스를 적용하지 않습니다.
검토한 커밋에서 [프로필](../charts/govbiz-platform/profiles.yaml)과 각 제품의 차트를 읽습니다.
EKS는 기존 운영 저장소에서, 로컬은 해당 클러스터의 승인된 포크에서 생성합니다. `repoURL`은 체크아웃의 `origin`입니다.

| 프로필 | Application 이름 | 범위 |
|---|---|---|
| `core-mysql`, `catalog-mysql`, `ops-mysql` | `govbiz-data-<프로필>` | 각 MySQL의 StatefulSet·Service |
| `qdrant` | `govbiz-data-qdrant` | 기존 단일 노드 StatefulSet·Service와 데이터 PVC 참조 |
| `redis`, `elasticsearch`, `rabbitmq` | `govbiz-data-<프로필>` | 저장소별 StatefulSet·Service. RabbitMQ는 설치한 경우만 포함 |
| `prefect` | `govbiz-evaluation-prefect` | Prefect 서버·Service·NetworkPolicy와 SQLite PVC 참조 |
| `langfuse` | `govbiz-observability` | Langfuse 웹·worker, PostgreSQL·ClickHouse·Redis·MinIO, 기존 네트워크 정책·ClickHouse 메모리 설정 |
| `--gateway` | `govbiz-api-gateway` | 기존 EKS API Gateway·Ingress·ConfigMap·Service·HPA·NetworkPolicy |

## 공식 차트와 기존 운영 설정

| 공식 차트 | 차트 버전 | 차트의 앱 버전 | 기존 환경에서 유지할 설정 |
|---|---|---|---|
| [Qdrant](https://github.com/qdrant/qdrant-helm) | [1.17.1](../official-charts/qdrant/chart.lock.yaml) | v1.17.1 | 기존 PVC를 직접 마운트하고 단일 노드의 Service와 셀렉터를 유지합니다. |
| [Prefect Server](https://github.com/PrefectHQ/prefect-helm) | [2026.9.14141910](../official-charts/prefect/chart.lock.yaml) | 3.8.6 | SQLite PVC, 초기화 컨테이너, 백그라운드 서비스와 통신 정책을 유지합니다. |
| [Langfuse](https://github.com/langfuse/langfuse-k8s) | [2.1.3](../official-charts/langfuse/chart.lock.yaml) | 4.46.0 | 웹과 worker에서 기존 저장소 4개를 사용합니다. 내장 DB와 S3 설치는 끕니다. |

Langfuse는 [공식 설치 가이드](https://langfuse.com/self-hosting/deployment/kubernetes-helm)에서 안내하는
[커뮤니티 관리 차트](https://github.com/langfuse/langfuse-k8s)를 사용합니다.

[배포 패키지](../official-charts/)는 제품별 `chart.lock.yaml`에 원본 URL, 차트 버전, 앱 버전과 SHA-256을 고정합니다.
[배포 준비 코드](../scripts/official_charts.py)가 원본을 검증하고 배포용 사본에 [기존 설정을 보존하는 템플릿](../official-charts/_govbiz.tpl)을 추가합니다.
Qdrant의 자동 PVC 생성과 Prefect의 고정된 SQLite 볼륨 이름을 그대로 사용하면 기존 데이터에 연결할 수 없습니다.
따라서 설치된 리소스와 공식 렌더링을 비교해 이름·셀렉터·환경변수·마운트 등 차이가 나는 필드만 보정합니다.
새 Secret과 보조 Service 등 설치 범위 밖의 기본 리소스는 제외합니다. 기존 NetworkPolicy와 Langfuse 저장소 등은
같은 Application이 계속 관리합니다. 나머지 MySQL 3개, Redis, Elasticsearch, RabbitMQ는 [공통 차트](../charts/govbiz-platform/)를 사용합니다.

## 어떤 변경이 자동으로 반영되는가

[운영](../../../.github/workflows/eks-release.yml)과 [로컬](../../../.github/workflows/local-release.yml)의
`platform` 작업은 각 환경의 배포 조건과 최신 커밋의 필수 CI 결과를 확인합니다.
[태그 발행기](../scripts/platform_release.py)는 대상별로 직전 태그와 입력을 비교하고 발행 직전에 CI를 다시 확인합니다.
처음에는 모든 프로필의 기준 태그를 발행합니다. 클러스터에는 등록된 Application만 반영됩니다.

| 변경 | 새 태그를 추적하는 대상 |
|---|---|
| `infrastructure/eks/api-gateway/`의 Kustomize 설정·프록시 파일 | EKS의 `govbiz-api-gateway` |
| `profiles.yaml`의 한 프로필 | 해당 Helm Application |
| `official-charts/<프로필>/`의 패키지·버전·values | 해당 제품의 Application |
| `_govbiz.tpl` 또는 `official_charts.py` | Qdrant·Prefect Server·Langfuse의 각 Application |
| `govbiz-platform` 공통 템플릿 | MySQL 3개·Redis·Elasticsearch·RabbitMQ |
| 업무 코드·평가 실행기 코드·안내 문서만 변경 | 위 대상의 태그는 유지 |

각 Application은 [Argo CD의 태그 추적](https://argo-cd.readthedocs.io/en/release-3.5/user-guide/tracking_strategies/)을 사용합니다.
`tagPrefix`는 `govbiz-platform-eks/<프로필>/` 또는 `govbiz-platform-local/<프로필>/`이며
Gateway 프로필 이름은 `api-gateway`입니다. `targetRevision`은 `>=1.0.0 <2.0.0`입니다.
태그 버전은 `v1.<Actions 실행 ID>.<시도 번호>`입니다. 공식 차트 3종은 검증한 커밋을 부모로 두고
변경한 제품의 공개 배포 파일만 `release/official/<프로필>/`에 추가한 커밋을 가리킵니다.
Argo CD는 태그의 해당 경로에서 Helm으로 렌더링합니다. 다른 프로필은 검증한 소스 커밋을 직접 가리킵니다.
운영 환경에서 가져온 차이와 PVC 참조는 비공개 Application에만 저장합니다.
GitHub에서 두 태그 경로의 생성 권한을 배포 작업으로 한정하고 기존 태그의 수정·삭제를 제한합니다.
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

## Helm Application 생성

```sh
umask 077
dir="$(mktemp -d)"
git fetch origin --tags
environment=eks  # 개인 포크의 로컬 클러스터는 local
revision="$(git rev-parse HEAD)"
kubectl -n govbiz-msa get deployment,statefulset,service,pvc -o json > "$dir/stores.json"
kubectl -n govbiz-evaluation get deployment,statefulset,service,networkpolicy,pvc -o json > "$dir/evaluation.json"
kubectl -n govbiz-observability get deployment,statefulset,service,networkpolicy,pvc -o json > "$dir/observability.json"
kubectl -n govbiz-observability get configmap clickhouse-memory -o json > "$dir/clickhouse.json"
python3 -B infrastructure/gitops/scripts/platform_argo.py --environment "$environment" \
  --revision "$revision" \
  --inventory "$dir/stores.json" "$dir/evaluation.json" "$dir/observability.json" "$dir/clickhouse.json" \
  --output "$dir/platform.yaml"
```

한 저장소만 인계할 때는 `--profile core-mysql --inventory "$dir/stores.json"`처럼 범위를 좁힙니다.
여러 `--profile`을 지정할 수 있습니다. 기본값은 RabbitMQ를 제외한 모든 프로필을 요구하고,
RabbitMQ가 발견되면 이 저장소도 검증합니다.

기존 설정을 유지하기 위해 [프로필](../charts/govbiz-platform/profiles.yaml)에 명시한 리소스만 사용합니다.
차트와 프로필은 Git에서 읽고, 설치별 워크로드·Service·정책 설정은 각 Application의 `spec.source.helm.valuesObject`에
보관합니다. 기존 이름·이미지 digest·환경변수·Secret 참조·노드 배치·Service 할당 주소를 유지합니다.
Helm 렌더링과 입력을 대조할 때 Kubernetes의 상태·리소스 버전·기존 관리 도구의 기록은 제외합니다.
리소스가 없거나 렌더링 결과가 다르면 파일 생성을 중단합니다.

저장소와 Prefect의 각 데이터 볼륨은 같은 namespace의 기존 `Bound` PVC를 직접 참조해야 합니다.
일치하는 마운트와 연결된 PV 이름이 필요합니다. 다른 writer와 PV가 겹치거나 PVC가 삭제 중이거나
`volumeClaimTemplates`·삭제 정책을 사용하면 중단합니다. 해당 검사는 제공된 목록 안에서만 수행합니다.
PVC의 실제 데이터, 백업, 노드 접근성과 실행 중인 외부 writer는 별도 확인합니다.
평가 실행기의 결과 PVC는 앱 Application이 참조합니다. 어떤 프로필도 PVC·PV·Secret을 생성하거나 관리하지 않습니다.

## EKS Gateway의 Kustomize Application 생성

기존 [Gateway 구성](../../eks/api-gateway/)은 앱 태그와 독립적으로 관리합니다. 위와 같은 커밋을 체크아웃하고
기존 클러스터의 배포·Ingress·설정이 일치할 때만 다음 명령을 사용합니다.

```sh
kubectl -n govbiz-msa get -k infrastructure/eks/api-gateway -o json > "$dir/gateway.json"
python3 -B infrastructure/gitops/scripts/platform_argo.py --environment eks --gateway \
  --revision "$revision" --inventory "$dir/gateway.json" --output "$dir/gateway.yaml"
```

기존 Ingress가 없으면 인계하지 않습니다. Gateway의 replica 수는 HPA가 관리하므로 Argo CD에서
`/spec/replicas`를 비교·동기화 대상에서 제외합니다. 실제 Ingress 변경은 AWS 리소스와 비용에 영향을 줄 수 있습니다.

## 최초 등록과 기존 Application 전환

신규 등록 시 `0600`으로 생성된 비공개 파일에서 AppProject의 namespace·리소스 권한과
Application의 저장소·태그·워크로드 설정·PVC 이름을 대조합니다. 승인한 파일만 기존 클러스터에 등록합니다.
등록 직후부터 Argo CD가 자동으로 동기화할 수 있습니다.

### 기존 공통 차트에서 공식 차트로 전환

기존 Application이 이미 자동 동기화 중이어도 새 차트 경로와 비공개 값을 **처음 한 번** 변경합니다.
환경별 최신 태그의 전체 차트 파일과 검토한 커밋에서 생성한 파일이 일치해야 진행합니다.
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
python3 -B infrastructure/gitops/scripts/platform_argo.py --environment "$environment" \
  --profile "$profile" --revision "$revision" --inventory "$dir/stores.json" \
  --current-application "$dir/$profile-current.json" --output "$dir/$profile-patch.json"
kubectl -n argocd patch application "$app" --type=json --patch-file "$dir/$profile-patch.json" --dry-run=server
```

위 예에서 제품별로 `profile`·`app`·`--inventory`를 표에 맞게 변경합니다. 비공개 JSON Patch는
`resourceVersion`을 검사하고 `spec.source` 전체와 자동 동기화 설정만 교체합니다. 기존 Application과
AppProject는 유지합니다. 이전 차트 값과 설치 상태가 다르면 중단합니다. 승인한 뒤에만 마지막 명령에서
`--dry-run=server`를 뺍니다. 동기화가 끝나면 기존 PVC·PV 이름, Pod의 마운트와 데이터 접근을 대조합니다.

### 공통 차트와 Gateway의 수동 Application 전환

기존 수동 Application은 한 번에 하나씩 전환합니다.
다음은 Core MySQL의 기존 Application에서 태그 추적과 자동 동기화만 변경하는 예입니다.

```sh
app=govbiz-data-core-mysql
kubectl -n argocd get application "$app" -o json > "$dir/current.json"
python3 -B infrastructure/gitops/scripts/platform_argo.py --environment "$environment" \
  --profile core-mysql --revision "$revision" --inventory "$dir/stores.json" \
  --current-application "$dir/current.json" --output "$dir/sync-patch.json"
kubectl -n argocd patch application "$app" --type=merge --patch-file "$dir/sync-patch.json" --dry-run=server
```

서버 검토 후 승인된 전환 시에만 마지막 명령에서 `--dry-run=server`를 뺍니다.
Gateway의 경우 `--gateway`와 `gateway.json`을 사용합니다. 기존 Application은 동기화와
상태 확인을 마쳤고 마지막 동기화가 성공했어야 합니다. 현재 설정·대상·PVC 참조가 다르면 생성을 중단하며,
패치에는 `resourceVersion`을 넣어 검토 이후 수정된 Application에 덮어쓰지 않도록 합니다.
비공개 Helm 값, Gateway의 HPA 설정과 기존 AppProject는 패치에 포함하지 않습니다.

## 운영 중 변경

- 공식 차트를 갱신할 때는 공식 저장소 인덱스와 패키지의 SHA-256 및 버전을 대조하고 해당 제품의 `.tgz`와
  `chart.lock.yaml`을 함께 교체합니다. 설치별 보정 값은 Application에 남으므로 기존 값으로도 새 차트를
  렌더링해 변경 범위를 확인합니다. 새 버전이 공개돼도 고정한 패키지를 변경하기 전까지는 자동 업그레이드하지 않습니다.

- `automated.enabled=true`로 새 배포 입력을 자동 반영합니다. `prune=false`, `selfHeal=false`,
  `retry.limit=0`을 유지합니다. 이전 Gateway ConfigMap 등 불필요해진 리소스는 사용 여부를 확인한 뒤 따로 정리합니다.
  다른 Application이 추적 중인 리소스는 `FailOnSharedResource=true`로 보호합니다.
- 이미지를 바꿀 때는 [프로필](../charts/govbiz-platform/profiles.yaml) 안에 `imageDigests`를 설정합니다.
  예를 들어 `prefect.imageDigests.prefect`의 값은 `sha256:` 뒤에 64자리 소문자 16진수를 붙인 digest입니다.
  기존 단일 컨테이너의 이미지 경로를 유지하며 다른 워크로드, 환경변수, Secret 참조, PVC 연결은 바꾸지 않습니다.
  지정하지 않은 이미지는 Application에 저장한 설치 당시 값을 사용합니다.
- 변경 전 DB 버전 호환성과 복원 방법을 검토하고, 동기화 후 Ready 상태·기존 데이터·PVC/PV 연결과 통신을 확인합니다.
  문제가 있으면 이전 설정을 복구하는 커밋으로 새 태그를 발행합니다. 데이터 복원은 별도로 진행합니다.
