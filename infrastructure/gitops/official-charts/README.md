# 공식 Helm 차트

## Prometheus

EKS용 [공식 차트](prometheus/chart.lock.yaml)와 [수집 설정](prometheus/eks/values.yaml)을 사용합니다. [네임스페이스 권한](prometheus/eks/rbac.yaml)과 [기존 서비스 주소](prometheus/eks/service.yaml)는 같은 Application의 Kustomize에서 관리합니다. [배포 및 검증 절차](../docs/prometheus.md)와 [차트 라이선스](LICENSE-Apache-2.0)를 참고하세요.

## Grafana

EKS용 [Grafana 차트](grafana/chart.lock.yaml)는 [공식 저장소](https://grafana-community.github.io/helm-charts/)의 원본과 [환경 설정](grafana/eks/values.yaml)을 사용합니다. 차트 라이선스는 [Apache 2.0](LICENSE-Apache-2.0)입니다. [대시보드 구성과 접속 절차](../docs/grafana.md)를 참고하세요.

## Qdrant · Prefect Server · Langfuse

각 디렉터리에 제품 배포처에서 받은 `.tgz` 원본, URL·버전·SHA-256을 담은 `chart.lock.yaml`,
환경별 `eks/values.yaml`과 `local/values.yaml`을 보관합니다. 자격 증명은 기존 Secret을 참조합니다.

| 제품 | 배포처 | 차트 라이선스 |
|---|---|---|
| [Qdrant](qdrant/chart.lock.yaml) | [qdrant/qdrant-helm](https://github.com/qdrant/qdrant-helm) | [Apache 2.0](LICENSE-Apache-2.0) |
| [Prefect Server](prefect/chart.lock.yaml) | [PrefectHQ/prefect-helm](https://github.com/PrefectHQ/prefect-helm) | [Apache 2.0](LICENSE-Apache-2.0) |
| [Langfuse](langfuse/chart.lock.yaml) | [공식 문서](https://langfuse.com/self-hosting/deployment/kubernetes-helm)가 안내하는 [커뮤니티 관리 저장소](https://github.com/langfuse/langfuse-k8s) | [MIT](LICENSE-Langfuse) |

[배포 코드](../scripts/helm/official_charts.py)는 Argo CD Multiple Sources로 공식 Helm 저장소와 환경별 Git values를 연결합니다.
원본 패키지는 오프라인 대조와 kind 렌더링에 사용합니다. 기존 리소스와 이름이 충돌하면 신규 설치를 중단합니다.
[EKS 최초 설치와 로컬 제품별 설치 조건](../docs/platform-argo.md#공식-차트-신규-설치)을 확인합니다.

## EKS에서 사용할 Qdrant 소스 예시

[Argo CD Multiple Sources](https://argo-cd.readthedocs.io/en/stable/user-guide/multiple_sources/)에서 Git 소스의 `ref`는 공식 차트에 values를 제공하고 `path`는 같은 커밋의 보조 Helm 차트를 렌더링합니다.
Qdrant 1.17.1의 내장 PDB는 이름이 워크로드와 같고, Prefect Server의 고정 버전에는 서버 PDB 옵션이 없습니다.
기존 이름과 선택자를 유지하기 위해 [Qdrant](qdrant/eks/pdb/)와 [Prefect](prefect/eks/pdb/)에 PDB 하나만 생성하는 EKS 전용 차트를 둡니다.
두 공식 차트의 버전과 원본은 유지합니다. 로컬과 통합 테스트에는 이 경로를 연결하지 않습니다.

아래는 두 소스의 연결만 보여 줍니다. 신규 설치 전에 대상 네임스페이스와 PVC 이름을 확인합니다.

```yaml
sources:
  - repoURL: https://qdrant.github.io/qdrant-helm
    chart: qdrant
    targetRevision: 1.17.1
    helm:
      releaseName: govbiz-data-qdrant
      valueFiles:
        - $values/infrastructure/gitops/official-charts/qdrant/eks/values.yaml
  - repoURL: https://github.com/ilil1/GovBiz.git
    targetRevision: deploy/values/eks/qdrant/1.17.1
    ref: values
    path: infrastructure/gitops/official-charts/qdrant/eks/pdb
```

| 제품 | EKS | 로컬 |
|---|---|---|
| Qdrant | [values.yaml](qdrant/eks/values.yaml) | [values.yaml](qdrant/local/values.yaml) |
| Prefect Server | [values.yaml](prefect/eks/values.yaml) | [values.yaml](prefect/local/values.yaml) |
| Langfuse | [values.yaml](langfuse/eks/values.yaml) | [values.yaml](langfuse/local/values.yaml) |

로컬 신규 설치는 [values.yaml](prefect/local/values.yaml)만 사용해 1Gi PVC `prefect-sqlite`를 생성합니다. 기존 SQLite를 사용하는 독립 평가 배포는 같은 파일 뒤에 [existing-pvc.yaml](prefect/local/existing-pvc.yaml)을 적용해 PVC 생성을 끄고 지정된 볼륨을 연결합니다. Argo CD는 Git 소스에서 [NetworkPolicy](prefect/local/networkpolicy.yaml)만 Kubernetes 리소스로 적용합니다. [렌더링과 검증 절차](../docs/evaluation-kubernetes.md)를 따릅니다.

초기 두 환경의 값은 같은 버전과 설정을 사용합니다. 변경 시 해당 환경 파일만 수정합니다.

## Langfuse 평가 통합 테스트

[테스트 values](langfuse/integration-test/values.yaml)는 [격리 평가 실행](../applications/overlays/integration-test/README.md)에서만 사용합니다.
공식 차트의 고정 버전과 체크섬을 확인하고, 테스트용 Secret과 임시 저장소를 사용합니다.
[실행 스크립트](../scripts/smoke/integration_langfuse.py)가 저장소 준비와 버킷 생성을 기다린 뒤 Web과 Worker를 시작합니다.
실행기가 내부 Service로 프로젝트 인증에 성공해야 평가를 진행합니다. 테스트 종료 시 전용 kind 클러스터와 함께 제거합니다.

## Langfuse 초기 설치와 애플리케이션 동기화

[Langfuse 2.1.3](langfuse/chart.lock.yaml)의 내장 Redis와 S3 옵션은 각각 Valkey와 SeaweedFS를 설치합니다. GovBiz는 기존 Redis·MinIO와 PostgreSQL·ClickHouse 설정을 유지하기 위해 내장 저장소 배포를 끄고 공식 차트의 `extraManifests`를 사용합니다.

[EKS 초기 설치 스크립트](../../eks/scripts/bootstrap.py)는 Secret을 준비합니다. [기반 Application](../cluster/eks/)이 Langfuse 저장소용 PVC 4개를 동기화합니다. Argo CD의 `govbiz-observability` Application은 [EKS values.yaml](langfuse/eks/values.yaml) 하나를 사용합니다. 저장소와 정책 변경도 같은 Git 배포 경로를 따릅니다.

| Sync Wave | 적용 대상 | 다음 단계로 넘어가는 조건 |
| --- | --- | --- |
| -3 | NetworkPolicy 7개, 저장소 Service 4개, ClickHouse ConfigMap | 리소스 적용 및 상태 확인 |
| -2 | PostgreSQL·Redis·ClickHouse·MinIO StatefulSet | 네 저장소가 모두 Healthy |
| -1 | `create-langfuse-bucket` Sync 훅 | `mc mb --ignore-existing local/langfuse` 성공 |
| 0 | 공식 차트의 Web·Worker와 앱 리소스 | 기본 Wave에서 배포 후 상태 확인 |

전체 동기화 때 버킷이 이미 있어도 Job은 성공할 수 있습니다. 성공한 Job은 삭제하며 실패한 Job은 다음 실행 직전까지 남깁니다. 실패하면 이번 동기화의 후속 단계가 중단됩니다. 이전에 실행 중인 Web·Worker를 자동으로 중지하지 않습니다. [Argo CD 동기화 단계](https://argo-cd.readthedocs.io/en/stable/user-guide/sync-waves/)를 적용하려면 리소스 단위 선택 동기화를 피합니다.

| StatefulSet 및 PVC | `langfuse-storage` Secret 키 |
| --- | --- |
| postgres | POSTGRES_PASSWORD |
| redis | REDIS_PASSWORD |
| clickhouse | CLICKHOUSE_PASSWORD |
| minio | MINIO_PASSWORD |

애플리케이션은 기존 `langfuse-runtime`과 `langfuse-storage`를 참조합니다. [로컬 설정](langfuse/local/values.yaml)은 기존 저장소에 연결하며 EKS 전용 저장소와 Job을 만들지 않습니다. 로컬 Compose도 기존 볼륨을 사용합니다.

## Cluster Autoscaler

EKS 전용 [Kubernetes 공식 차트](https://github.com/kubernetes/autoscaler/tree/master/charts/cluster-autoscaler)는
[버전과 체크섬](cluster-autoscaler/chart.lock.yaml)을 고정하고 [EKS values](cluster-autoscaler/eks/values.yaml)로 렌더링합니다.
[별도 Application](../argocd/applications/eks/platform/cluster-autoscaler/govbiz-cluster-autoscaler.yaml)이 공식 차트와 Git values를 직접 읽습니다.
EKS 설치 도구가 AWS 준비와 기존 RBAC를 확인하고 Application을 등록하면 Argo CD가 같은 Git 소스에서 Kustomize RBAC와 Helm values를 읽어 역할·바인딩·Deployment 순으로 적용합니다. 이후 Argo CD가 버전별 배포 브랜치의 변경을 자동으로 반영합니다. [설치와 검증](../../eks/docs/autoscaling.md#pdb와-autoscaler-적용)을 따르세요.
