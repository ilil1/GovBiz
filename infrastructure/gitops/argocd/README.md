# Argo CD 배포 설정

[Application](applications/)에서 배포할 Git 경로, Helm 차트, 동기화 정책을 확인합니다.
[AppProject](projects/)에서 허용된 저장소, 대상 네임스페이스, Kubernetes 리소스 종류를 확인합니다.
[클러스터 설정](argocd-config.yaml)은 EKS와 개인 kind 설치 시 적용하는 `argocd-cm`입니다.

| 경로 | 배포 단위 | 동기화 |
| --- | --- | --- |
| [EKS 기반 리소스](applications/eks/foundation/) | 업무용 Namespace 3개, StorageClass 1개, PVC 11개 | [Kustomize](../cluster/eks/) 자동 동기화 |
| [EKS MySQL 백업](applications/eks/mysql-backup/) | CronJob 3개, 백업용 PVC 3개, ServiceAccount 2개와 스크립트 ConfigMap | [EKS Overlay](../reliability/overlays/eks/) 자동 동기화 |
| [배포 검증 권한](applications/eks/release-rbac/) | EKS CodeBuild 조회 권한 | 최초 배포 요청 전 자동 |
| [applications/eks](applications/eks/) · [projects/eks](projects/eks/) | 업무 4개·실행기 1개, Gateway 1개, DB·외부 솔루션 9개 | 각각 자동 |
| [applications/local](applications/local/) · [projects/local](projects/local/) | 웹·업무 4개·실행기 1개, 선택 가능한 DB·외부 솔루션 9개 | 등록한 단위별 자동 |
| [applications/local-evaluation](applications/local-evaluation/) · [projects/local-evaluation](projects/local-evaluation/) | 기존 PVC에 연결하는 Prefect와 평가 실행기 2개 | 수동 |
| [Argo Rollouts Application](applications/eks/platform/argo-rollouts/) · [AppProject](projects/eks/argo-rollouts/) | [Core·AI Canary 제어](../../eks/docs/reliability.md) | 공식 Helm 차트와 EKS 설정으로 CRD·RBAC·컨트롤러 자동 동기화 |
| [Prometheus Application](applications/eks/platform/prometheus/) · [AppProject](projects/eks/prometheus/) | [Core·AI 지표 수집](../docs/prometheus.md) | `govbiz-observability`에 서버와 Service, `govbiz-msa`에 Pod 조회용 Role·RoleBinding 자동 동기화 |
| [Grafana Application](applications/eks/platform/grafana/) · [AppProject](projects/eks/grafana/) | [Core·AI 품질 대시보드](../docs/grafana.md) | `govbiz-observability`에 공식 Helm 차트와 대시보드·NetworkPolicy 자동 동기화 |
| [Autoscaler Application](applications/eks/platform/cluster-autoscaler/) · [AppProject](projects/eks/cluster-autoscaler/) | AWS 준비 시 초기 설치 도구가 등록하는 EKS 노드 자동 확장 Deployment | 자동 |

[Autoscaler 등록 절차](../../eks/docs/autoscaling.md#cluster-autoscaler-설치)에서 설치 도구가 기존 RBAC 충돌을 검사합니다. Argo CD는 Git 소스의 Kustomize로 ServiceAccount와 역할, 바인딩을 먼저 적용하고 공식 Helm 차트로 Deployment를 생성합니다.
Autoscaler는 [필수 플랫폼 목록](applications/eks/platform/Kustomization)과 분리합니다. `bootstrap.py --install`이 업무 서비스 동기화 후 AWS 조건을 확인하고 [전용 Kustomization](applications/eks/platform/cluster-autoscaler/)으로 등록합니다. AWS 준비가 덜 되면 보류하고 재실행 시 다시 확인합니다. 로컬에는 설치하지 않습니다.

## 배포 설정을 읽는 순서

1. CI에서 차트 경로와 버전, 환경별 values 파일, 배포 태그 규칙을 확인합니다. [Core MySQL](applications/eks/platform/govbiz-data-core-mysql.yaml) 등 데이터 차트와 공식 차트는 Helm으로, [Gateway](applications/eks/gateway/govbiz-api-gateway.yaml)는 Kustomize로 렌더링합니다. 생성된 리소스를 AppProject 권한과 대조하고 PVC 이름과 Secret 참조를 검사합니다.
2. EKS 초기 설치 도구는 검증된 소스와 발행 태그, 설치 대상의 리소스 충돌을 확인하고 AppProject와 Application을 등록합니다.
3. Argo CD가 등록된 소스를 렌더링해 클러스터에 적용합니다. 이후에는 각 Application에 설정된 태그 또는 브랜치를 추적합니다.

## 환경별 권한

[대시보드 서버](../official-charts/argo-cd/common.yaml)는 클러스터에서 워크로드와 로그를 조회합니다. 동기화 요청은 `govbiz-gitops`의 Application에 기록하고 실제 배포는 Application Controller가 수행합니다. 대시보드에서 다른 네임스페이스의 리소스를 직접 수정하거나 삭제하는 권한은 부여하지 않습니다.

[개인 kind](../official-charts/argo-cd/local/values.yaml)에서는 앱과 데이터 서비스에 필요한 리소스만 동기화합니다. [EKS](../official-charts/argo-cd/eks/values.yaml)에서는 기반 자원과 플랫폼 권한도 관리합니다. Kubernetes는 Role을 생성하거나 연결할 때 요청자가 해당 권한을 보유하는지 확인합니다. 따라서 EKS 컨트롤러는 Cluster Autoscaler의 노드 갱신과 Argo Rollouts의 ReplicaSet 제어 권한 등을 보유합니다. [차트 테스트](../tests/test_argocd_helm.py)에서 실제로 위임할 권한을 비교합니다.

[클러스터 설정](argocd-config.yaml)에서 컨트롤러가 조회할 수 없는 리소스의 감시를 중단하고 Secret은 앱 동기화 대상에서 제외합니다. 실제 인증정보는 설치 단계에서 별도로 주입합니다. Langfuse 차트의 빈 `langfuse-app` Secret은 동기화하지 않으며, 서비스는 기존 `langfuse-runtime`과 `langfuse-storage`를 참조합니다. Argo CD 자체 인증과 저장소 접속에 필요한 `govbiz-gitops`의 Secret 권한은 네임스페이스 Role에 유지합니다.

[EKS](projects/eks/)와 [로컬](projects/local/)에서 MySQL 3개, Redis, Elasticsearch, RabbitMQ, Qdrant, Prefect의 AppProject를 분리합니다. EKS에만 각 서비스의 PodDisruptionBudget을 관리할 권한을 부여합니다. 환경별 Application의 태그와 values 경로는 서로 독립적입니다.

- EKS 전용 프로젝트는 기반 리소스, 배포 검증 권한, MySQL 백업, 업무 서비스·평가 실행기, Gateway, Langfuse, Argo Rollouts, Prometheus, Grafana, Cluster Autoscaler입니다.
- 로컬 전용 프로젝트는 웹을 포함한 통합 앱과 Langfuse입니다. 로컬 Langfuse에는 EKS의 저장소와 버킷 Job 권한을 부여하지 않습니다.
- 기존 PVC에 연결하는 로컬 독립 평가는 [별도 프로젝트](projects/local-evaluation/govbiz-evaluation.yaml)를 사용합니다.

[공통 검증 모듈](../scripts/argocd/registration_checks.py)은 Argo CD 설정 경로와 리소스 식별 함수를 제공하고 로컬 업무·평가 등록 시 Git 저장소를 확인합니다.
[EKS 초기 설치 도구](../../eks/scripts/bootstrap.py)는 공식 차트별 Application 이름을 관리하고 설치 예정 PVC의 중복을 검사합니다.

## 배포 설정 읽기

- [업무 서비스와 평가 실행기](applications/eks/services/)는 각자 전용 태그에서 [서비스별 EKS Overlay](../applications/overlays/eks/)의 `kustomization.yaml`을 직접 읽습니다. [변경 대상 선정과 배포 순서](../../eks/docs/argo-cd.md#서비스별-배포)를 참고하세요. Core와 AI는 서비스별 Rollout으로 배포하고 각 HPA가 복제 수를 관리합니다.
- [API Gateway](applications/eks/gateway/govbiz-api-gateway.yaml)는 별도 태그의 Kustomize 경로를 추적합니다.
- [Core MySQL](applications/eks/platform/govbiz-data-core-mysql.yaml)은 공통 Helm 차트와 Core 전용 values를 참조합니다.
- [Langfuse](applications/eks/platform/langfuse/govbiz-observability.yaml)는 공식 차트와 Git의 [EKS values](../official-charts/langfuse/eks/values.yaml)를 연결합니다. 차트 버전을 변경하면 잠금 파일과 해당 Application의 두 소스 버전을 함께 확인합니다.

모든 배포 단위는 자동 삭제와 자동 복구를 끄고 리소스 소유권 충돌 시 중단합니다. EKS의 업무 서비스·평가 실행기, API Gateway, DB·외부 솔루션 9개, MySQL 백업, Argo Rollouts, Prometheus, Grafana, 설치된 Cluster Autoscaler와 로컬 업무 앱은 동기화 실패 시 최대 5회 재시도합니다. 첫 대기 시간은 30초이며 이후 2배씩 최대 5분까지 늘어납니다. 나머지 Application은 자동 재시도하지 않습니다.

## 등록 절차

[EKS](applications/eks/Kustomization), [로컬](applications/local/Kustomization), [독립 평가](applications/local-evaluation/Kustomization)의 Kustomization은 배포할 Application과 필요한 AppProject를 묶습니다.

| 등록 단계 | EKS | 로컬 |
| --- | --- | --- |
| DB·외부 솔루션 | [platform](applications/eks/platform/) | [platform](applications/local/platform/) |
| API Gateway | [gateway](applications/eks/gateway/) | 별도 등록 없음 |
| 업무 서비스·평가 실행기 | [services](applications/eks/services/) | [services](applications/local/services/) · 웹 포함 |
| MySQL 백업 | [mysql-backup](applications/eks/mysql-backup/) | 별도 등록 없음 |

`platform` 아래의 `qdrant`, `prefect`, `langfuse`는 개별 등록용입니다. 로컬 선택 설치 시에는 전체 플랫폼을 등록하지 않습니다.

AppProject와 Application의 Git 주소는 `https://github.com/ilil1/GovBiz.git`로 고정합니다.

- **[EKS 최초 설치](../../eks/docs/bootstrap.md#단계별-등록과-재시도)**는 `foundation` → `release-rbac` → (`platform`과 `gateway` 병렬) → [services](applications/eks/services/) → [mysql-backup](applications/eks/mysql-backup/) 순으로 등록합니다. 배포 검증 권한의 동기화와 실제 권한 확인 후 `target=bootstrap` 실행 한 번으로 플랫폼 설정과 업무 이미지·배포 태그를 병렬 발행합니다. DB·외부 솔루션 9개와 Gateway를 함께 조회해 같은 회차에 10개 모두 정상 동기화되어야 업무 등록 단계로 넘어갑니다. 설치 도구는 실행 ID·소스 SHA·대상 클러스터와 최신 태그를 확인한 뒤 서비스별 하위 디렉터리에서 `kubectl create -k`를 실행합니다. Ops·Catalog·AI·Core는 병렬로 등록합니다. 네 Application이 같은 조회 회차에서 모두 동기화 성공과 정상 상태를 충족해야 평가 실행기를 등록합니다.
- **[EKS 일반 배포](../../eks/docs/argo-cd.md#서비스별-배포)**에서는 변경된 서비스의 기존 Application이 각각 새 태그를 감지해 병렬로 동기화합니다. Ops와 평가 실행기가 모두 바뀌면 Ops 검증 후 실행기 태그를 발행합니다.
- **[로컬 업무 서비스](../docs/local-auto-sync.md)**는 `local_release.py register --context <로컬 컨텍스트>`로 등록합니다. 현재 Secret·PVC 참조와 서버 사전 검사 결과를 확인하고 `kubectl create -k`를 실행합니다.
- **[로컬 공식 차트 선택 설치](../docs/platform-argo.md#application-최초-등록)** 시 기존 워크로드와 PVC 충돌 여부를 직접 확인하고 제품별 경로에서 서버 사전 검사 후 등록합니다.
- **독립 평가**에서는 두 Git 소스의 `REQUIRED_GIT_SHA`를 검증한 40자리 커밋 SHA로 교체합니다. Prefect 공식 차트 버전과 다른 환경의 태그·브랜치는 유지합니다. [평가 등록 도구](../docs/evaluation-kubernetes.md)는 복원 기록과 UID를 확인하며 누락된 리소스만 한 건씩 `kubectl create -k`로 생성합니다. 자동 동기화는 계속 꺼져 있습니다.

CI는 각 등록 경로를 렌더링하고 태그 검증 실패 시 등록 차단, 소유권 충돌, 중단 후 재시도와 동기화 커밋 일치를 확인합니다.

기본 구성을 오프라인으로 확인하려면 `infrastructure/gitops`에서 다음 명령을 실행합니다.

```sh
kubectl kustomize argocd/applications/eks
kubectl kustomize argocd/applications/local
kubectl kustomize argocd/applications/local-evaluation
```

위 출력에는 선택 설치 대상과 독립 평가의 SHA 자리표시자가 포함됩니다. 전체 출력을 클러스터에 적용하지 않습니다.

Argo CD가 Application의 프로젝트, 허용 저장소와 배포 대상을 확인합니다. CI의 [배포 선언 테스트](../tests/test_argocd_manifests.py)는 EKS와 로컬의 `kubectl kustomize` 결과에서 AppProject와 Application의 연결, 권한, 저장소와 동기화 정책을 확인합니다. 독립 평가에서는 [evaluation_units()](../scripts/release/evaluation_release.py)가 반영한 두 Git SHA를 제외한 모든 필드를 원본 렌더링 결과와 비교합니다.

EKS 업무 앱은 Git에 선언한 태그 범위를 사용합니다. Core·AI Rollout의 복제 수는 고정하지 않으며 별도 비교 예외도 두지 않습니다. 설치 라벨만 추가합니다.
평가 실행 시 확인된 PVC, 노드와 이미지 설정은 계획을 만들 때 채웁니다.

- [EKS 최초 설치](../../eks/docs/bootstrap.md)와 [플랫폼 등록](../docs/platform-argo.md)에서 환경과 배포 단위를 선택합니다.
- [로컬 통합 배포](../docs/local-auto-sync.md)와 [독립 평가](../docs/evaluation-kubernetes.md)는 같은 실행기를 중복 관리하지 않도록 구분합니다. 신규 Prefect와 기존 PVC용 Prefect는 같은 Application 이름을 사용합니다.
- 디렉터리 전체를 일괄 적용하지 않습니다. EKS 최초 설치에서는 단계별 이름과 소유권을 확인하고 `kubectl create -k`로 AppProject와 Application을 함께 등록합니다. YAML을 커밋해도 이미 설치한 Argo CD의 Application 자체는 자동으로 바뀌지 않습니다. 등록된 Application은 각자 설정한 소스를 계속 추적합니다.

## Argo CD와 대시보드 설치

[공통 Helm 입력](../scripts/helm/argocd.py)이 차트 체크섬을 검사하고 [공통 values](../official-charts/argo-cd/common.yaml)와 환경별 values를 적용합니다.
[개인 kind 설치](../docs/local-auto-sync.md#개인-kind에-argo-cd와-대시보드-설치)는 `fork_cluster.py argocd`에서 실행합니다. HTTPS 포트 포워딩으로 접속하며 기존 `up`과 Application 등록은 별도 단계입니다.

## 배포 제어 네임스페이스

EKS에서는 `govbiz-gitops`를 한 번 생성합니다. Argo CD는 Helm으로 설치하고 Argo Rollouts는 [전용 Application](applications/eks/platform/argo-rollouts/govbiz-argo-rollouts.yaml)이 공식 차트를 동기화합니다. 두 차트의 릴리스 이름, ServiceAccount, 권한 규칙과 CRD 보존 정책은 독립적입니다. API Gateway는 Argo CD 서버로, Rollouts 컨트롤러는 Prometheus로 연결합니다. EKS의 Argo CD Pod 5개와 Rollouts 컨트롤러 1개는 [관측 노드를 우선](../../eks/docs/autoscaling.md#관측-노드-우선-배치)합니다. 두 차트의 EKS values에만 적용하며 개인 kind에는 해당 노드 라벨이 필요하지 않습니다.

개인 kind에서는 기존 선택 설치 명령으로 Argo CD와 대시보드만 설치합니다. Core·AI Canary 실험은 별도의 일회용 클러스터에서 두 컨트롤러를 같은 네임스페이스에 설치합니다.

### 권한과 기존 설치 주의사항

- 같은 네임스페이스의 리소스에는 기존 Role 규칙도 적용됩니다. [Argo CD 보안 지침](https://argo-cd.readthedocs.io/en/stable/operator-manual/declarative-setup/#projects)대로 Argo CD 설치 위치를 대상으로 허용하는 프로젝트는 관리자 수준으로 다룹니다. Rollouts와 배포 검증 RBAC의 AppProject, Application 및 소스 저장소 변경 권한을 배포 관리자로 제한합니다.
- 새 경로는 신규 설치 기준입니다. 기존 `argocd`와 `argo-rollouts`의 Helm 소유권, Secret, Application이 자동 이전되지는 않습니다. 기존 설치에서는 중복 컨트롤러를 실행하거나 네임스페이스를 삭제하지 말고, 소유권과 인증서·저장소 자격 증명을 확인한 뒤 별도로 전환합니다.

## EKS 최초 설치

[EKS용 Terraform](../../eks/terraform/argocd/)이 Helm 공급자로 [공식 차트 10.9.6](../official-charts/argo-cd/)을 설치합니다.
`govbiz-gitops` Namespace의 Helm 릴리스 이름은 `argocd`이며 Argo CD 버전은 3.5.3입니다. 최초 설치는 Argo CD가 실행되기 전에 진행하므로 별도 Application이 없습니다.

1. Terraform이 차트 SHA-256과 기존 Namespace·서버 Service의 설치 ID를 확인합니다. 같은 이름의 외부 릴리스는 자동으로 인수하지 않습니다.
2. [EKS values](../official-charts/argo-cd/eks/values.yaml)로 Redis 인증 초기화와 5개 워크로드의 네트워크 정책을 설정합니다. 차트의 서버에 관리자 인증과 TLS, /argocd 경로, 기존 ClusterRole 권한을 지정합니다. 서버에는 기존 Pod 분산 조건을 유지하는 별도 배치 규칙을 적용합니다.
3. 차트 10.9.6은 서버 Service에 HTTP와 HTTPS를 모두 생성합니다. [Helm 후처리](../scripts/helm/plugins/govbiz-argocd/render.py)가 HTTP 포트를 제거하고 기존 Core 권한, Redis 인증 참조, 서비스 포트, 클러스터 설정을 유지합니다. EKS에서는 `helm_release.postrender`가 이 파일을 직접 실행하고, 개인 kind에서는 Helm 4 플러그인이 실행합니다.
4. 설치가 끝나면 [bootstrap.py](../../eks/scripts/bootstrap.py)가 소유권과 준비 상태를 확인하고 Application을 등록합니다. 대시보드는 기존 관리자 인증과 API Gateway에서만 접근 가능한 HTTPS 8080 정책을 유지합니다.

저장소 루트에서 Helm 4.3.0과 PyYAML을 준비하고 다음 명령으로 클러스터 연결 없이 설치 결과와 대시보드 정책을 검증합니다.

```sh
PYTHONPATH=.:infrastructure/eks/scripts:infrastructure/gitops/tests python3 -m unittest test_argocd_helm
```

## EKS 대시보드와 퇴거 보호

대시보드는 같은 Helm 릴리스에 포함됩니다. [접속 절차](../../eks/docs/argocd-dashboard.md)에 따라 Gateway와 CloudFront를 준비합니다.
[퇴거 보호 정책](../../eks/docs/autoscaling.md#pdb와-autoscaler-적용)은 EKS에서만 적용합니다. 서비스별 Kustomize Application 5개와 제품별 Helm Application 8개가 각각 담당 워크로드의 PDB 한 개를 동기화합니다.
