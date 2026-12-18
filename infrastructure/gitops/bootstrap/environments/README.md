# 초기 설치·복원·검증용 설정

서비스 Kustomize Base와 저장소 Helm 차트에 적용하는 설정입니다. 평가 복원은 [Prefect 복원 설정](evaluation/prefect-restore/)과 [실행기 Base](../../applications/base/evaluation-runner/)를 사용합니다. 업무 서비스의 자동 배포는 [로컬](../../applications/overlays/local/)과 [EKS](../../applications/overlays/eks/) Overlay에서 관리합니다.

| 디렉터리 | 사용처 |
| --- | --- |
| [local-msa](local-msa/) | 임시 kind에서 서비스별 Kustomize 구성 및 저장소 Helm 렌더링·실행 검증 |
| [in-cluster](in-cluster/README.md) | 클러스터 내부 주소와 기존 데이터 볼륨 연결 |
| [evaluation](evaluation/) | Prefect Server와 평가 실행기 초기 설치·복원 |
| [portfolio](portfolio/) | 개인 포크용 설정 생성 시 기본값과 이미지 교체 전 안전 조건 검증 |
| [fork](fork/) | 검증된 개인 포크 이미지와 발행 기록 |

실제 Secret 값, kubeconfig, 개인 개발 상태는 Git에 저장하지 않습니다.
개인 포크는 [개발 환경 안내](../../../../docs/local-fork-development.md), Argo CD는 [로컬 설정](../../docs/local-auto-sync.md)을 따릅니다.
