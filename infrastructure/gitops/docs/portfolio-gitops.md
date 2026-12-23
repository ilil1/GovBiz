# 로컬 Kubernetes 실행 경로

| 목적 | 실행 방법 | 배포 입력 |
|---|---|---|
| 개발 중인 코드 확인 | `fork_cluster.py up --local-images <이미지 목록>` | 로컬 빌드 이미지와 서비스별 Base |
| 발행한 이미지 확인 | `fork_cluster.py up` | CI를 통과한 커밋의 Base와 GHCR 이미지 digest |
| 수동 동기화 계획 검토 | `deployment.py plan-gitops` | 공개 이미지와 커밋 SHA에 고정한 Base 및 Kustomize 패치 |
| Argo CD와 대시보드 설치 | [`fork_cluster.py argocd`](local-auto-sync.md#개인-kind에-argo-cd와-대시보드-설치) | 공식 Helm 차트와 로컬 values |
| 로컬 자동 동기화 | [로컬 Argo CD 설정](local-auto-sync.md) | 웹·업무 서비스·평가 실행기의 [로컬 Overlay](../applications/overlays/local/)와 배포 태그 |

[로컬 개발 안내](../../../docs/local-fork-development.md)에서 kind 클러스터를 초기화하고
[발행본 검증](image-promotion.md)에서 이미지와 CI 결과를 확인합니다.
`plan-gitops`는 계획을 출력하며 Application을 등록하거나 동기화하지 않습니다.

## 설정과 데이터

- [검증용 Overlay](../applications/overlays/integration-test/)와 [테스트 실행 설정](../scripts/smoke/config/)에 같은 커밋에서 검증된 GHCR 이미지와 digest를 메모리에서 적용합니다. 개인별 설정 파일을 Git에 저장하지 않습니다. Argo CD 배포 대상은 `local`과 `eks` 두 곳입니다.
- `.local/fork/`에는 로컬 설정, kubeconfig, 실행 기준 기록이 있습니다. 기존 환경에서 이 디렉터리를 삭제하지 마세요.
- 기존 수동 Argo 환경의 `status`와 `dev` 명령은 유지합니다. `dev`는 Application의 관리 권한을 해제하므로 상태 조회에는 `status`를 사용합니다.
- `credentials`는 관리 중인 환경의 `baseline.json`에 기록된 발행 실행과 이미지가 재검증된 경우에만 진행합니다.
  로컬 이미지로 실행한 환경에서는 GHCR 인증을 갱신할 필요가 없습니다.
