# kind 격리 검증

이 Overlay는 로컬 검증 전용이다. Argo CD의 EKS·로컬 배포 대상에는 포함하지 않는다.

1. [로컬 Overlay](../local/)에서 리소스와 Secret 참조를 가져온다. 서비스별 `deployment-patch.yaml`에서 kind에 적재한 이미지와 내부 주소를 적용하고 평가 실행기와 외부 연동을 제외한다. AI 요청은 OpenAI 대역으로 보낸다.
2. [테스트 실행 설정](../../../scripts/smoke/config/README.md)은 Python 스크립트가 읽는다. CI는 실행 스크립트의 결과와 이 Overlay의 렌더링 결과를 비교한다.
3. [저장소 스크립트](../../../scripts/local/bootstrap_data.py)는 MySQL 3개와 Redis·Elasticsearch·선택적 RabbitMQ에 각 차트의 로컬 values와 검증용 values를 순서대로 적용한다. `smoke-<저장소>` 릴리스에서만 검증용 이미지와 1Gi 임시 PVC를 사용한다. [Qdrant 공식 차트](../../../official-charts/qdrant/integration-test/values.yaml)는 업무 검증용 클러스터에 1Gi 볼륨을 새로 만든다.

## 독립 실행

두 테스트는 서로의 클러스터나 실행 결과를 사용하지 않는다. 아래 명령은 `infrastructure/gitops` 기준이다. 전체 실행에는 Docker, kind, kubectl과 Helm이 필요하다.

- [업무 통합 테스트](../../../docs/msa-local.md)는 서비스 이미지와 테스트용 대역을 준비하고 `smoke_msa.py`를 실행한다. 상위 Kustomization은 평가 실행기를 제외한다.
- [평가 통합 테스트](../../../docs/evaluation-kubernetes.md#격리-kubernetes에서-실제-평가-실행-검증)는 `smoke_ops_bridge.py --evaluate --evaluation-runtime --report <새 파일>`로 실행한다. 자체 Ops·Core와 Compose 검증 데이터를 준비하고 [Prefect 공식 차트](../../../official-charts/prefect/integration-test/values.yaml)와 [실행기 Overlay](evaluation-runner/)를 사용한다. 서버는 복원한 `prefect` PVC를, 실행기는 `results` PVC를 사용한다. 정기 실행과 유료 AI 호출은 꺼 둔다.

클러스터 없이 배포 설정과 실행 절차를 검증할 때는 아래 두 명령을 각각 실행한다.

```sh
PYTHONPATH=../..:tests python -B -m unittest test_smoke_msa
PYTHONPATH=../..:tests python -B -m unittest test_smoke_evaluation_runtime
```

개인 kind 초기 실행은 기존 PVC 이름을 유지하기 위해 [별도 구성](../../../kind/qdrant/)을 사용한다. EKS와 로컬 Argo CD는 각각의 환경별 values를 계속 사용한다.
