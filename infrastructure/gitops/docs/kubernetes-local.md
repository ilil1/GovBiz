# 로컬 Kubernetes 구성과 검증

평소 개발은 [Docker Compose](../../README.md) 또는 [개인 포크의 kind 환경](../../../docs/local-fork-development.md)을 사용합니다.
로컬 Kubernetes 자동 배포는 [로컬 Overlay](../applications/overlays/local/kustomization.yaml)를 읽습니다.
EKS와 같은 업무 서비스 4개와 평가 실행기에 로컬 웹을 추가합니다.

## 클러스터 없이 확인하기

저장소 루트에서 Python 3.13, Helm 4.3.0, kubectl과 [검증 의존성](../scripts/requirements.txt)을 준비합니다.

```bash
cd infrastructure/gitops
kubectl kustomize applications/overlays/local
python -B scripts/validation/check_kubernetes.py
helm template govbiz-data-ops-mysql charts/govbiz-mysql --namespace govbiz-msa \
  -f charts/govbiz-mysql/environments/local/ops-mysql/values.yaml
```

검증 스크립트는 로컬과 EKS 설정을 각각 임시 디렉터리에 복사한 뒤 검증용 이미지 digest를 넣고 실제 발행 코드로 렌더링합니다.
Ops API와 동기화 컨테이너의 설정, 마이그레이션 Job, Secret 참조, 평가 결과 PVC와 네트워크 정책 등을 확인합니다.
이 검사는 클러스터 리소스를 만들거나 기존 볼륨에 접근하지 않습니다.

## 실행 경로

- [로컬 Argo CD 자동 동기화](local-auto-sync.md)에서 배포 태그와 동기화 절차를 확인합니다.
- [격리된 MSA 실행 검증](msa-local.md)은 임시 kind 클러스터와 초기 설치용 차트를 사용합니다.
- [초기 Ops 단독 검증 기록](kubernetes-validation-20260919.md)은 당시 커밋에 대한 기록입니다. 현재 Ops 설정은 [공통 리소스](../applications/base/ops-service/)와 [로컬 패치](../applications/overlays/local/ops-service/)에서 관리합니다.
