# EKS Core·AI 품질 기반 배포와 MySQL 시점 복구

## 최초 설치 전

시드니의 빈 `govbiz-eks` 클러스터를 대상으로 한다. 기존 Core 또는 AI Deployment가 있으면 설치를 중단한다. 같은 Service에 두 컨트롤러가 만든 Pod를 동시에 연결하지 않도록 기존 클러스터에서는 전환 계획을 먼저 수립한다. 기존 로컬 Deployment와 로컬 MySQL 설정은 유지한다.

1. [Terraform](../terraform/README.md) 적용 후 [EBS CSI 및 Pod Identity 에이전트](../terraform/identity.tf)가 활성 상태인지 확인한다. 노드에서 공개 이미지 저장소와 EKS Auth에, 백업 Pod에서 시드니 리전의 AWS STS와 S3에 연결할 수 있어야 한다.
2. [백업 설정](../terraform/archive.tf)은 시드니 계정의 비공개 S3와 쓰기·복원용 Pod Identity를 함께 만든다. 저장소 루트에서 아래 명령으로 실제 버킷 이름과 소유자를 확인한다.

```sh
bucket="$(terraform -chdir=infrastructure/eks/terraform output -raw archive_bucket)"
aws s3api head-bucket --bucket "$bucket" --expected-bucket-owner "$AWS_ACCOUNT_ID" --region ap-southeast-2
```

3. [최초 설치](bootstrap.md)의 설치 명령을 실행한다. [bootstrap.py](../scripts/bootstrap.py)는 S3 버킷 소유자, 에이전트와 [Pod Identity 연결](https://docs.aws.amazon.com/eks/latest/userguide/pod-identities.html) 두 개를 확인한다. Argo CD를 통해 Argo Rollouts v1.8.3의 동기화를 확인하고, 플랫폼 준비 후 Prometheus를 기동한 다음 업무 앱을 등록한다. 업무 앱과 평가 실행기가 준비되면 [백업 AppProject와 Application](../../gitops/argocd/applications/eks/mysql-backup/)을 등록한다. 이후에는 Argo CD가 백업 설정을 동기화한다.
4. 각 DB의 첫 전체 백업과 다음 증분 업로드를 확인한다. CronJob 등록만으로 백업 성공을 판단하지 않는다. S3 저장·요청 비용, 백업용 gp3 볼륨 50Gi 3개, 복구 시 별도 볼륨과 노드 여유 공간을 고려한다.

## Argo Rollouts 설치와 보존 정책

- [전용 Application](../../gitops/argocd/applications/eks/platform/argo-rollouts/govbiz-argo-rollouts.yaml)은 [Argo 공식 차트](https://github.com/argoproj/argo-helm/tree/argo-rollouts-2.40.5/charts/argo-rollouts) 2.40.5와 `deploy/eks/argo-rollouts/2.40.5` 브랜치의 [EKS values](../../gitops/official-charts/argo-rollouts/eks/values.yaml)를 함께 읽는다. 설치 도구가 [Terraform](../terraform/argocd/)으로 준비한 `govbiz-gitops`에 AppProject·Application을 등록하고 Argo CD가 서버 측 적용으로 리소스를 관리한다.
- 설치 도구는 배포 검증용 RBAC 동기화 이후, 최초 배포 워크플로 호출 전에 차트 버전과 Git 리비전, Succeeded·Synced·Healthy, CRD 5개의 Established 상태와 컨트롤러 준비를 확인한다. 등록이 중단되면 같은 설치 입력으로 재시도한다.
- 컨트롤러 1개는 Argo CD와 함께 [관측 노드를 우선](autoscaling.md#관측-노드-우선-배치)한다. 재배치 중에는 Canary 분석과 배포 제어가 잠시 지연될 수 있다. 기존 계정과 메트릭 서비스 `argo-rollouts-metrics:8090`을 유지한다. 자동 동기화는 최대 5회 재시도하고 prune과 selfHeal은 끈다. CRD에는 Helm의 keep과 Argo CD의 Prune=false,Delete=false를 설정한다. 직접 삭제까지 차단하는 정책은 아니다.
- Core·AI는 Prometheus로 분석한다. 컨트롤러의 ClusterRole은 Secret 권한과 외부 트래픽 라우터 권한을 부여하지 않는다. [v1.8.3 컨트롤러](https://github.com/argoproj/argo-rollouts/blob/v1.8.3/cmd/rollouts-controller/main.go)는 알림을 쓰지 않아도 시작할 때 알림용 Secret 하나를 이름으로 지정해 감시한다. `govbiz-gitops`의 Role에서 `argo-rollouts-notification-secret`만 `list`·`watch`하도록 허용한다. 빈 Secret은 생성하지 않는다. 업무 네임스페이스의 Secret을 참조하는 분석이나 자체 알림 설정을 추가하려면 권한을 별도로 검토한다.
- 기존 Helm 설치를 전환할 때는 차트 설정을 발행하기 전에 [Rollouts AppProject](../../gitops/argocd/projects/eks/argo-rollouts/govbiz-argo-rollouts.yaml)의 Role·RoleBinding 허용과 Secret 제외를 기존 프로젝트에 반영한다. 설치 도구는 기존 등록을 덮어쓰지 않는다. 동기화 후 컨트롤러 준비 상태와 Core·AI Canary의 승격·복구를 확인한다. 자동 삭제가 꺼져 있으므로 이전의 빈 알림 Secret과 `argo-rollouts-aggregate-to-*` 역할은 소유자와 사용처를 확인해 별도로 정리한다.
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
kubectl -n govbiz-gitops get application govbiz-mysql-backup
kubectl -n govbiz-msa get cronjobs,jobs,pvc
aws s3 ls "s3://govbiz-eks-mysql-$(aws sts get-caller-identity --query Account --output text)-ap-southeast-2/mysql/core/" --recursive
```

## 백업과 장애 대응

### MySQL 정기 백업의 GitOps 관리

[공통 CronJob](../../gitops/reliability/base/cronjob.yaml)과 [백업용 PVC](../../gitops/reliability/base/pvc.yaml)를 [EKS Overlay](../../gitops/reliability/overlays/eks/)에서 DB별로 구성한다. Argo CD는 `govbiz-msa`에 이 설정을 동기화한다. Kubernetes는 각 CronJob의 일정에 따라 백업 Pod를 실행한다.

| DB | CronJob과 백업용 PVC 이름 | 매시 실행 시각 | 기존 Secret |
| --- | --- | --- | --- |
| [Core](../../gitops/reliability/overlays/eks/core/kustomization.yaml) | `core-mysql-archive` | 00·10·20·30·40·50분 | `core-mysql-runtime` |
| [Catalog](../../gitops/reliability/overlays/eks/catalog/kustomization.yaml) | `catalog-mysql-archive` | 03·13·23·33·43·53분 | `catalog-mysql-runtime` |
| [Ops](../../gitops/reliability/overlays/eks/ops/kustomization.yaml) | `ops-mysql-archive` | 06·16·26·36·46·56분 | `ops-mysql-runtime` |

- 최초 설치 시 같은 설치가 관리하는 기존 리소스와 백업용 PVC 3개를 제자리에서 사용한다. 설치 ID가 다르거나 소유자를 확인할 수 없거나 다른 Application이 추적 중이면 등록을 중단한다. `govbiz-ebs-gp3`·`ReadWriteOnce`·50Gi 조건과 볼륨 상태도 검사한다. 동기화가 끝나면 실제 추적 ID를 확인한다.
- 이후 [플랫폼 발행 도구](../../gitops/scripts/release/platform_release.py)는 필수 CI를 통과한 main에서 `infrastructure/gitops/reliability/`가 달라졌을 때 `deploy/eks/mysql-backup` 브랜치를 갱신한다. [전용 Application](../../gitops/argocd/applications/eks/mysql-backup/govbiz-mysql-backup.yaml)은 동기화 실패 시 최대 5회 재시도한다. 자동 삭제와 selfHeal은 끈다. PVC에는 `Prune=false,Delete=false`도 적용한다.
- [백업·복원 스크립트](../../gitops/reliability/overlays/eks/mysql.py)나 [삭제 탐색 스크립트](../../gitops/reliability/overlays/eks/deletions.py)가 변경되면 Kustomize가 새 이름의 불변 ConfigMap을 만든다. 진행 중인 작업은 기존 파일을 계속 사용한다. 이전 ConfigMap은 [IgnoreExtraneous](https://argo-cd.readthedocs.io/en/stable/user-guide/compare-options/)로 동기화 상태 계산에서 제외하며, 정리 전 백업·복구 작업의 참조를 확인한다.
- 같은 DB의 이전 작업이 끝나지 않으면 해당 회차를 건너뛴다. MySQL Shell은 기존 Secret의 `MYSQL_ROOT_PASSWORD`로 TLS 연결을 사용한다. 전체 덤프에 사용자 인증 관련 정보가 포함될 수 있어 백업 접근 권한을 제한한다.
- 업로드 컨테이너는 `mysql-archive` Pod Identity로 [STS GetCallerIdentity](https://docs.aws.amazon.com/cli/latest/reference/sts/get-caller-identity.html)를 호출해 계정 번호를 확인한다. 조회에 실패하거나 12자리 숫자가 아니면 업로드를 중단한다. 버킷은 `govbiz-eks-mysql-<계정 번호>-ap-southeast-2`이고 복구 Job은 읽기 전용 `mysql-restore`를 사용한다.

### 전체 백업과 변경 로그

- UTC 날짜가 바뀌면 직전 체인의 로그를 먼저 보관하고 새 일관된 전체 덤프를 생성한다. 이후에는 [바이너리 로그](https://dev.mysql.com/doc/mysql-shell/9.5/en/mysql-shell-utilities-dump-binlogs.html)를 이어서 저장한다. DB별 증분 기록은 독립적이다.
- DB별 백업용 PVC에서 암호화된 버전 관리 S3 버킷의 `mysql/<서비스>/<UTC 날짜>/`로 전송하고 마지막에 `uploaded` 시각을 기록한다. 쓰기·복구 권한을 분리한다. 현재 객체는 35일 후 만료하고 이전 버전은 이전 버전이 된 날부터 35일 후 만료한다. 스택 삭제 시 버킷은 유지한다.
- 최신 복구 가능 지점은 업로드에 성공한 로그까지다. 10분은 실행 간격이며 최대 손실 시간을 보장하지 않는다. 실패하면 Job 로그, S3 접근, PVC 여유 공간과 원본 로그 만료 여부를 확인한다. 원본 보존 설정은 7일이다. 로그가 끊겼다면 기존 체인을 보존하고 새 전체 백업을 확보한 뒤 복구 가능 구간을 다시 확인한다.

## 삭제 직전으로 복원

[복구 도구](../scripts/restore_mysql.py)는 시드니 EKS에서 격리된 MySQL 인스턴스를 만든다. 공고 삭제 사고는 **삭제 시각과 건수**로 복원 시점을 고를 수 있다. 별도 DB에 복원한 뒤 [선택한 트랜잭션 단위](#선택한-삭제-트랜잭션-일괄-복구) 또는 [개별 공고 단위](#삭제된-공고만-선택-복구)로 운영 DB 반영을 승인한다. 전체 DB 전환을 검토할 때는 운영 쓰기를 중지한다.

저장소 루트에서 Argo CD에 동기화된 백업 리비전을 사용한다. PyYAML이 설치된 Python, AWS CLI, kubectl이 필요하다. AWS 계정과 `govbiz-mysql-backup`의 불변 ConfigMap 소유권·내용을 확인한다. 버전이 다르면 조회 Pod나 복구용 리소스를 만들기 전에 중단한다.

### 공고 삭제 시각과 건수로 선택하기

1. `core` 또는 `catalog`와 S3의 **UTC 백업 폴더 날짜**를 지정한다. 예를 들어 한국 시간 1월 24일 오전 1시는 UTC 1월 23일이다. 일별 전체 백업을 교체한 경계에서는 전날 폴더의 마지막 증분 로그도 확인한다. 아래 계정과 날짜는 예시다.

```bash
account='123456789012'
python3 infrastructure/eks/scripts/restore_mysql.py "$account" core 2026-01-23 --list-deletions
```

2. 목록만 확인할 때는 위 명령으로 끝난다. 바로 선택하려면 아래 명령만 실행해도 된다. **현재 표시된 목록**의 번호를 입력한다. Enter만 누르면 취소한다. 빈 목록, 잘못된 번호, 불완전한 조회 결과로는 복구용 Secret이나 PVC를 만들지 않는다.

```bash
python3 infrastructure/eks/scripts/restore_mysql.py "$account" core 2026-01-23 --select-deletion
```

```text
번호  삭제 커밋 시각 (한국 시간)       공고 삭제 건수
   1  2026-01-23 10:00:00.325976  150건
   2  2026-01-23 10:00:00.359228  1건
삭제 직전 상태를 별도 DB에 복원할 번호를 입력하세요 (Enter로 취소) 1
```

3. 예시에서 1번을 선택하면 150건을 지운 **트랜잭션 전체가 실행되기 직전**으로 복원한다. 한 트랜잭션에 포함된 다른 변경도 복원본에서는 제외된다. 운영 DB는 그대로다. 복원에 성공하면 선택한 150건만 비교하는 `--transaction`과 전체 누락 후보를 조회하는 `--list-candidates` 명령을 안내한다.

조회 시 일회성 `scan-deletions-*` Pod가 읽기 전용 `mysql-restore` 권한으로 S3에서 업로드 표시, 전체 덤프 메타데이터, 증분 로그를 임시 디스크로 받는다. 운영 DB 인증정보나 PVC를 사용하지 않는다. 기존 MySQL 이미지의 `zstd`와 [mysqlbinlog](https://dev.mysql.com/doc/refman/8.4/en/mysqlbinlog-row-events.html)로 읽고 공고 본문이나 SQL을 출력하지 않는다. 조회 Pod는 결과 확인 후 삭제한다.

- **집계 범위**는 해당 DB의 `support_program`에서 실제로 삭제된 행이다. 한 트랜잭션의 여러 삭제 문장을 합산한다. 비활성화 UPDATE, TRUNCATE, 다른 테이블과 다른 DB의 삭제는 제외한다. 전체 누락 후보 조회에는 이후 다른 트랜잭션으로 삭제된 공고도 나올 수 있지만 일괄 복구에는 포함되지 않는다.
- **탐색 조건**은 현재 EKS의 단일 원본 서버, 연속된 GTID, ROW 형식, MySQL Shell의 Zstandard 압축 백업이다. 전체 백업과 증분 로그의 연결, 파일 크기와 디코딩 결과, 트랜잭션 경계를 검사한다. 누락·손상·지원하지 않는 형식이면 복구 시점을 추정하지 않는다. 아직 S3에 업로드되지 않은 삭제는 조회할 수 없다. 최신 업로드와 Job 성공 여부를 확인한다.
- **복원 경계**는 선택한 삭제 GTID와 바로 앞에서 확인한 GTID의 쌍이다. 복원 Job이 내려받은 로그를 다시 읽고 시각·건수·GTID와 추출 가능한 공고 식별자의 해시가 일치해야 [MySQL Shell의 stopBefore](https://dev.mysql.com/doc/mysql-shell/9.5/en/mysql-shell-utilities-load-binlogs.html)로 삭제 직전까지 재생한다. 전체 덤프 직후 첫 트랜잭션이 삭제여도 처리한다. 시각과 건수만으로 삭제 의도를 알 수 없으므로 판단이 어려우면 취소하고 작업 이력과 대조한다.

### 기존 GTID 직접 지정 방식

`core`, `catalog`, `ops` 모두 마지막 정상 트랜잭션을 직접 지정할 수 있다. 대상 GTID보다 앞선 전체 백업과 해당 GTID까지 포함된 로그가 같은 날짜 폴더에 있어야 한다. 수동 복원은 기존대로 `stopAfter`로 지정한 GTID까지 **포함**한다.

```sh
python3 infrastructure/eks/scripts/restore_mysql.py \
  "$(aws sts get-caller-identity --query Account --output text)" core \
  2026-01-23 abababab-3333-4444-5555-aaaaaaaaaaaa:94
```

### 복원 후 확인

두 방식 모두 새 `restore-*` Pod와 50Gi PVC에 복원하며 다운로드용 임시 디스크도 필요하다. [복원 코드](../../gitops/reliability/overlays/eks/mysql.py)는 빈 인스턴스에 전체 덤프를 적재하고 증분 로그를 재생한다. 마지막 정상 GTID 포함, 다음 GTID 미포함 및 업무 테이블 존재를 검사한다. 실패하면 동일한 대상에 재시도하지 않고 새 이름으로 다시 실행한다.

운영 Service와 PVC는 변경하지 않는다. 복구 후 업무 데이터, DB 간 정합성, 애플리케이션 계정 권한을 확인한다. 전체 덤프의 사용자 계정은 자동 복원하지 않는다. 복원본으로 연결을 바꾸면 복구 시점 이후의 정상 변경이 서비스에서 사라질 수 있다. 전체 전환은 이후 데이터를 대조하고 보존 방법을 정한 뒤 관리자가 별도로 결정한다.

## 삭제된 공고만 선택 복구

예를 들어 오전 10시에 공고 A가 삭제되고 10시 5분에 공고 B가 등록됐다면, 운영 DB는 계속 사용하면서 10시 직전의 복원본에서 A만 가져온다. B와 다른 사용자의 변경은 그대로 남는다.

Catalog는 공고 원본, Core는 서비스 조회용 사본을 보관한다. 두 DB가 모두 손상됐다면 DB별로 삭제 시점을 선택하고 각각 복원·조회·승인한다. Ops에는 공고 선택 복구를 적용하지 않는다.

복원 Job이 성공하면 저장소 루트에서 [선택 복구 명령](../scripts/recover_programs.py)을 실행한다. PyYAML을 설치한 Python, AWS CLI, kubectl과 복원 Job 조회, Pod 생성·조회·삭제 및 로그 조회 권한이 필요하다. 아래 예시의 계정, 서비스와 `restore-*` 이름은 실제 값으로 바꾼다. 미리보기 전에 작업 이력을 확인하고 해당 제공처의 수집·Core 반영과 스키마 변경을 잠시 멈춘다. 복원본은 수정하지 않는다.

```bash
account='123456789012'
recover=(python3 infrastructure/eks/scripts/recover_programs.py "$account" core restore-abcdef000123)
```

### 선택한 삭제 트랜잭션 일괄 복구

**1. 대상 확인**　`--select-deletion`으로 선택한 트랜잭션의 공고 ID는 자동으로 추출된다. 복원 완료 후 안내한 명령을 실행한다. 아래 예시는 위에서 정의한 `recover`를 사용한다. 미리보기는 두 DB를 읽기 전용으로 조회한다.

```bash
request=("${recover[@]}" --transaction)
"${request[@]}"
```

예를 들어 150건 중 2건이 이미 돌아왔다면 다음과 같이 표시된다. 실제 미리보기에는 제외 대상과 복구 대상이 모두 나온다.

```text
BATCH abababab-3333-4444-5555-aaaaaaaaaaaa:95 total=150 missing=148 existing=2
Preview govbiz_core at abababab-3333-4444-5555-aaaaaaaaaaaa:94
Existing BIZINFO:P-1 id=1
Existing BIZINFO:P-2 id=2
Missing MSIT:P-2 id=101 last_seen_at=2026-01-23 09:30:00.000000 title="수출기업 지원사업"
...
PLAN <64자리 승인값>
```

**2. 승인**　`Existing`은 같은 제공처·원본 ID로 이미 존재해 건너뛰는 공고다. 현재 데이터가 유지된다. `Missing`은 복구할 공고다. 148건을 모두 복구해도 되는지 확인한 후 아래 [공통 승인 절차](#검토한-공고만-적용)를 한 번 실행한다. 다른 트랜잭션에서 지운 공고는 포함하지 않는다. 누락이 없으면 `NO_CHANGES`를 표시하고 승인값을 발급하지 않는다. 일부만 복구해야 한다면 아래 개별 선택으로 다시 미리본다.

- 바이너리 로그의 삭제 전 행에서 내부 번호, 제공처, 원본 ID를 추출한다. 복원 Job에는 원문이나 ID 목록을 넣지 않는다. 삭제 GTID·건수·시각과 식별자 목록의 SHA-256을 보관한다. 복원 시점 확인 후 격리 인스턴스의 별도 `govbiz_recovery.deleted_programs` 테이블에 내부 번호만 남긴다. 이 작업은 해당 세션의 바이너리 기록을 끄고 수행해 복원 GTID와 업무 스키마를 유지한다. 운영 DB에는 이 테이블을 만들지 않는다.
- 미리보기와 승인 시 내부 번호로 복원본의 제공처와 원본 ID를 다시 찾아 전체 목록과 건수를 대조한다. 행 정보가 불완전하거나 중복된 삭제, 이전 버전의 Job, 수동 GTID 복원에서는 일괄 복구를 사용할 수 없다. 이때는 기존 개별 선택을 사용한다. `--transaction`은 `--list-candidates`나 `--program`과 함께 쓸 수 없다.

### 개별 공고 선택 복구

**1. 공고 ID 없이 복구 후보 조회**　트랜잭션을 골라 복원한 경우와 수동 GTID로 복원한 경우 모두 사용할 수 있다.

```bash
"${recover[@]}" --list-candidates
```

두 DB를 읽기 전용으로 비교한다. 복원 시점에 활성 상태였고 운영 DB에 같은 제공처·원본 ID 조합과 같은 내부 번호가 모두 없는 공고를 찾는다. 운영 DB에 비활성 상태로 남은 행이나 대소문자 차이로 키가 충돌하는 행도 제외한다. 출력 예시는 다음과 같다.

```text
CANDIDATE {"program": "BIZINFO:P-1", "id": 125, "title": "수출기업 지원사업", "last_seen_at": "2026-01-23 09:30:00.000000"}
CANDIDATES 1 govbiz_core
```

- `program`이 선택에 쓰는 **제공처와 원본 ID**다. `id`는 해당 DB의 내부 번호, `last_seen_at`은 마지막 수집 시각이다. 삭제 커밋 시각은 `--list-deletions`에서 확인한다.
- 한 페이지에 최대 100건을 내부 번호순으로 출력한다. 다음 페이지가 있으면 출력된 안내에 따라 같은 명령에 마지막 번호를 붙인다. 예를 들어 `"${recover[@]}" --list-candidates 125`는 125 다음부터 비교한다. 페이지마다 새로 조회하므로 중간에 동기화가 진행되면 처음부터 다시 확인한다.
- `SKIPPED`는 제공처의 공개 버전이 바뀌었거나 원본 행 검증에 실패해 제외한 대상이다. `CANDIDATES 0`은 해당 페이지에 복구 가능한 후보가 없다는 뜻이다. 조회 결과에는 승인용 `PLAN`이 없고 `--program` 또는 `--apply`와 조회를 함께 실행할 수 없다.

**2. 실수로 삭제한 공고 선택 및 미리보기**　작업 이력과 제공처 원문을 확인해 정상 철회·수집 제외 건을 빼고 1~100건까지 직접 지정한다. 공고 ID를 이미 알면 목록 조회를 생략할 수 있다.

```bash
request=("${recover[@]}" --program 'BIZINFO:P-1')
"${request[@]}"
```

여러 공고를 선택하려면 `--program 'MSIT:P-1'`처럼 옵션을 반복한다. 미리보기도 읽기 전용이다. 출력된 GTID, 공고 ID, 기존 내부 번호와 마지막 수집 시각을 대조한다.

### 검토한 공고만 적용

일괄 또는 개별 미리보기에서 사용한 `request`에 `--apply`를 붙인다. 출력된 `PLAN` 뒤의 64자리 값만 입력한다. **이 명령에서만 운영 DB에 공고를 삽입한다.** 대상이나 제외 목록이 바뀌면 기존 승인은 무효가 된다. 다시 미리보고 새로 승인한다.

```bash
printf '%s' '검토한 PLAN 값 입력 '
read -r plan
"${request[@]}" --apply "$plan"
```

[MySQL Shell 작업](../scripts/selective_restore.py)은 기존 백업 이미지와 TLS를 사용한다. 복원본은 해당 복구용 Secret으로 조회하고 운영 DB에는 기존 업무 계정으로 접속한다. 일회성 Pod는 PVC를 연결하지 않으며 실패 시 자동 재시도하지 않는다.

| 검사 시점 | 동작 |
| --- | --- |
| 미리보기와 적용 | 원본 서버 UUID와 복원 GTID 경계, InnoDB 테이블 정의와 키, 제공처별 공개 상태 및 Catalog 버전이나 Core 반영 기록을 대조한다. 공고의 정확한 복합 키, 활성 상태, 필수 값과 목록 형식도 확인한다. |
| 적용 직전 | 선택한 키와 내부 번호를 잠금 조회하고 복원 데이터와 버전을 포함한 계획값을 다시 계산한다. 이미 존재하는 행은 비활성 상태여도 보호한다. 대소문자만 다른 ID, 내부 번호 재사용, 버전 변경, 계획 불일치 중 하나라도 발견하면 전체 요청을 중단한다. |
| 적용 중 | 같은 DB의 선택 공고를 한 트랜잭션에서 기존 내부 번호로 `INSERT`한다. 저장한 모든 열을 복원본과 다시 비교하고 일치해야 커밋한다. 일부 삽입이나 대조가 실패하면 모두 취소한다. |

**복구 범위**는 각 DB의 `support_program` 행으로 한정한다. 두 DB에 걸친 원자적 복구는 지원하지 않는다. 저장한 공고 등 사용자별 연결, 원문 문서, 동기화 기록, 검색 색인은 변경하지 않는다. 제공처 버전이 진행됐다면 최신 원본과 먼저 대조하고 정상 수집·반영 절차를 사용한다. 과거 버전을 강제로 덮어쓰지 않는다.

**사후 확인**에서 `RESTORED` 건수와 공고 상세 조회, 최근에 바뀐 다른 공고, Catalog 공개 건수와 지문, Core 반영 및 검색 결과를 점검한다. 같은 제공처에 누락된 공고가 더 있으면 공개 건수나 지문이 일치할 때까지 Catalog 스냅샷을 읽지 못할 수 있다. 필요한 수집·색인 작업은 별도로 확인하고 중지했던 작업을 재개한다. 응답 유실이나 시간 초과가 발생하면 현재 행과 로그를 먼저 확인한다. 이미 삽입된 공고는 개별 선택 시 충돌로 처리하며 일괄 미리보기에서는 제외한다.

검증이 끝나면 해당 `restore-*` Job·Pod·Service·Secret·PVC와 Retain 정책으로 남는 PV·EBS를 점검한다. 명령이 중간에 끊긴 경우 출력된 `recover-programs-*` Pod도 확인한다.

## 검증 범위

[AI Canary 실증](../../gitops/docs/ai-canary.md)은 운영용 AI 분석 쿼리와 지표 수집 코드를 격리된 kind에서 실행한다. [Core 실증](../../gitops/docs/core-canary.md)과 별도 실행할 수 있다.

저장소 루트에서 `python3 infrastructure/gitops/tests/eks-quality.py`로 PromQL을, `bash infrastructure/gitops/tests/eks-mysql.sh`로 격리된 Docker MySQL 8.4에서 바이너리 로그 회전, 첫 트랜잭션 삭제, 자동·수동 복원 결과 일치, 후보 조회·페이지 이동과 개별 복구를 검사한다. 일괄 복구는 150건 중 2건이 먼저 복구됐을 때 기존 승인 거부, 재승인한 148건의 원자적 삽입, 도중 실패 시 전체 취소, 별도 삭제 건과 이후 수정 보존을 확인한다. [Infra CI](../../../.github/workflows/infra-ci.yml)는 Core·Catalog 마이그레이션이 변경될 때도 이 검사를 실행한다. 실제 EKS의 S3 전송, PVC 복원, Secret 연결과 업무 API 결과는 별도 확인이 필요하다.
