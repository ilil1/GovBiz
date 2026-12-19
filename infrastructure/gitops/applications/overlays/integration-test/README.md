# kind 격리 검증

이 Overlay는 로컬 검증 전용이다. Argo CD의 EKS·로컬 배포 대상에는 포함하지 않는다.

1. [로컬 Overlay](../local/)에서 리소스와 Secret 참조를 가져온다. 서비스별 `deployment-patch.yaml`에서 kind에 적재한 이미지와 내부 주소를 적용하고 평가 실행기와 외부 연동을 제외한다. AI 요청은 OpenAI 대역으로 보낸다.
2. [실행 스크립트](../../../scripts/local/bootstrap_apps.py)는 각 서비스의 `settings.yaml`에 허용한 환경변수와 Secret 키만 사용한다. CI는 독립적으로 렌더링한 Overlay와 스크립트 결과를 비교한다. [registry.yaml](registry.yaml)은 GHCR 실행 시 외부 호출 차단 주소와 공고 동기화 간격을 적용한다. 예시 digest는 오프라인 검증용이며 실제 이미지는 같은 커밋의 발행 증빙으로 결정한다.
3. [저장소 스크립트](../../../scripts/local/bootstrap_data.py)는 MySQL 3개와 Redis·Elasticsearch·선택적 RabbitMQ에 각 차트의 로컬 values와 검증용 values를 순서대로 적용한다. `smoke-<저장소>` 릴리스에서만 검증용 이미지와 1Gi 임시 PVC를 사용한다. [Qdrant](qdrant/)는 기존 단일 노드 구성과 동일한 볼륨 이름을 유지한다.

아래 명령은 `infrastructure/gitops`에서 실행한다. 클러스터에 적용하지 않고 배포 YAML을 출력한다.

```sh
kubectl kustomize applications/overlays/integration-test
python -B scripts/local/bootstrap_data.py --disposable
helm template smoke-core-mysql charts/govbiz-mysql -n govbiz-msa \
  -f charts/govbiz-mysql/environments/local/core-mysql/values.yaml \
  -f charts/govbiz-mysql/environments/integration-test/values.yaml
```

기존 서비스와 리소스 이름이 같으므로 [격리 실행 절차](../../../docs/msa-local.md)에 따라 별도의 kind 클러스터를 사용한다.
