# API Gateway·DB·외부 서비스의 Argo CD 자동 동기화

[앱 자동 배포](../README.md#argo-cd-배포-단위)와 별도로 기존 리소스를 관리합니다. [생성 도구](../scripts/platform_argo.py)는
내보낸 JSON과 로컬 Git 커밋·태그를 읽습니다. 클러스터에 접속하거나 리소스를 적용하지 않습니다.
원본 저장소의 검토된 커밋에 [govbiz-platform 차트](../charts/govbiz-platform/)와 필요한 템플릿이 있어야 합니다.
EKS는 기존 운영 저장소에서, 로컬은 해당 클러스터의 승인된 포크에서 생성합니다. `repoURL`은 체크아웃의 `origin`입니다.

| 프로필 | Application 이름 | 범위 |
|---|---|---|
| `core-mysql`, `catalog-mysql`, `ops-mysql` | `govbiz-data-<프로필>` | 각 MySQL의 StatefulSet·Service |
| `redis`, `qdrant`, `elasticsearch`, `rabbitmq` | `govbiz-data-<프로필>` | 저장소별 StatefulSet·Service. RabbitMQ는 설치한 경우만 포함 |
| `prefect` | `govbiz-evaluation-prefect` | Prefect 서버·Service·NetworkPolicy와 SQLite PVC 참조 |
| `langfuse` | `govbiz-observability` | Langfuse 웹·worker, PostgreSQL·ClickHouse·Redis·MinIO, 기존 네트워크 정책·ClickHouse 메모리 설정 |
| `--gateway` | `govbiz-api-gateway` | 기존 EKS API Gateway·Ingress·ConfigMap·Service·HPA·NetworkPolicy |

## 어떤 변경이 자동으로 반영되는가

[운영](../../../.github/workflows/eks-release.yml)과 [로컬](../../../.github/workflows/local-release.yml)의
`platform` 작업은 각 환경의 배포 조건과 최신 커밋의 필수 CI 결과를 확인합니다.
[태그 발행기](../scripts/platform_release.py)는 대상별로 직전 태그와 입력을 비교하고 발행 직전에 CI를 다시 확인합니다.
처음에는 모든 프로필의 기준 태그를 발행합니다. 클러스터에는 등록된 Application만 반영됩니다.

| 변경 | 새 태그를 추적하는 대상 |
|---|---|
| `infrastructure/eks/api-gateway/`의 Kustomize 설정·프록시 파일 | EKS의 `govbiz-api-gateway` |
| `profiles.yaml`의 한 프로필 | 해당 Helm Application |
| `govbiz-platform` 공통 템플릿 | 차트를 함께 사용하는 각 Helm Application |
| 업무 코드·평가 실행기 코드·안내 문서만 변경 | 위 대상의 태그는 유지 |

각 Application은 [Argo CD의 태그 추적](https://argo-cd.readthedocs.io/en/release-3.5/user-guide/tracking_strategies/)을 사용합니다.
`tagPrefix`는 `govbiz-platform-eks/<프로필>/` 또는 `govbiz-platform-local/<프로필>/`이며
Gateway 프로필 이름은 `api-gateway`입니다. `targetRevision`은 `>=1.0.0 <2.0.0`입니다.
`v1.<Actions 실행 ID>.<시도 번호>` 태그는 검증한 소스 커밋을 직접 가리킵니다.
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
kubectl -n govbiz-msa get statefulset,service,pvc -o json > "$dir/stores.json"
kubectl -n govbiz-evaluation get deployment,service,networkpolicy,pvc -o json > "$dir/evaluation.json"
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

**이미 같은 이름의 수동 Application이 있는 경우**에는 한 번에 하나씩 전환합니다.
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

- `automated.enabled=true`로 새 배포 입력을 자동 반영합니다. `prune=false`, `selfHeal=false`,
  `retry.limit=0`을 유지합니다. 이전 Gateway ConfigMap 등 불필요해진 리소스는 사용 여부를 확인한 뒤 따로 정리합니다.
  다른 Application이 추적 중인 리소스는 `FailOnSharedResource=true`로 보호합니다.
- 이미지를 바꿀 때는 [프로필](../charts/govbiz-platform/profiles.yaml) 안에 `imageDigests`를 설정합니다.
  예를 들어 `prefect.imageDigests.prefect`의 값은 `sha256:` 뒤에 64자리 소문자 16진수를 붙인 digest입니다.
  기존 단일 컨테이너의 이미지 경로를 유지하며 다른 워크로드, 환경변수, Secret 참조, PVC 연결은 바꾸지 않습니다.
  지정하지 않은 이미지는 Application에 저장한 설치 당시 값을 사용합니다.
- 변경 전 DB 버전 호환성과 복원 방법을 검토하고, 동기화 후 Ready 상태·기존 데이터·PVC/PV 연결과 통신을 확인합니다.
  문제가 있으면 이전 설정을 복구하는 커밋으로 새 태그를 발행합니다. 데이터 복원은 별도로 진행합니다.
