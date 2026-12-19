# EKS 노드 자동 확장과 Pod 퇴거 보호

시드니 시연 구성에서는 `m7i-flex.large` 두 대를 기본으로 사용한다.
`application` 풀은 최소 1 / 최대 2대, `observability` 풀은 1대로 고정하여 전체 EC2는
**최소 2 / 최대 3대**다. [node-pool.yaml](../cloudformation/node-pool.yaml)은 기존 풀에 대한 Cluster Autoscaler의
Pod Identity 역할만 만든다. 노드·VPC·업무 데이터 볼륨은 생성하지 않는다.

## PDB와 Autoscaler 적용

| 보호 대상 | 관리 위치 | PDB 수 |
| --- | --- | --- |
| Core·Catalog·AI·Ops·평가 실행기 | [Kustomize EKS Overlay](../../gitops/applications/overlays/eks/)의 서비스별 `pdb.yaml` | 5 |
| MySQL 3개·Redis·Elasticsearch·RabbitMQ | [자체 Helm 차트](../../gitops/charts/)의 `templates/pdb.yaml`과 각 EKS values | 6 |
| Qdrant·Prefect | 각 공식 차트와 같은 Application의 [EKS 보조 Helm 차트](../../gitops/official-charts/README.md#eks에서-사용할-qdrant-소스-예시) | 2 |

13개 모두 기존 이름, 네임스페이스, 선택자와 `minAvailable: 1`을 유지한다. 신규 설치는 환경별 AppProject를 등록할 때 필요한 권한을 포함한다.
로컬과 통합 테스트에서는 PDB를 생성하지 않는다. Langfuse와 Gateway에는 새 PDB를 추가하지 않는다.

### 기존 설치의 PDB 관리 주체 변경

기존에 `govbiz-eks`가 13개를 관리했다면 첫 배포 전에 다음 순서를 적용한다. PDB를 삭제하거나 강제 동기화하지 않는다.

1. 운영 클러스터와 현재 동기화 상태를 확인한다. 업무 및 이전 대상 8개 Application의 자동 동기화를 일시 중지하고 실행 중 작업이 끝날 때까지 기다린다.
   `prune: false`, `FailOnSharedResource=true`는 유지한다. 변경 전 각 PDB의 UID, 선택자, 추적 주석을 기록한다.
2. [EKS AppProject](../../gitops/argocd/projects/eks/) 중 data·prefect·qdrant의 변경을 검토하고 PDB 권한을 반영한다.
   새 업무·제품 태그와 두 공식 차트의 values 브랜치가 발행되면 [Qdrant](../../gitops/argocd/applications/eks/platform/qdrant/)와 [Prefect](../../gitops/argocd/applications/eks/platform/prefect/)의 Git 소스에 새 `path`를 반영한다.
   등록 YAML 전체를 적용할 때 자동 동기화가 조기에 다시 켜지지 않도록 주의한다.
3. 새 업무 태그의 렌더링 결과에 PDB 5개만 있고, 각 대상 Application에 기존 이름과 동일한 PDB가 하나씩 있는지 확인한다.
   업무 앱을 삭제 옵션 없이 동기화한다. 기존 추적 주석 때문에 이전 대상이 남아 있다면 각 PDB의 소유자가 `govbiz-eks`인지 확인한다.
4. 이전 대상 8개에 한해 해당 리소스의 `resourceVersion`을 조건으로 기존 `argocd.argoproj.io/tracking-id` 주석만 해제하고 새 소유 앱을 동기화한다.
   다른 앱이 소유하거나 내용이 다르면 중단한다. PDB 본체는 유지한다.
5. 각 PDB의 UID와 선택자가 유지되고 새 소유 앱의 추적 주석이 설정됐는지 확인한다. 업무·제품 앱이 모두 Synced·Healthy이면 자동 동기화를 복구한다.

```sh
kubectl config current-context
kubectl get pdb -n govbiz-msa -o yaml
kubectl get pdb -n govbiz-evaluation -o yaml
```

### Cluster Autoscaler 설치

AWS 준비 1~5단계와 Argo CD Core 설치를 마친 뒤 관리자가 별도로 등록한다.
[Application](../../gitops/argocd/applications/eks/platform/cluster-autoscaler/govbiz-cluster-autoscaler.yaml)은 공식 Helm 저장소의
Cluster Autoscaler 9.61.0과 배포 브랜치의 [EKS values](../../gitops/official-charts/cluster-autoscaler/eks/values.yaml)를
Multiple Sources로 연결한다. EKS 1.36에 맞춰 이미지 v1.36.0과 digest를 유지한다.
[AppProject](../../gitops/argocd/projects/eks/cluster-autoscaler/govbiz-cluster-autoscaler.yaml)는 kube-system의 Deployment만 허용한다.
기존 ServiceAccount와 Role·ClusterRole 및 바인딩은 관리자가 유지하며 Argo CD에 RBAC 변경 권한을 추가하지 않는다.

**신규 설치** · 차트는 헬스체크 지연과 주기를 설정할 수 없다. Argo CD가 최초 생성할 때는
기존 필드를 보존할 수 없으므로 최초 한 번만 [초기 렌더링](../../gitops/official-charts/cluster-autoscaler/render.sh)으로
RBAC와 Deployment를 준비한다. 일부 리소스만 존재하면 먼저 소유권과 차이를 확인한다.

```sh
# 저장소 루트에서 EKS 컨텍스트를 확인한다.
kubectl config current-context
manifest=$(mktemp)
sh infrastructure/gitops/official-charts/cluster-autoscaler/render.sh > "$manifest" && kubectl diff -f "$manifest"
# 예상한 신규 리소스 6개만 표시되었을 때 실행한다.
kubectl create -f "$manifest"
kubectl -n kube-system rollout status deployment/cluster-autoscaler
```

**배포 브랜치 발행** · EKS 릴리스가 활성화된 상태에서 필수 CI가 통과하면 GitHub Actions의
platform 작업이 EKS values, 차트 잠금 파일과 패키지 변경을 확인한다. 최초 발행 또는 변경 시
`govbiz-values-eks/cluster-autoscaler/v1.<run_id>.<attempt>` 태그와
`deploy/values/eks/cluster-autoscaler/9.61.0` 브랜치를 같은 커밋으로 발행한다.
로컬 배포와 기본 EKS 설치 목록은 변경하지 않는다.

**등록 전 확인** · 저장소 루트에서 발행 대상 커밋을 체크아웃한다. 브랜치와 최신 발행 태그가 같은 커밋을
가리키고 차트 입력과 기존 RBAC에 차이가 없는지 확인한다. 아래 검사가 실패하면 등록을 중단한다.

```sh
cd infrastructure/gitops
branch=deploy/values/eks/cluster-autoscaler/9.61.0
git fetch --tags origin "refs/heads/$branch:refs/remotes/origin/$branch" &&
  test "$(git rev-parse "origin/$branch")" = "$(git tag --list 'govbiz-values-eks/cluster-autoscaler/v1.*' --sort=-version:refname --format='%(objectname)' | head -1)" &&
  git diff --exit-code "origin/$branch" -- official-charts/cluster-autoscaler/{chart.lock.yaml,eks/values.yaml,*.tgz} &&
  kubectl diff -f official-charts/cluster-autoscaler/eks/rbac.yaml
```

**최초 등록** · AWS 준비 후 [bootstrap.py](../scripts/bootstrap.py)의 별도 등록 명령을 실행한다. 일반 설치 명령은 Autoscaler를 등록하지 않는다. 이 명령은 Argo CD의 `tracking-id`가 이미 지정된 Deployment를 거부한다.
ServiceAccount, health 포트 8085, `/health-check`, 시작 대기 60초와 검사 주기 20초를 확인한 뒤
동일한 이름의 AppProject 또는 Application이 있으면 등록을 중단한다.
검사가 통과하면 스크립트가 [독립 Kustomization](../../gitops/argocd/applications/eks/platform/cluster-autoscaler/Kustomization)을
`kubectl create -k`로 실행해 AppProject와 Application을 순서대로 생성한다. 플랫폼 초기 설치에서는 제외된다.

```sh
# infrastructure/gitops에서 실행
kubectl config current-context
# 대상이 govbiz-eks인지 확인한 후 실행한다.
python3 ../eks/scripts/bootstrap.py --register-autoscaler
```

이후 Argo CD는 브랜치 변경을 감지하면 자동 동기화한다. prune과 selfHeal은 끈다.
등록 후에는 Argo CD에서 Synced/Healthy 상태를 확인하고 `kubectl -n kube-system describe deployment cluster-autoscaler`로 헬스체크를 확인한다. 차트 버전을 올릴 때는 새 브랜치 발행 후
Application의 차트 버전과 브랜치 경로를 함께 갱신한다.

`RespectIgnoreDifferences=true`는 기존 Deployment의 포트 이름과 프로브 관련 네 필드를 보존한다.
Deployment가 삭제되면 다음 배포 전에 자동 동기화를 중지한다. 새로 생성할 때는 차트 기본값이 적용된다.
RBAC가 남아 있으면 위 초기 렌더링 결과에서 Deployment만 골라 다시 생성한 뒤 검사한다.
차트와 Git values를 직접 읽는 Argo CD는 로컬 tgz를 사용하지 않는다. 저장소의 패키지와 체크섬은
신규 설치와 오프라인 CI 비교에 사용한다.

## 용량과 비용

2026-10-12 두 노드의 합산 사용량은 CPU 약 0.35~0.39코어, 메모리 약 7.8GiB였다.
이는 관측 시점의 사용량이며 최대 부하 측정이 아니다. 8GiB 한 대에는 여유가 부족하다.
16GiB 한 대로 통합하려 했지만 현재 계정의 Free plan이 인스턴스 생성을 차단했다.
사용자 결정에 따라 유료 플랜 전환 없이 기존 두 대를 유지한다.

시드니 Linux 온디맨드 조회값으로 두 대는 시간당 $0.2394, 세 대는 $0.3591이다.
EKS·ALB·NAT·데이터 EBS 비용은 별도이며 크레딧 잔액과 실제 청구액은 다를 수 있다.
이 구성은 기본 두 대의 비용을 절감하지 않는다. 추가 한 대는 필요할 때만 사용한다.

## 확장 경로

`CPU 사용 증가 → HPA가 API Pod 증가 → 자원·분산 조건을 만족할 노드 부족 → Cluster Autoscaler가 EC2 추가`

- Core·AI: CPU 요청량 대비 60%, **각각 최소 2 / 최대 3개**. 서비스별 required Pod
  anti-affinity로 같은 서비스는 한 노드에 하나만 배치한다. 정상적인 기본 2노드 상태에서는
  application과 observability에 Core·AI가 각각 하나씩 실행된다. 세 번째 Core 또는 AI가
  필요하면 CPU 여유가 있더라도 분산 조건 때문에 세 번째 application 노드가 필요하다.
- API Gateway: 최소 1 / 최대 3개, CPU 기준 60%. `DoNotSchedule`, `maxSkew: 1`,
  `minDomains: 2`로 한 노드 몰림을 제한한다. 2노드에서 정상 실행 3개 또는 롤링 교체
  4개는 노드당 최대 2개다. 종료 중 Pod는 자원을 계속 점유하므로 교체 중에는 추가 대기가
  생길 수 있다.
- Core·AI CPU 요청은 기존 운영값인 각각 100m를 유지한다. CPU 사용 상한과 다른 값이며,
  HPA·스케줄러·노드 확장이 동일한 요청량을 사용한다. 기존 100m를 200m로 늘리면 총합이
  두 노드 용량 안이어도 개별 노드의 빈 공간에 배치되지 않아 세 번째 노드가 상시 필요해진다.
- 평가 실행기·Prefect와 기존 결과·Prefect PVC는 observability로 모은다.
  각 서비스의 기존 CPU 요청 100m와 메모리·사용 상한을 유지한다. Application controller
  50m, repo-server 25m, Cluster Autoscaler 25m로 제어 도구의 CPU 요청을 조정하며,
  메모리·CPU 상한은 유지한다. Application 1개·노드 최대 3개인 현재 규모의 관측 CPU는
  각각 2~3m·1m·2m다. 이 값은 고부하 성능 측정이 아니므로 운영 규모 변경 시 다시 산정한다.
- 변경 후 Core·AI 각 하나와 Gateway 최대 두 개를 포함한 정상 CPU 요청은
  application **1690m / 1930m**, observability **1790m / 1930m**다. 관측 노드의 여유 140m는
  repo-server·Autoscaler 각각의 25m 롤링 교체를 수용한다. 동시에 교체하면 한쪽이 잠시
  대기할 수 있다. 종료 중 Pod와 신규 시스템 애드온은 추가 자원을 사용하므로 따로 확인한다.
- Core·AI 롤링 배포는 `maxSurge: 0`, `maxUnavailable: 1`로 최대 3노드에서도 교체할
  수 있게 한다. 각각의 PDB는 `minAvailable: 1`로 노드 축소 중 마지막 실행본을 보호한다.
  배포 교체 중에는 한 개만 Ready일 수 있으며 PDB가 Deployment의 교체 종료를 막지는 않는다.
- 두 기존 노드 그룹에 `govbiz.io/http-pool=shared` 라벨을 추가한다. Gateway·Core·AI만
  이 라벨로 배치하며, 새 application 노드에도 EKS가 같은 라벨을 부여한다.
- Catalog·Ops·업무 DB는 application, 평가·Langfuse는 observability에서 단일 실행을 유지한다.
  평가 이전 시 기존 RWO 볼륨을
  같은 AZ의 observability 노드에 재부착하며 PVC·PV·데이터는 삭제하거나 새로 만들지 않는다.
- Catalog·Ops는 각각 `catalog-mysql`·`ops-mysql`과 같은 노드에 배치한다. 기존 노드와
  추가 노드가 같은 application 라벨을 사용하므로 라벨만으로 제한하면 이 두 단일 실행
  서비스가 추가 노드에 남고 PDB가 축소를 막는다. DB Pod를 기준으로 배치하여 특정 EC2의
  호스트명을 고정하지 않고 추가 노드의 회수를 가능하게 한다. 재배치는 기존 Recreate
  배포에서 수행하며, 중복 writer 생성이나 PDB 완화를 사용하지 않는다.
- 기존 Metrics Server와 Cluster Autoscaler 1.36.0을 사용하며 EKS Auto Mode를 켜지 않는다.
  클러스터 minor 버전 변경 시 Autoscaler도 함께 검토한다.
- Autoscaler는 고정된 observability 노드에서 실행한다. `pdb.yaml`의 `minAvailable: 1`은
  application 풀의 영속·단일 실행 Pod 12개의 자발적 퇴거를 차단한다. DB를 재시작하지 않고
  보호하며, 직접 Pod 삭제나 노드 장애를 막는 기능은 아니다.
- HPA는 5분 안정화 후 한 번에 Pod 1개씩 줄인다. 노드는 10분의 축소 대기 시간을 둔다.
- CPU 기반 확장은 OpenAI 응답 대기·DB 병목·요청 수 자체를 측정하지 않는다. CPU 증가 없이
  지연만 늘어나는 경우는 이 HPA의 대상이 아니다.
- Core의 검색 admission과 로그인 시도 제한은 프로세스별이다. 복제 수 증가만큼 전체
  허용량이 늘어나며 전역 사용자 한도로 간주하지 않는다.
- 데이터 저장소는 단일 복제·같은 AZ의 EBS 구성이다. 이 변경은 DB 고가용성을 제공하지 않는다.

## 적용 순서

1. 현재 Deployment·StatefulSet·PVC/PV·Argo Application을 비공개 작업 폴더에 보관한다.
   Secret 값이나 환경변수가 담긴 파일은 Git·이슈·CI artifact에 올리지 않는다.
2. 자원 사용량과 요청량을 확인한다. 기존 `application` 노드 그룹은 min 1 / max 2로,
   `observability`는 min 1 / max 1로 유지한다. 이후 갱신에서 `desiredSize`를 반복 지정하여
   Autoscaler가 정한 현재 크기를 덮어쓰지 않는다.
3. 두 노드 그룹의 EKS managed labels에 `govbiz.io/http-pool=shared`를 추가한다.
   기존 `govbiz.io/workload-pool` 라벨은 유지한다.
4. [node-pool.yaml](../cloudformation/node-pool.yaml)을 CloudFormation으로 생성하여 Pod Identity를 연결한다. 현재 계정에
   이미 같은 ServiceAccount의 연결이 있다면 중복 생성하지 않고 해당 스택을 갱신한다.
5. `aws eks describe-nodegroup`으로 application ASG 이름을 확인하고 아래 태그를
   **ASG에 직접** 적용한다. EKS Nodegroup 태그만으로는 전파되지 않는다.

   | ASG 태그 | 값 |
   |---|---|
   | `k8s.io/cluster-autoscaler/enabled` | `true` |
   | `k8s.io/cluster-autoscaler/govbiz-eks` | `owned` |
   | `govbiz.io/workload-pool` | `application` |

   IAM 변경 권한은 세 태그를 모두 가진 ASG에만 부여한다. observability ASG에는 붙이지 않는다.
6. [PDB와 Autoscaler 적용](#pdb와-autoscaler-적용) 절차로 보호 대상을 확인하고 Autoscaler를 설치한다.
   Pod Identity 인증과 application ASG 발견을 확인한다. 수동 drain 때도 PDB를 유지한다.
7. 전환 중 배포 workflow를 잠시 보류한다. EKS Overlay에서 Core·AI의 `nodeSelector`를
   공용 HTTP 라벨로 바꾼다. Core의 정상 종료 설정은 [EKS Overlay](../../gitops/applications/overlays/eks/core-service/deployment-patch.yaml)에서 관리한다.
   `/spec/replicas` 무시는 Core·AI에만 적용하고 `RespectIgnoreDifferences=true`를 유지한다.
   실행기와 [Prefect](../../gitops/official-charts/prefect/eks/values.yaml)는 observability에 배치한다. 기존 노드를 변경할 때는 평가 접수를 닫고 진행 중 실행이 없는 것을 확인한 뒤,
   실행기·Prefect를 정상 정지하고 기존 PVC를 observability에 재부착한다.
   Prefect·실행기 순서로 재개하고 연결·데이터 보존을 확인한 뒤 접수를 복구한다.
8. 기존 최소 1개 구성에서 처음 전환할 때는 Core·AI의 HPA 최소값을 먼저 2로 올리고
   **각각 2개 이상 Ready**를 확인한 뒤 분산 템플릿을 배포한다. HPA 적용 직후만 확인하고
   진행하면 `maxUnavailable: 1`이 마지막 기존 Pod를 종료할 수 있다. 이 초기 확대에는
   임시로 세 번째 노드가 필요할 수 있다. 변경 커밋의 필수 CI가 통과한 뒤 자동 배포하며,
   이미지·설정·단일 실행 서비스 검증과 최종 최소 2개 Ready 검사는 유지한다.
9. API Gateway는 Argo CD의 독립 Application에서 자동 동기화한다.
   HPA 적용 후 `replicas`를 수동 고정하지 않는다. 기존 ALB·Ingress·Secret을 유지한다.
10. 서비스 준비·기존 PVC 13개 Bound·운영 API 응답을 확인한다. 유료 모델 호출 없이 제한된
    부하로 HPA를 확인하고, 임시 Pod로 노드 자동 생성·축소를 확인한 뒤 테스트 자원을 제거한다.
    합성 검증은 실제 사용자 트래픽의 성능 보장이 아니다.
11. 배포 workflow·Argo 자동 동기화 상태를 확인하고 작업용 임시 EKS 접속 주소를 제거한다.

## 복구

HPA와 Autoscaler를 먼저 정지하고 Core·AI·Gateway를 각각 1개로 되돌린다.
Git에서 기존 노드 선택자를 복구한 뒤 준비 상태를 확인한다.
추가 application 노드에 업무 Pod가 없는지 확인한 후 해당 풀을 min/max/desired 1로 되돌린다.
기존 두 노드 그룹의 역할·런치 템플릿·PVC를 삭제하지 않는다.

## 확인 명령

```sh
kubectl get nodes -L govbiz.io/workload-pool,govbiz.io/http-pool
kubectl top nodes
kubectl -n govbiz-msa get hpa
kubectl -n kube-system get configmap cluster-autoscaler-status -o yaml
kubectl get pvc -A
kubectl -n argocd get application govbiz-eks
```

[AWS 노드 자동 확장](https://docs.aws.amazon.com/eks/latest/userguide/autoscaling.html) ·
[기존 시드니 배치](sydney-demo.md) · [Argo 배포 흐름](argo-cd.md)
