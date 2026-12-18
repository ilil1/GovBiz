# Argo CD 구성 경계

EKS는 [업무 서비스와 실행기](../../../eks/argo-cd.md) 5개를 `govbiz-eks`에서 Kustomize로 관리합니다.
[데이터 저장소·외부 서비스](../../docs/platform-argo.md)는 별도 Helm Application, Gateway는 별도 Kustomize Application으로 관리합니다.
각각 환경별 전용 태그를 자동 추적합니다. Gateway는 EKS에서만 관리합니다.
로컬 업무 앱 자동 배포는 [로컬 자동 동기화](../../docs/local-auto-sync.md)의 `govbiz-local` 단일 Application을 사용합니다.
검증된 배포 태그를 자동 추적하고 앱 6개를 평가 접수 보호 hook과 함께 갱신합니다.

## 격리 검증과 개인 포크

[격리 검증용 Application](local/applications.yaml)은 임시 kind에서 Core·Catalog·AI·Ops를 각각 수동으로 동기화합니다.
[AppProject](local/project.yaml)는 대상 네임스페이스를 `govbiz-msa`로 제한하며 Deployment, Service, Job만 허용합니다.
[초기 설치 차트](../../bootstrap/charts/)에 [검증용 설정](../../bootstrap/environments/local-msa/)을 적용합니다.
차트에서 설정 파일까지의 상대 경로는 `../../environments/local-msa/<서비스>.yaml`입니다.

개인 포크용 [실행 도구](../../scripts/local/fork_cluster.py)는 저장소와 계정에 맞는 배포 설정을 생성합니다.
[포크 설정](../../bootstrap/environments/fork/)과 [개인 환경 실행 절차](../../docs/portfolio-gitops.md)를 확인합니다.

## 연결 전 통과 조건

1. 대상 로컬 클러스터와 전용 kubeconfig를 확인하고 기존 운영 컨텍스트를 사용하지 않는다.
2. 최소 서비스의 불변 이미지 digest, 상태 확인, 자원 제한, 격리된 검증 데이터를 준비한다.
3. manifests의 렌더링·스키마·정책 검증을 통과하고 읽을 Git 경로·revision을 원격에 확정한다.
4. 새 자동 환경은 위 자동 동기화 절차로 최초 인계한다. 기존 네 Application의 수동 전환 도구와 혼용하지 않는다.
5. 이미지 변경이 지정 서비스에만 적용되는지, 기존 버전 복귀·권한 제한·장애 복구를 확인한다.
6. 운영으로 전환할 때 같은 환경·서비스의 기존 SSM 등 배포 주체를 정리한다. 두 도구가 같은 대상을 갱신하지 않는다.

Argo CD는 Docker 이미지를 빌드하지 않고 GHCR의 최신 태그를 자동으로 선택하지 않는다.
이미지 발행·fork digest 선택은 별도 workflow가 담당한다. 개인 포크의 최초 opt-in 후에도
**upstream에 병합된 소스가 본인 원격 fork 기본 브랜치로 동기화되고 네 CI를 통과해야** 발행한다.
교육기관 GHCR에는 발행하지 않으며 개인 미병합 코드 push나 로컬 pull만으로도 발행하지 않는다.
다른 운영 환경은 별도로 승인하며 임의 환경을 자동 갱신하지 않는다.
프론트를 Vercel에 유지한다면 해당 배포는 이 디렉터리의 관리 대상이 아니다.

Git 저장소 읽기 자격 증명과 GHCR 이미지 공개 범위·pull 권한은 별개다. 실제 토큰·비밀번호·kubeconfig는 이 저장소에 넣지 않는다.

## 로컬 개발과 충돌 방지

기본 `up`은 개발 모드로 Helm을 로컬 렌더링해 적용하고 Argo가 서비스들을 관리하지 않는다.
`dev.py --watch`는 바뀐 소스만 로컬 빌드·kind에 적재한다. GitOps로 바꾸려면 watcher 종료와 `dev.py --restore`,
clean/pushed 설정·개인 release·읽기 인증 확인을 먼저 마친다. 반대로 `fork_cluster.py dev`는 자동 sync를 끄고,
진행 중인 operation이 없을 때만 Application을 orphan 삭제한다. 서비스·DB는 보존하고 Argo tracking만 제거한다.
실행 중인 sync가 있으면 작업이 끝날 때까지 멈추므로 컨트롤러와 로컬 watcher가 동시에 이미지를 바꾸지 않는다.

관련 문서: [전체 전환 설계](../../docs/msa-kubernetes-argocd-plan.md), [환경별 설정 기준](../../bootstrap/environments/README.md)
