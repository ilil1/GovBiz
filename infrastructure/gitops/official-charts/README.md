# Qdrant · Prefect Server · Langfuse

각 디렉터리에 제품 배포처에서 받은 `.tgz` 원본, URL·버전·SHA-256을 담은 `chart.lock.yaml`,
환경별 `eks/values.yaml`과 `local/values.yaml`을 보관합니다. 자격 증명은 기존 Secret을 참조합니다.

| 제품 | 배포처 | 차트 라이선스 |
|---|---|---|
| [Qdrant](qdrant/chart.lock.yaml) | [qdrant/qdrant-helm](https://github.com/qdrant/qdrant-helm) | [Apache 2.0](LICENSE-Apache-2.0) |
| [Prefect Server](prefect/chart.lock.yaml) | [PrefectHQ/prefect-helm](https://github.com/PrefectHQ/prefect-helm) | [Apache 2.0](LICENSE-Apache-2.0) |
| [Langfuse](langfuse/chart.lock.yaml) | [공식 문서](https://langfuse.com/self-hosting/deployment/kubernetes-helm)가 안내하는 [커뮤니티 관리 저장소](https://github.com/langfuse/langfuse-k8s) | [MIT](LICENSE-Langfuse) |

[배포 코드](../scripts/argocd/official_charts.py)는 Argo CD Multiple Sources로 공식 Helm 저장소와 환경별 Git values를 연결합니다.
원본 패키지는 오프라인 대조와 kind 렌더링에 사용합니다. 기존 상태와 다르면 Application과 패치 파일 생성을 중단합니다.
기존 데이터 인계가 필요 없으면 [제품별 신규 설치](../docs/platform-argo.md#공식-차트-신규-설치) 모드인 `--fresh`를 사용합니다.

## EKS에서 사용할 Qdrant 소스 예시

아래는 두 소스의 연결만 보여 줍니다. Application 생성 여부는 기존 리소스와 원본 렌더링 결과를 대조해 결정합니다.

```yaml
sources:
  - repoURL: https://qdrant.github.io/qdrant-helm
    chart: qdrant
    targetRevision: 1.17.1
    helm:
      releaseName: govbiz-data-qdrant
      valueFiles:
        - $values/infrastructure/gitops/official-charts/qdrant/eks/values.yaml
  - repoURL: https://github.com/ilil1/SKN34-4th-1Team.git
    targetRevision: deploy/values/eks/qdrant/1.17.1
    ref: values
```

| 제품 | EKS | 로컬 |
|---|---|---|
| Qdrant | [values.yaml](qdrant/eks/values.yaml) | [values.yaml](qdrant/local/values.yaml) |
| Prefect Server | [values.yaml](prefect/eks/values.yaml) | [values.yaml](prefect/local/values.yaml) |
| Langfuse | [values.yaml](langfuse/eks/values.yaml) | [values.yaml](langfuse/local/values.yaml) |

로컬 신규 설치는 [values.yaml](prefect/local/values.yaml)만 사용해 1Gi PVC `prefect-sqlite`를 생성합니다. 기존 SQLite를 사용하는 독립 평가 배포는 같은 파일 뒤에 [existing-pvc.yaml](prefect/local/existing-pvc.yaml)을 적용해 PVC 생성을 끄고 지정된 볼륨을 연결합니다. Argo CD는 Git 소스에서 [NetworkPolicy](prefect/local/networkpolicy.yaml)만 Kubernetes 리소스로 적용합니다. [렌더링과 검증 절차](../docs/evaluation-kubernetes.md)를 따릅니다.

초기 두 환경의 값은 같은 버전과 설정을 사용합니다. 변경 시 해당 환경 파일만 수정합니다.

## Langfuse 초기 설치와 애플리케이션 동기화

[Langfuse 2.1.3](langfuse/chart.lock.yaml)의 내장 Redis와 S3 옵션은 각각 Valkey와 SeaweedFS를 설치합니다. GovBiz는 기존 Redis·MinIO와 PostgreSQL·ClickHouse 설정을 유지하기 위해 내장 저장소 배포를 끄고 공식 차트의 `extraManifests`를 사용합니다.

1. [EKS 초기 설치 스크립트](../../eks/bootstrap.py)가 `govbiz-observability`에 Secret과 PVC를 준비합니다.
2. [EKS values](langfuse/eks/values.yaml)와 [storage.yaml](langfuse/eks/storage.yaml)을 함께 읽고 `templates/extra-manifests.yaml`만 렌더링합니다. StatefulSet과 Service 각 4개, ClickHouse ConfigMap 1개, NetworkPolicy 7개를 생성합니다.
3. 저장소가 준비되면 MinIO에 `langfuse` 버킷을 생성합니다. 이후 Argo CD는 같은 차트에 환경별 `values.yaml`만 전달합니다. 저장소와 정책은 초기 설치 스크립트가 관리하므로 `storage.yaml` 변경은 앱 자동 동기화에 포함되지 않습니다.

| StatefulSet 및 PVC | `langfuse-storage` Secret 키 |
| --- | --- |
| postgres | POSTGRES_PASSWORD |
| redis | REDIS_PASSWORD |
| clickhouse | CLICKHOUSE_PASSWORD |
| minio | MINIO_PASSWORD |

애플리케이션은 기존 `langfuse-runtime`과 `langfuse-storage`를 참조합니다. [로컬 설정](langfuse/local/values.yaml)은 기존 저장소에 연결하며 EKS 초기 설치 설정을 읽지 않습니다. 로컬 Compose도 기존 볼륨을 사용합니다.
