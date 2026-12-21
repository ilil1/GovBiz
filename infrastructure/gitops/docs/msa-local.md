# 로컬 MSA 격리 검증과 Kustomize 배포 검증

경로는 `infrastructure/gitops/` 기준입니다. 임시 kind 클러스터에서는 네 서비스의 통신과 복구를 확인합니다.
로컬 자동 배포 구성은 같은 저장소의 Kustomize Overlay와 Argo CD Application 생성 코드를 사용해 별도로 검사합니다.

## 배포 구성

- [서비스 구성](../scripts/local/bootstrap_apps.py)은 [로컬 Overlay](../applications/overlays/local/)의 리소스와 허용된 환경변수에 [검증용 설정](../applications/overlays/integration-test/)의 이미지·환경변수·Secret 참조를 적용한다. [테스트 실행 설정](../scripts/smoke/config/)에서 허용할 환경변수와 Secret 키를 지정한다. 기본 검증은 Ops 마이그레이션 Job을 포함하고 평가 실행기와 `ops-sync`는 제외한다. 동기화 검증은 별도로 실행한다.
- [저장소 구성](../scripts/local/bootstrap_data.py)은 MySQL 3개와 Redis·Elasticsearch·선택한 RabbitMQ에 각 저장소의 Helm 차트를 사용한다. 각 차트에 `environments/local/<저장소>/values.yaml`과 `environments/integration-test/values.yaml`을 순서대로 전달한다. 업무 통합 테스트의 Qdrant는 [공식 Helm 차트 검증 설정](../official-charts/qdrant/integration-test/values.yaml)을 사용한다. [개인 kind 초기 실행](../kind/README.md)은 동일한 공식 차트에 로컬 값을 적용하며 기존 설치의 PVC를 유지한다.
- 임시 kind에서는 `--disposable`로 저장소마다 1Gi의 독립 PVC를 요청한다. 기존 PVC를 입력하면 실행을 거부한다.
- [kind 설정](../kind/local.yaml)은 임시 클러스터와 개인 개발 클러스터에서 함께 사용한다.

격리 검증은 새 `govbiz-msa` 네임스페이스에 테스트용 서비스와 저장소를 준비한다.
PVC는 StatefulSet 삭제/축소 시 Retain이지만 **kind 클러스터 삭제는 그 안의 테스트 데이터도 삭제한다.**

## 실행 전 조건

Python 3.13 + `scripts/requirements.txt`, Helm 4.3.0, kubectl 1.36.4, kind 0.33.0,
Docker Engine을 사용한다. 새 cluster와 임시 kubeconfig를 만들며 현재 kubeconfig는 변경하지 않는다.
16GB PC에서는 기존 전체 Compose와 동시에 실행하지 않는다. 기존 GovBiz 컨테이너를 중지할 때는
사용자 승인과 복구 계획이 필요하며 `down -v`, volume prune 등으로 개발 데이터를 지우지 않는다.

**통합 저장소 루트**에서 이미지를 순차 빌드한다. 기존 태그는 덮어쓰지 않는다.

```bash
python infrastructure/scripts/build-msa-images.py \
  --tag msa-20260920-001 --output /tmp/govbiz-msa-images.json
```

그 다음 **같은 저장소의 `infrastructure/gitops/`**에서 실행한다.
출력 JSON 경로는 아직 없는 새 파일을 지정한다.

```bash
cd infrastructure/gitops
python -m pip install -r scripts/requirements.txt
python -B scripts/validation/check_msa.py
python -B scripts/smoke/smoke_msa.py \
  --images /tmp/govbiz-msa-images.json --report /tmp/govbiz-msa-report.json
```

도구가 PATH에 없다면 `--helm /검증된/helm`, `--kind /검증된/kind`를 지정한다.
이 검증은 실제 앱 이미지와 MySQL·Elasticsearch·Qdrant를 사용하되 공공 API·OpenAI는
로컬 HTTP 스텁만 사용한다. 사용자 `.env`, SMTP, 기존 데이터는 읽지 않는다.
테스트 Secret은 실행 시 생성하고 Git·결과 보고서에 값을 남기지 않는다.

## 검증 시나리오와 한계

1. Kubernetes API 서버의 strict dry-run과 실제 네 서비스 기동.
2. Catalog 내부 토큰 거절, 4개 제공처 42개 fixture 공고의 Core HTTP projection.
3. Core DB 자격 증명으로 Catalog DB 접근 시 실제 인증 거절.
4. AI 설정만 바꿨다가 복귀했을 때 다른 서비스 Pod UID 유지.
   이는 **설정 롤아웃**이며 새 AI 코드·이미지 버전을 검증한 것으로 표현하지 않는다.
5. Catalog 중단 시 Core의 이전 공개 공고 조회 유지.
6. Ops 테스트 테이블의 한글 데이터 dump·삭제·복원, DB Pod 재생성 후 PVC 유지.
   전체 운영 DB·시점 복구(PITR) 검증은 아니다.

Core·AI의 현재 readiness는 process health를 사용한다. Catalog와 Ops는 별도 DB readiness가 있다.
Core 의존성 readiness, 실제 CNI의 NetworkPolicy 집행, 모든 내부 API 인증, Ops 관리자 인증·업무,
장기 유료 작업의 Pod 종료/중복 실행, 부하·HPA·클라우드 배포는 아직 별도 작업이다.
replicas=1 및 Recreate는 중복 writer를 피하기 위한 초기 제한이며 잠깐의 중단을 허용한다.
로컬 Kubernetes에서 검증했다고 무중단·자동 수평 확장·실제 AI 품질을 보장하지 않는다.

## 로컬 Kustomize 배포 검증

[로컬 Overlay](../applications/overlays/local/kustomization.yaml)에서 웹·Core·Catalog·AI·Ops·평가 실행기를 렌더링한다.
[배포 코드](../scripts/release/local_release.py)는 검증한 이미지로 만든 Kustomize 구성을 배포 태그의 `release/`에 기록한다.
Argo CD의 `govbiz-local` Application 하나가 `govbiz-local/` 태그를 추적한다.

저장소의 `infrastructure/gitops/`에서 다음 명령을 실행한다.

```bash
python -B scripts/validation/check_kubernetes.py
PYTHONPATH=../.. python -B -m unittest discover -s tests -p 'test_check_kubernetes.py'
PYTHONPATH=../.. python -B -m unittest discover -s tests -p 'test_local_release.py'
```

CI는 로컬 Deployment 6개와 EKS Rollout 1개·Deployment 4개의 설정을 검사한다. 로컬은 프로젝트 권한과 자동 동기화 정책,
PreSync·PostSync 작업, AI 이미지 변경과 복원 시 다른 서비스의 Pod 템플릿이 유지되는지도 확인한다.
이 검증은 클러스터에 접속하지 않는다. 실제 동기화와 실행 상태 확인은 [로컬 자동 동기화 절차](local-auto-sync.md)를 따른다.
