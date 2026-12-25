# EKS Core·AI 품질 기반 배포와 MySQL 시점 복구

## 최초 설치 전

시드니의 빈 `govbiz-eks` 클러스터를 대상으로 한다. 기존 Core 또는 AI Deployment가 있으면 설치를 중단한다. 같은 Service에 두 컨트롤러가 만든 Pod를 동시에 연결하지 않도록 기존 클러스터에서는 전환 계획을 먼저 수립한다. 기존 로컬 Deployment와 로컬 MySQL 설정은 유지한다.

1. [Terraform](../terraform/README.md) 적용 후 [EBS CSI 및 Pod Identity 에이전트](../terraform/identity.tf)가 활성 상태인지 확인한다. 노드에서 공개 이미지 저장소, EKS Auth 및 S3에 연결할 수 있어야 한다.
2. [백업 설정](../terraform/archive.tf)은 시드니 계정의 비공개 S3와 쓰기·복원용 Pod Identity를 함께 만든다. 저장소 루트에서 아래 명령으로 실제 버킷 이름과 소유자를 확인한다.

```sh
bucket="$(terraform -chdir=infrastructure/eks/terraform output -raw archive_bucket)"
aws s3api head-bucket --bucket "$bucket" --expected-bucket-owner "$AWS_ACCOUNT_ID" --region ap-southeast-2
```

3. [최초 설치](bootstrap.md)의 설치 명령을 실행한다. [bootstrap.py](../scripts/bootstrap.py)는 S3 버킷 소유자, 에이전트와 [Pod Identity 연결](https://docs.aws.amazon.com/eks/latest/userguide/pod-identities.html) 두 개를 확인한다. Argo CD를 통해 Argo Rollouts v1.8.3의 동기화를 확인하고, 플랫폼 준비 후 Prometheus를 기동한 다음 업무 앱을 등록한다. 업무 앱 준비 후 백업 CronJob을 등록한다. 일반 서비스 배포는 이 설치 단계를 실행하지 않는다.
4. 각 DB의 첫 전체 백업과 다음 증분 업로드를 확인한다. CronJob 등록만으로 백업 성공을 판단하지 않는다. S3 저장·요청 비용, 백업용 gp3 볼륨 50Gi 3개, 복구 시 별도 볼륨과 노드 여유 공간을 고려한다.

## Argo Rollouts 설치와 보존 정책

- [전용 Application](../../gitops/argocd/applications/eks/platform/argo-rollouts/govbiz-argo-rollouts.yaml)은 [Argo 공식 차트](https://github.com/argoproj/argo-helm/tree/argo-rollouts-2.40.5/charts/argo-rollouts) 2.40.5와 `deploy/eks/argo-rollouts/2.40.5` 브랜치의 [EKS values](../../gitops/official-charts/argo-rollouts/eks/values.yaml)를 함께 읽는다. 설치 도구가 [Terraform](../terraform/argocd/)으로 준비한 `govbiz-gitops`에 AppProject·Application을 등록하고 Argo CD가 서버 측 적용으로 리소스를 관리한다.
- 설치 도구는 배포 검증용 RBAC 동기화 이후, 최초 배포 워크플로 호출 전에 차트 버전과 Git 리비전, Succeeded·Synced·Healthy, CRD 5개의 Established 상태와 컨트롤러 준비를 확인한다. 등록이 중단되면 같은 설치 입력으로 재시도한다.
- 컨트롤러 1개는 Argo CD와 함께 [관측 노드를 우선](autoscaling.md#관측-노드-우선-배치)한다. 재배치 중에는 Canary 분석과 배포 제어가 잠시 지연될 수 있다. 기존 계정과 메트릭 서비스 `argo-rollouts-metrics:8090`을 유지한다. 기존 권한과 일치하도록 Contour·Gloo Platform·Gateway API 권한을 끈다. 자동 동기화는 최대 5회 재시도하고 prune과 selfHeal은 끈다. CRD에는 Helm의 keep과 Argo CD의 Prune=false,Delete=false를 설정한다. 직접 삭제까지 차단하는 정책은 아니다.
- 기존 직접 설치본은 Deployment의 변경 불가능한 selector가 다르다. 최초 등록 전에 아래 명령으로 기존 소유자를 확인한다. 동일 이름의 관리 밖 리소스가 있으면 설치를 중단한다. 실행 중인 컨트롤러나 CRD를 자동으로 삭제하거나 인수하지 않는다. 기존 직접 설치본의 전환은 별도 작업으로 취급한다.
- 이후 `platform-publish`는 필수 CI를 통과한 커밋에서 차트 디렉터리 변경이 있을 때 전용 브랜치를 갱신한다. 자동 동기화 범위는 고정된 차트 버전의 설정 변경이다. 차트 업그레이드에는 잠금 파일, CI 검증용 원본 패키지, 발행 브랜치와 등록된 Application의 버전 변경이 함께 필요하다. kind와 로컬 개발 경로는 기존 구성을 사용한다.

```sh
kubectl -n govbiz-gitops get application govbiz-argo-rollouts
kubectl -n govbiz-gitops get deployment argo-rollouts -o yaml
kubectl get crd rollouts.argoproj.io analysisruns.argoproj.io analysistemplates.argoproj.io clusteranalysistemplates.argoproj.io experiments.argoproj.io
```

## Core·AI 배포 판정

[Core](../../gitops/applications/overlays/eks/core-service/)와 [AI](../../gitops/applications/overlays/eks/ai-service/)의 EKS Overlay에서만 Deployment를 Rollout으로 변환한다. HPA는 CPU 60% 목표와 2~3개 범위를 유지한다. 최초 설치는 비교할 이전 버전이 없어 바로 안정 버전이 된다. 이후 Pod 템플릿 변경 시 다음 순서로 진행한다.

1. 새 버전의 목표 Pod 비중을 33%로 설정한다. 두세 개 중 한 개가 후보가 된다. 별도 트래픽 라우터가 없어 실제 요청 비율은 달라질 수 있다.
2. 공용 [Prometheus](../../gitops/official-charts/prometheus/eks/values.yaml)가 준비된 Pod에서 10초마다 누적 건수를 수집한다. Grafana와 Argo Rollouts가 `http://core-prometheus.govbiz-observability.svc:9090`을 조회한다. `govbiz-msa` Pod의 수집 작업을 `core`와 `ai`로 구분한다. 요청 본문과 사용자 식별 정보는 포함하지 않는다. 임시 저장소에 최대 6시간 보관한다.
3. 180초 대기 후 [Core 분석](../../gitops/applications/overlays/eks/core-service/analysis.yaml)과 [AI 분석](../../gitops/applications/overlays/eks/ai-service/analysis.yaml)은 각 서비스의 후보 해시만 골라 최근 150초를 한 번 평가한다. 요청 증가량 추정치가 20건 이상이고 5xx·응답 완료 전 예외 비율과 지연 비율이 각각 5% 이하여야 승격한다. 수집 실패나 표본 부족도 승격을 막는다. 트래픽이 적으면 정상 버전도 중단될 수 있다.
4. 실패하면 Rollouts가 후보 배포를 중지하고 안정 버전으로 복귀한다. [배포 스크립트](../scripts/gitops.py)가 실패 리비전 및 직전 정상 기록을 확인하고 기존 Git 복구 태그 절차로 이미지와 설정을 되돌린다. 복구 성공 후에도 원래 배포는 실패로 남고 웹 전환을 막는다. 승격 후 장기 감시나 DB 변경 취소는 포함하지 않는다.

### Grafana에서 배포 전후 비교

[Grafana 접속 및 비교 절차](../../gitops/docs/grafana.md)에 따라 Core와 AI의 Pod 템플릿 해시별 오류율, 지연율, 평균 응답 시간, 요청 수를 조회한다. 평균은 각 서비스의 `duration_seconds_total` 증가량을 요청 증가량으로 나눈 값이며 승격 조건에는 포함하지 않는다. 대시보드는 기존 Prometheus를 조회하며 분석 쿼리와 롤백 경로를 변경하지 않는다.

### 요청별 지연 기준

| 수집 경로 | 집계 대상 | 지연 판정 |
| --- | --- | --- |
| Core `/internal/core-metrics` | 동기 API 요청에서 OPTIONS와 상태 확인 제외 | 2초 초과 |
| AI `/internal/ai-metrics` | Gov 에이전트, 도우미, 공고 검색·근거 답변·대화 해석 | 25초 초과 |
| AI 동일 경로 | 추천 순위 산정 | 45초 초과 |
| AI 동일 경로 | 조합 검토 | 65초 초과 |

[AI 집계 코드](../../../backend/ai-service/app/canary_metrics.py)는 지정된 POST 요청만 집계한다. 상태 확인, 색인 유지보수, 문서 생성은 제외한다. AI 지연 기준은 Core의 기본 읽기 제한(검색 30초, 일반 35초, 추천 55초, 조합 검토 75초)을 고려한 초기값이다. 운영 분포를 측정해 조정한다. HTTP 200으로 반환된 답변의 사실성이나 모델 사용 비용은 이 판정에 포함하지 않는다.

Prometheus는 [전용 Application](../../gitops/argocd/applications/eks/platform/prometheus/)이 공식 차트와 Git의 수집 설정을 동기화한다. 수집 설정을 바꾸면 ConfigMap이 Pod에 반영된 뒤 Prometheus가 파일을 다시 읽는다. [설치 순서와 기존 환경 전환](../../gitops/docs/prometheus.md)을 참고한다. 기존 AI Deployment를 운영 중이면 일괄 배포를 중단하고 전환 일정을 잡는다. 기존 AI AppProject의 Rollout·AnalysisTemplate 허용, 배포 역할의 Rollout 조회 권한, Prometheus의 AI 수집 설정을 먼저 확인한다. 기존 Deployment를 자동 삭제하지 않는다. 이전 정상 Rollout이 없는 최초 전환은 Git 자동 복구의 기준이 없으므로 별도 점검이 필요하다.

```sh
kubectl -n govbiz-msa get rollouts,analysistemplates,analysisruns
kubectl -n govbiz-msa get cronjobs,jobs
aws s3 ls "s3://govbiz-eks-mysql-$(aws sts get-caller-identity --query Account --output text)-ap-southeast-2/mysql/core/" --recursive
```

## 백업과 장애 대응

[백업 작업](../../gitops/reliability/eks/backup.yaml)은 Core·Catalog·Ops 순서로 매시 0·3·6분부터 각각 10분 간격으로 실행한다. 같은 DB의 이전 작업이 끝나지 않으면 건너뛴다. 기존 root Secret을 MySQL Shell에 전달해 TLS로 접속한다. 전체 덤프에는 사용자 인증 관련 정보도 포함될 수 있으므로 백업 접근 권한을 제한한다.

- UTC 날짜가 바뀌면 직전 체인의 로그를 먼저 보관하고 새 일관된 전체 덤프를 생성한다. 이후에는 [바이너리 로그](https://dev.mysql.com/doc/mysql-shell/9.5/en/mysql-shell-utilities-dump-binlogs.html)를 이어서 저장한다. DB별 증분 기록은 독립적이다.
- 임시 PVC에서 암호화된 버전 관리 S3 버킷의 `mysql/<서비스>/<UTC 날짜>/`로 전송하고 마지막에 `uploaded` 시각을 기록한다. 쓰기·복구 권한을 분리한다. 현재 객체는 35일 후 만료하고 이전 버전은 이전 버전이 된 날부터 35일 후 만료한다. 스택 삭제 시 버킷은 유지한다.
- 최신 복구 가능 지점은 업로드에 성공한 로그까지다. 10분은 실행 간격이며 최대 손실 시간을 보장하지 않는다. 실패하면 Job 로그, S3 접근, PVC 여유 공간과 원본 로그 만료 여부를 확인한다. 원본 보존 설정은 7일이다. 로그가 끊겼다면 기존 체인을 보존하고 새 전체 백업을 확보한 뒤 복구 가능 구간을 다시 확인한다.

## 삭제 직전으로 복원

운영 쓰기를 중지하고 손상 직전의 **마지막 정상 트랜잭션 GTID**를 바이너리 로그에서 확인한다. 시간 문자열 대신 원본 서버 UUID와 트랜잭션 번호를 사용한다. 복원할 GTID보다 앞선 전체 백업과 해당 GTID가 포함된 로그가 같은 날짜 폴더에 있어야 한다. 다음은 예시이며 실제 날짜와 GTID로 교체한다.

```sh
python3 infrastructure/eks/scripts/restore_mysql.py \
  "$(aws sts get-caller-identity --query Account --output text)" core \
  2026-01-23 abababab-3333-4444-5555-aaaaaaaaaaaa:94
```

[복구 도구](../scripts/restore_mysql.py)는 `core`, `catalog`, `ops` 중 하나를 새 `restore-*` Pod와 50Gi PVC에 복원한다. 다운로드용 임시 디스크도 확보한다. [복원 코드](../../gitops/reliability/eks/mysql.py)는 빈 인스턴스에 전체 덤프를 적재하고 [stopAfter](https://dev.mysql.com/doc/mysql-shell/9.5/en/mysql-shell-utilities-load-binlogs.html)까지 재생한다. 대상 GTID 포함, 다음 번호 미포함 및 업무 테이블 존재를 검사한다. 실패하면 동일한 대상에 재시도하지 않고 새 이름으로 다시 실행한다.

운영 Service와 PVC는 변경하지 않는다. 복구 후 업무 데이터, DB 간 정합성, 애플리케이션 계정 권한을 확인한다. 전체 덤프의 사용자 계정은 자동 복원하지 않는다. 전환은 관리자가 별도로 결정한다. 검증 후 출력된 이름에 해당하는 Job·Pod·Service·Secret·PVC와 Retain 정책으로 남는 PV·EBS를 점검한다.

## 검증 범위

[AI Canary 실증](../../gitops/docs/ai-canary.md)은 운영용 AI 분석 쿼리와 지표 수집 코드를 격리된 kind에서 실행한다. [Core 실증](../../gitops/docs/core-canary.md)과 별도 실행할 수 있다.

저장소 루트에서 `python3 infrastructure/gitops/tests/eks-quality.py`로 PromQL을, `bash infrastructure/gitops/tests/eks-mysql.sh`로 격리된 Docker MySQL 8.4 두 대의 실제 삭제 직전 복원을 검사한다. EKS에서는 별도로 후보의 AnalysisRun, 복구 태그, 실제 S3 전송과 새 PVC 복원을 확인해야 한다.
