# Qdrant · Prefect Server · Langfuse

각 디렉터리에 제품 배포처에서 받은 `.tgz` 원본, URL·버전·SHA-256을 담은 `chart.lock.yaml`,
공개 설치 옵션 `values.yaml`을 보관합니다. 운영 값과 기존 PVC 이름은 클러스터별 Application에 둡니다.

| 제품 | 배포처 | 차트 라이선스 |
|---|---|---|
| [Qdrant](qdrant/chart.lock.yaml) | [qdrant/qdrant-helm](https://github.com/qdrant/qdrant-helm) | [Apache 2.0](LICENSE-Apache-2.0) |
| [Prefect Server](prefect/chart.lock.yaml) | [PrefectHQ/prefect-helm](https://github.com/PrefectHQ/prefect-helm) | [Apache 2.0](LICENSE-Apache-2.0) |
| [Langfuse](langfuse/chart.lock.yaml) | [공식 문서](https://langfuse.com/self-hosting/deployment/kubernetes-helm)가 안내하는 [커뮤니티 관리 저장소](https://github.com/langfuse/langfuse-k8s) | [MIT](LICENSE-Langfuse) |

[배포 코드](../scripts/official_charts.py)는 검증한 패키지에서 배포용 차트를 만들고 기존 환경을 보존하는
[Helm 템플릿](_govbiz.tpl)을 추가합니다. 원본 워크로드와 Service 템플릿의 출력에 설치 시 확인한 필드 차이를
적용하고, 설치 범위 밖의 객체와 테스트 훅을 제외합니다. Argo CD가 읽는 폴더는 각 제품의 배포 태그에 있는
`release/official/<프로필>/`입니다. [전환 절차와 동기화 범위](../docs/platform-argo.md)를 참고하세요.
