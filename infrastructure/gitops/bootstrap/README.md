# 로컬 초기 실행과 격리 검증

| 경로 | 쓰임새 |
| --- | --- |
| [kind](kind/local.yaml) | 개발과 격리 검증에 사용하는 로컬 Kubernetes 클러스터 구성 |
| [smoke](smoke/) | 임시 저장소, 로컬 이미지, 외부 호출 제한과 검증용 Secret 참조 |

## 서비스 설정을 읽는 순서

1. [로컬 Overlay](../applications/overlays/local/)를 Kustomize로 렌더링한다. [서비스별 Base](../applications/base/)와 로컬 패치에서 합쳐진 CPU·메모리 설정을 사용한다.
2. 서비스별 `smoke/*.yaml`의 `inheritEnv`에 적은 일반 환경변수만 가져온다. `env`에 지정한 값과 검증용 Secret 참조를 적용한다. 운영 키 값은 읽지 않는다.
3. 격리 검증은 OpenAI 대역을 사용한다. 로컬 개발과 GHCR 초기 실행은 [registry.yaml](smoke/registry.yaml)의 외부 호출 차단 주소와 공고 동기화 간격을 적용한다. 로컬 이미지는 지정한 태그를 사용하고 GHCR 이미지는 동일 커밋에서 검증한 발행 증빙으로 저장소와 digest를 결정한다. 파일의 예시 digest는 오프라인 검증용이다.
평가 배포는 [평가 실행기 Base](../applications/base/evaluation-runner/)와 [평가 배포 절차](../docs/evaluation-kubernetes.md)를 사용한다. 임시 DB는 기존 PVC를 연결할 수 없다.

[로컬 자동 배포](../docs/local-auto-sync.md)와 [EKS 자동 배포](../applications/overlays/eks/)는 각 환경의 Overlay를 사용한다. 신규 EKS의 Prefect 설치는 공식 Helm 차트를 사용한다.
