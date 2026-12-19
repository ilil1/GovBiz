# 로컬 Kubernetes 클러스터 초기화

[kind/local.yaml](local.yaml)은 개발과 격리 검증에 사용할 클러스터를 구성한다.

- [로컬 개발](../applications/overlays/local/)과 [EKS 배포](../applications/overlays/eks/)는 각각의 Kustomize Overlay를 사용한다.
- 개인 kind 초기 실행은 [공식 Qdrant 차트의 로컬 설정](../official-charts/qdrant/local/values.yaml)으로 YAML을 생성해 최초 한 번만 설치한다. 새 PVC는 `qdrant-storage-qdrant-0`(10Gi)이다.
- 기존 StatefulSet은 다시 만들지 않는다. 시작 전후 PVC 이름·UID·PV와 시작 후 Pod의 `/qdrant/storage` 연결을 확인한다. 기존 `data-qdrant-0`도 그대로 사용한다. PVC만 남았거나 연결이 불분명하면 초기화를 중단한다.
- [격리 검증](../applications/overlays/integration-test/README.md)은 로컬 Overlay에 검증용 패치를 적용하고 각 저장소의 Helm 차트를 재사용한다.
- [평가 배포](../docs/evaluation-kubernetes.md)는 실행기 Base와 환경별 설정을 사용한다.
