# EKS 노드 자동 확장과 Pod 퇴거 보호

시드니 시연 구성에서는 `m7i-flex.large` 두 대를 기본으로 사용한다.
Terraform 기본값은 `enable_autoscaler = true`다. [업무 노드 그룹](../terraform/cluster.tf)은 1대로 시작해 최대 2대까지 확장하고 관측 그룹은 1대를 유지한다. 전체 EC2는 **최소 2대, 최대 3대**다.
[Terraform](../terraform/autoscaler.tf)이 Pod Identity, IAM 역할과 업무 ASG 태그를 관리한다.

## 관측 노드 우선 배치

EKS에서는 `nodeAffinity.preferredDuringSchedulingIgnoredDuringExecution`으로 `govbiz.io/workload-pool=observability` 노드를 우선한다. 스케줄러는 자원 여유와 다른 배치 조건도 고려하므로 평상시에도 다른 노드를 선택할 수 있다.

| 대상 | 설정 | 우선순위 가중치 |
| --- | --- | --- |
| Argo CD Application 컨트롤러, ApplicationSet 컨트롤러, repo-server, Redis | 공식 차트의 `global.affinity.nodeAffinity.type: soft` | 1 |
| Argo CD 서버 | `server.affinity`에서 기존 Pod 분산 조건과 함께 지정 | 100 |
| Argo Rollouts 컨트롤러 | `controller.affinity` | 100 |
| Prometheus, Grafana, Cluster Autoscaler | 각 차트의 EKS values | 100 |

가중치는 각 Pod의 배치 후보를 평가할 때 쓰인다. 가중치가 높은 Pod가 먼저 실행된다는 뜻은 아니다. Argo CD 차트에서는 구성 요소별 affinity가 공통 설정을 대체하므로 서버의 기존 규칙도 유지한다.

- 관측 노드 장애로 기존 Pod가 퇴거되면 Kubernetes가 대체 Pod를 배치한다. 다른 노드에도 CPU·메모리·Pod 슬롯이 부족하면 대기한다. 단일 복제본은 재시작 중 일시 중단될 수 있으며, 관측 노드가 복구돼도 실행 중인 Pod가 자동으로 복귀하지 않는다.
- Autoscaler의 확장 대상은 계속 `application` 그룹뿐이다. 기존 `safe-to-evict: "false"` 정책 때문에 Autoscaler가 옮겨 간 노드는 축소가 지연될 수 있다. Autoscaler 자체가 대기 중이면 직접 노드를 늘릴 수 없다.
- 이 정책은 실행 위치에만 적용한다. 신규 설치 시에는 기존대로 두 그룹의 라벨과 준비 상태를 점검한다. Argo CD 5개 구성 요소는 Helm 설치 설정으로, Argo Rollouts와 나머지 세 서비스는 각각의 Argo CD Application으로 반영한다.

## PDB와 Autoscaler 적용

| 보호 대상 | 관리 위치 | PDB 수 |
| --- | --- | --- |
| Core·Catalog·AI·Ops·평가 실행기 | [Kustomize EKS Overlay](../../gitops/applications/overlays/eks/)의 서비스별 `pdb.yaml` | 5 |
| MySQL 3개·Redis·Elasticsearch·RabbitMQ | [자체 Helm 차트](../../gitops/charts/)의 `templates/pdb.yaml`과 각 EKS values | 6 |
| Qdrant·Prefect | 각 공식 차트와 같은 Application의 [EKS 보조 Helm 차트](../../gitops/official-charts/README.md#eks에서-사용할-qdrant-소스-예시) | 2 |

각 [EKS Application](../../gitops/argocd/applications/eks/)이 담당 워크로드와 PDB를 함께 동기화한다.
PDB 13개는 모두 `minAvailable: 1`로 설정해 자발적 퇴거 시 대상 Pod가 최소 한 개는 정상 상태로 남도록 한다.
해당 AppProject에만 PDB 관리 권한을 부여한다. Langfuse와 Gateway, 로컬과 통합 테스트 환경에는 PDB를 생성하지 않는다.

### Cluster Autoscaler 설치

[EKS 최초 설치](bootstrap.md)의 마지막 단계에서 AWS 준비 상태를 확인한다. [AWS 준비 절차](#적용-순서)의 2~5단계를 참고한다.
기본 구성에서는 AWS 준비가 끝나면 Argo CD가 Cluster Autoscaler를 설치한다. `enable_autoscaler = false`를 명시하면 application 상한이 1대로 고정되고 Cluster Autoscaler의 신규 등록은 보류된다. 설치 도구는 노드 수나 AWS 설정을 변경하지 않는다.

- 시드니의 `govbiz-eks`에서 Pod Identity 에이전트의 ACTIVE 상태와 `kube-system/cluster-autoscaler`의 동일 계정 역할 연결을 확인한다.
- application은 최소 1대·최대 2대, observability는 1대 고정이어야 한다. 두 그룹이 ACTIVE이고 application ASG에만 세 가지 검색 태그가 모두 있어야 한다.
- 관리자 계정에 EKS 애드온·Pod Identity 연결·노드 그룹 목록 및 상세 조회와 Auto Scaling 그룹 조회 권한이 필요하다. AWS 조회 오류나 observability의 잘못된 검색 태그가 발견되면 해당 단계가 실패한다.
- 조건이 부족하면 기본 서비스는 그대로 유지하고 보류 사유를 출력한다. AWS 준비 후 기존 설정으로 `bootstrap.py --install`을 다시 실행한다. 실제 IAM 권한과 노드 확장 동작은 배포 후 별도로 확인한다.

[Application](../../gitops/argocd/applications/eks/platform/cluster-autoscaler/govbiz-cluster-autoscaler.yaml)은 공식 Helm 저장소의
Cluster Autoscaler 9.61.0과 배포 브랜치의 [EKS values](../../gitops/official-charts/cluster-autoscaler/eks/values.yaml)를
Multiple Sources로 연결한다. EKS 1.36에 맞춰 이미지 v1.36.0과 digest를 유지한다.
[전용 AppProject](../../gitops/argocd/projects/eks/cluster-autoscaler/govbiz-cluster-autoscaler.yaml)는 `kube-system`의 Deployment·ServiceAccount·Role·RoleBinding과 클러스터 범위의 ClusterRole·ClusterRoleBinding을 허용한다.
공식 차트의 RBAC와 ServiceAccount 생성은 계속 끈다. 기존 권한 규칙은 [RBAC 정의](../../gitops/official-charts/cluster-autoscaler/eks/rbac.yaml)에서 관리한다.
Git 소스의 `ref: values`는 Helm 설정을 제공하며 같은 소스의 `path`에서 [Kustomization](../../gitops/official-charts/cluster-autoscaler/eks/kustomization.yaml)을 렌더링한다.

**신규 설치** · 설치 도구는 AWS 조건과 발행 브랜치, 기존 리소스의 소유권 및 권한 충돌을 확인하고 전용 AppProject와 Application을 등록한다. Argo CD는 아래 순서로 동기화한다.

| Sync Wave | 리소스 | 구성 |
| --- | --- | --- |
| -2 | ServiceAccount, Role, ClusterRole | Kustomize |
| -1 | RoleBinding, ClusterRoleBinding | Kustomize |
| 0 | Deployment | 공식 Helm 차트 |

설치 도구는 Synced·Healthy 이후 ServiceAccount와 헬스체크를 확인한다. AppProject는 리소스 종류를 제한한다. CI는 렌더링한 권한과 바인딩이 검토된 기준과 일치하는지 확인한다. 권한 변경 시 규칙과 대상 계정을 검토한 뒤 테스트의 기준 해시를 함께 갱신한다.

헬스체크는 8085 포트의 `/health-check`를 사용한다. 최초 대기는 0초, 검사 주기는 10초다. 신규 설치에서는 차트가 대기 시간과 주기를 지정하지 않아 [Kubernetes 기본값](https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/)이 적용된다. 배포 후 Pod 재시작 횟수와 liveness 검사 실패 이벤트를 확인한다.

**배포 브랜치 발행** · EKS 릴리스가 활성화된 상태에서 필수 CI가 통과하면 GitHub Actions의
`platform-publish` 작업이 EKS values, 차트 잠금 파일, 패키지, `eks/rbac.yaml`, `eks/kustomization.yaml` 변경을 확인한다. 최초 발행 또는 변경 시
`govbiz-values-eks/cluster-autoscaler/v1.<run_id>.<attempt>` 태그와
`deploy/values/eks/cluster-autoscaler/9.61.0` 브랜치를 같은 커밋으로 발행한다.
로컬 배포와 필수 플랫폼 9개 등록 목록에는 포함하지 않는다.

**중단 후 재시도** · 같은 설정 파일로 [초기 설치 명령](bootstrap.md)을 다시 실행한다. 같은 설치가 생성한 AppProject와 Application은 재사용한다. Application이 아직 없을 때 Deployment 또는 RBAC 리소스 5개 중 하나라도 같은 이름으로 존재하면 설치 도구가 중단한다. 소유권과 생성 경위를 확인하고 충돌을 해소한 뒤 재시도한다. Application이 이미 등록된 경우 Argo CD의 동기화 상태와 오류를 확인한다.

이후 Argo CD는 브랜치 변경을 감지하면 자동 동기화한다. prune과 selfHeal은 끈다.
등록 후에는 Argo CD에서 Synced/Healthy 상태를 확인하고 `kubectl -n kube-system describe deployment cluster-autoscaler`로 헬스체크를 확인한다. 차트 버전을 올릴 때는 새 브랜치 발행 후
Application의 차트 버전과 브랜치 경로를 함께 갱신한다.

저장소의 차트 패키지와 체크섬은 오프라인 검증에 사용한다. Argo CD는 공식 저장소에서 고정 버전을 읽는다.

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
  메모리·CPU 상한은 유지한다. 서비스별 Application을 등록한 뒤 실제 부하를 측정해 요청량을 다시 산정한다.
- Core·AI 각 하나와 Gateway 최대 두 개를 포함한 기존 배치 예시의 CPU 요청은
  application **1690m / 1930m**, observability **1790m / 1930m**다. 관측 노드의 여유 140m는
  repo-server·Autoscaler 각각의 25m 롤링 교체를 수용한다. 동시에 교체하면 한쪽이 잠시
  대기할 수 있다. 종료 중 Pod와 신규 시스템 애드온은 추가 자원을 사용하므로 따로 확인한다.
- Core·AI Canary 배포는 `maxSurge: 0`, `maxUnavailable: 1`로 최대 3노드에서도 교체할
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
- Autoscaler는 observability 노드를 우선하며 application 노드에서도 실행할 수 있다. `pdb.yaml`의 `minAvailable: 1`은
  application 풀의 영속·단일 실행 Pod 12개의 자발적 퇴거를 차단한다. DB를 재시작하지 않고
  보호하며, 직접 Pod 삭제나 노드 장애를 막는 기능은 아니다.
- HPA는 5분 안정화 후 한 번에 Pod 1개씩 줄인다. 노드는 10분의 축소 대기 시간을 둔다.
- CPU 기반 확장은 OpenAI 응답 대기·DB 병목·요청 수 자체를 측정하지 않는다. CPU 증가 없이
  지연만 늘어나는 경우는 이 HPA의 대상이 아니다.
- Core의 검색 admission과 로그인 시도 제한은 프로세스별이다. 복제 수 증가만큼 전체
  허용량이 늘어나며 전역 사용자 한도로 간주하지 않는다.
- 데이터 저장소는 단일 복제·같은 AZ의 EBS 구성이다. 이 변경은 DB 고가용성을 제공하지 않는다.

## 적용 순서

1. 현재 Rollout·Deployment·StatefulSet·PVC/PV·Argo Application을 비공개 작업 폴더에 보관한다.
   Secret 값이나 환경변수가 담긴 파일은 Git·이슈·CI artifact에 올리지 않는다.
2. 자원 사용량과 요청량을 확인한다. 기존 [Terraform 입력](../terraform/README.md)에서 `enable_autoscaler = false`를 명시했다면 자동 확장을 사용하려는 환경에서만 해당 값을 `true`로 바꾸거나 제거한다. 업무 노드 그룹은 min 1 / max 2, 관측 그룹은 min 1 / max 1이다. 현재 희망 노드 수는 Autoscaler가 조정한다.
3. 계획에서 두 노드 그룹의 `govbiz.io/http-pool=shared`와 각각의 `govbiz.io/workload-pool` 라벨, 업무 노드 그룹의 상한을 확인한다.
4. [전용 역할과 Pod Identity](../terraform/autoscaler.tf)의 생성 계획을 확인한 뒤 승인된 변경만 적용한다. 같은 서비스 계정의 연결이 남아 있다면 먼저 기존 소유권을 확인한다.
5. Terraform이 업무 그룹의 실제 ASG에 아래 태그를 지정한다. `aws eks describe-nodegroup`과 `aws autoscaling describe-auto-scaling-groups`로 대상과 값을 확인한다.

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
   Core·AI의 EKS Overlay는 `replicas: null`로 Base의 고정 복제본 수를 제거한다. Core·AI Rollout에 `spec.replicas`가 없고 HPA가 연결되는지 확인한다. 두 Application에는 별도 비교 예외를 두지 않는다.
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
kubectl -n govbiz-gitops get application govbiz-core govbiz-ai govbiz-catalog govbiz-ops govbiz-evaluation-runner
```

[AWS 노드 자동 확장](https://docs.aws.amazon.com/eks/latest/userguide/autoscaling.html) ·
[기존 시드니 배치](sydney-demo.md) · [Argo 배포 흐름](argo-cd.md)
