# 기존 DB와 외부 서비스의 Argo CD 인계

[앱 자동 배포](../README.md#argo-cd-배포-단위)와 별도로 기존 리소스를 관리합니다. [생성 도구](../scripts/platform_argo.py)는
내보낸 JSON과 지정한 Git 커밋만 읽습니다. 클러스터에 접속하거나 리소스를 적용하지 않습니다.
원본 저장소의 검토된 커밋에 [govbiz-platform 차트](../charts/govbiz-platform/)와 필요한 템플릿이 있어야 합니다.
EKS는 기존 운영 저장소에서, 로컬은 해당 클러스터의 승인된 포크에서 생성합니다. `repoURL`은 체크아웃의 `origin`입니다.

| 프로필 | Application 이름 | 범위 |
|---|---|---|
| `core-mysql`, `catalog-mysql`, `ops-mysql` | `govbiz-data-<프로필>` | 각 MySQL의 StatefulSet·Service |
| `redis`, `qdrant`, `elasticsearch`, `rabbitmq` | `govbiz-data-<프로필>` | 저장소별 StatefulSet·Service. RabbitMQ는 설치한 경우만 포함 |
| `prefect` | `govbiz-evaluation-prefect` | Prefect 서버·Service·NetworkPolicy와 SQLite PVC 참조 |
| `langfuse` | `govbiz-observability` | Langfuse 웹·worker, PostgreSQL·ClickHouse·Redis·MinIO, 기존 네트워크 정책·ClickHouse 메모리 설정 |
| `--gateway` | `govbiz-api-gateway` | 기존 EKS API Gateway·Ingress·ConfigMap·Service·HPA·NetworkPolicy |

## 인계 전에 확인할 사항

- 데이터 백업과 복원 경로를 확인합니다. 변경 작업을 멈추고 현재 리소스·이전 Application·PVC와 PV의 연결을 기록합니다.
  각 클러스터의 kubeconfig와 namespace를 확인하고, Argo CD의 annotation 기반 리소스 추적 설정을 확인합니다.
  같은 오브젝트에 기존 Helm release, 다른 Argo Application 또는 제어기가 남아 있으면 먼저 관리권을 검토합니다.
  기존 Argo Application에서 이전할 때는 리소스를 유지하는 방식으로 관리권을 넘깁니다.
- 아래 명령은 저장소 루트와 승인된 대상 context에서 실행합니다. `python3`, PyYAML, Helm 4.3.0과 Gateway 검사용
  `kubectl`이 필요합니다. 작업 중인 파일은 렌더링에 쓰이지 않습니다. 원격에서 읽을 수 있는 CI 통과 SHA를 사용합니다.
- 내보낸 파일에는 내부 주소와 환경 설정이 포함될 수 있습니다. Secret을 내보내지 않습니다.
  평문 자격 증명이 없고 필요한 값이 Secret 참조인지 검토합니다. 입력·출력은 Git·로그·CI 산출물에 넣지 않습니다.

## Helm Application 생성

```sh
umask 077
dir="$(mktemp -d)"
revision="$(git rev-parse HEAD)"
kubectl -n govbiz-msa get statefulset,service,pvc -o json > "$dir/stores.json"
kubectl -n govbiz-evaluation get deployment,service,networkpolicy,pvc -o json > "$dir/evaluation.json"
kubectl -n govbiz-observability get deployment,statefulset,service,networkpolicy,pvc -o json > "$dir/observability.json"
kubectl -n govbiz-observability get configmap clickhouse-memory -o json > "$dir/clickhouse.json"
python3 -B infrastructure/gitops/scripts/platform_argo.py \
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
python3 -B infrastructure/gitops/scripts/platform_argo.py --gateway \
  --revision "$revision" --inventory "$dir/gateway.json" --output "$dir/gateway.yaml"
```

기존 Ingress가 없으면 인계하지 않습니다. Gateway의 replica 수는 HPA가 관리하므로 Argo CD에서
`/spec/replicas`를 비교·동기화 대상에서 제외합니다. 실제 Ingress 변경은 AWS 리소스와 비용에 영향을 줄 수 있습니다.

## 수동 동기화와 운영

1. 출력 파일은 `0600`으로 새로 생성됩니다. 대상별 AppProject와 Application의 저장소·커밋·namespace·허용 종류,
   설치된 리소스와 PVC 이름을 검토합니다. 기존 동명 Application이 있으면 현재 설정과 차이를 먼저 검토합니다.
2. 인가된 관리자가 선별한 프로젝트와 Application을 등록합니다. 자동 동기화·prune·selfHeal은 꺼져 있습니다.
   Argo CD의 비교 화면에서 Pod 설정과 PVC 참조, Service 주소, 불필요한 리소스 교체가 없는지 확인합니다.
   차이가 예상과 다르면 동기화를 중단합니다. `FailOnSharedResource=true`를 유지하고 강제 교체·삭제를 사용하지 않습니다.
3. 한 Application씩 수동 동기화하고 Ready 상태·기존 데이터·PVC/PV 연결과 서비스 통신을 확인합니다.
   인계 후 해당 리소스는 이 Application에서만 변경합니다. 버전 변경은 원하는 digest와 설정을 비공개 values에서 검토하고
   차트 변경은 검증된 SHA로 변경합니다. 앱 태그 발행은 이들 버전을 변경하지 않습니다.
4. 되돌릴 때는 이전 배포 설정과 기존 PVC 참조를 복원합니다. DB 버전 호환성과 데이터 복구는 별도 절차로 확인합니다.
   리소스 연쇄 삭제나 자동 DB 롤백은 사용하지 않습니다.
