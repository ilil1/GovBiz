# 배포 브랜치와 배포 PR 제거

과거 팀 프로젝트에서 사용한 `deploy/fork` 브랜치, 후보 PR, 승인 검사와 전용 Argo CD 설치 명령은 제거했습니다.
이전 브랜치의 스냅샷을 생성하거나 원격에서 다시 가져오지 않습니다.

## 현재 배포 입력

- **로컬 개발**은 [kind 실행 도구](../scripts/local/fork_cluster.py)로 로컬 이미지 또는 검증된 GHCR 발행본을 실행합니다.
- **발행본 검증**은 [발행 입력 모듈](../scripts/release/publication_inputs.py)이 검증한 커밋의 서비스별 Base에 이미지와 실행 설정을 적용합니다.
  임시 디렉터리에서 Kustomize 결과와 비교하며 별도의 포크 Overlay를 저장하지 않습니다.
- **수동 검토**는 [배포 계획 도구](../scripts/release/deployment.py)가 동일한 소스 SHA와 서비스별 패치를 사용합니다. 자동 동기화는 꺼져 있습니다.
- **자동 배포**는 [로컬 배포 태그](local-auto-sync.md)와 [EKS Overlay](../applications/overlays/eks/)를 각 환경의 설정에 따라 사용합니다.

기존 클러스터 조회·백업과 [로컬 개발 설정](portfolio-gitops.md)은 유지합니다.
발행에 필요한 소스·CI·이미지 검증은 [이미지 발행 안내](image-promotion.md)를 따릅니다.
