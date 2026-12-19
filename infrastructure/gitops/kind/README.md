# 로컬 Kubernetes 클러스터 초기화

[kind/local.yaml](local.yaml)은 개발과 격리 검증에 사용할 클러스터를 구성한다.

- [로컬 개발](../applications/overlays/local/)과 [EKS 배포](../applications/overlays/eks/)는 각각의 Kustomize Overlay를 사용한다.
- 개인 kind 초기 실행은 [기존 Qdrant 리소스](qdrant/)와 볼륨 이름을 유지한다.
- [격리 검증](../applications/overlays/integration-test/README.md)은 로컬 Overlay에 검증용 패치를 적용하고 각 저장소의 Helm 차트를 재사용한다.
- [평가 배포](../docs/evaluation-kubernetes.md)는 실행기 Base와 환경별 설정을 사용한다.
