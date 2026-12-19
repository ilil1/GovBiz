# Langfuse 저장소 Helm 차트

`govbiz-langfuse-storage`는 `govbiz-observability` 네임스페이스에 PostgreSQL, ClickHouse, Redis, MinIO의 StatefulSet과 ClusterIP Service, ClickHouse 설정 및 네트워크 정책을 구성한다.
Web과 Worker는 [공식 Langfuse 차트](../../official-charts/README.md)에서 관리한다.
두 앱의 접근을 허용하는 NetworkPolicy는 저장소와 함께 적용한다.

## 설치 방식

- [EKS 초기 설치](../../../eks/bootstrap.py)는 PVC를 별도로 준비하고 `freshStorage=true`와 저장소별 복제 수 1을 지정한다. 새 볼륨에는 복원 기록을 요구하지 않는다.
- 기존 볼륨은 기본값 `freshStorage=false`를 유지하고 `node`와 `claims`를 지정한다. 기본 복제 수는 0이고 각 저장소는 최대 한 개의 Pod만 실행한다.
- 차트는 Namespace, PVC, Secret을 생성하지 않는다. 로컬 Compose의 볼륨은 연결하지 않는다.

## Secret 참조

저장소는 `existingStorageSecret`의 기본값인 `langfuse-storage`에서 `POSTGRES_PASSWORD`, `CLICKHOUSE_PASSWORD`, `REDIS_PASSWORD`, `MINIO_PASSWORD`를 읽는다.
Web과 Worker의 `langfuse-runtime` 및 저장소 연결은 공식 차트의 [EKS 설정](../../official-charts/langfuse/eks/values.yaml)과 [로컬 설정](../../official-charts/langfuse/local/values.yaml)에서 관리한다.
복원 시 기존 인증 정보와 암호화 키를 유지한다.

## 복원 PVC 계약

`claims.postgres`, `claims.clickhouse`, `claims.redis`, `claims.minio`는 서로 다른 PVC다.
볼륨 루트에는 원본 디렉터리 전체와 다음 복원 기록이 있어야 한다.

```json
{"component":"postgres","image":"원본의 정확한 image@sha256:digest"}
```

파일명은 `.govbiz-langfuse-restore.json`이다. **복원이 완료되고 파일 해시·소유권이 일치한 뒤에만**
작성한다. 각 저장소 사용자에게 읽기 권한을 준다. 기동 시 init container가 기록의 component와
image를 대조하고 `PG_VERSION`, `metadata/default.sql`, `dump.rdb`, `.minio.sys/format.json`을 각각
확인한다. 이 확인만으로 데이터 최신성이나 DB 정상 복원을 보장하지는 않는다.

## 렌더링과 적용

```bash
helm lint infrastructure/gitops/charts/govbiz-langfuse-storage \
  --namespace govbiz-observability --set node=fixture-control-plane --strict

helm template langfuse infrastructure/gitops/charts/govbiz-langfuse-storage \
  --namespace govbiz-observability --set node="$STORAGE_NODE"
```
