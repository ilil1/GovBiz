# EKS 노드 자동 확장과 Pod 퇴거 보호

시드니 시연 구성에서는 `m7i-flex.large` 두 대를 기본으로 사용한다.
`application` 풀은 최소 1 / 최대 2대, `observability` 풀은 1대로 고정하여 전체 EC2는
**최소 2 / 최대 3대**다. [node-pool.yaml](../cloudformation/node-pool.yaml)은 기존 풀에 대한 Cluster Autoscaler의
Pod Identity 역할만 만든다. 노드·VPC·업무 데이터 볼륨은 생성하지 않는다.

## PDB와 Autoscaler 적용

[서비스별 EKS Overlay](../../gitops/applications/overlays/eks/kustomization.yaml)의 `<서비스>/pdb.yaml` 13개는
업무 배포 태그에 포함된다. Core·AI·Catalog·Ops·평가 실행기와 MySQL 3개, Redis·RabbitMQ·Elasticsearch·Qdrant·Prefect를 보호한다.
DB와 Prefect의 워크로드는 계속 각 Helm Application이 관리하고, PDB만 `govbiz-eks`가 동기화한다.
기존 이름, 네임스페이스, 선택자와 `minAvailable: 1`을 유지한다. 기존 PDB를 먼저 삭제하지 않는다.

신규 설치는 [AppProject](../../gitops/argocd/projects/eks/services/govbiz-eks.yaml)에 PDB 권한을 포함한다.
기존 설치에서는 첫 태그 발행 전에 관리자가 대상 클러스터와 AppProject 차이를 확인하고 `policy/PodDisruptionBudget` 권한을 반영한다.
다른 Application이 이미 소유한 PDB가 있으면 소유권을 확인하고 충돌을 해결한 뒤 진행한다.

```sh
kubectl config current-context
kubectl diff -f infrastructure/gitops/argocd/projects/eks/services/govbiz-eks.yaml
# 검토한 변경만 반영한다. diff는 차이가 있으면 종료 코드 1을 반환한다.
kubectl apply -f infrastructure/gitops/argocd/projects/eks/services/govbiz-eks.yaml
# 업무 태그 동기화 후 선택자와 보호 상태를 확인한다.
kubectl get pdb -n govbiz-msa
kubectl get pdb -n govbiz-evaluation
```

Autoscaler는 아래 AWS 준비 1~5단계를 완료한 뒤 관리자가 별도로 적용한다.
[공식 Helm 차트](../../gitops/official-charts/cluster-autoscaler/chart.lock.yaml) 9.61.0의 기본 앱 버전은 1.37.0이다.
[EKS values](../../gitops/official-charts/cluster-autoscaler/eks/values.yaml)는 기존 EKS 1.36에 맞춰 v1.36.0 이미지와 digest를 고정한다.
[렌더링 스크립트](../../gitops/official-charts/cluster-autoscaler/render.sh)는 원본 패키지의 SHA-256을 확인한 뒤
Helm으로 Deployment를 생성한다. Kustomize로 기존 상태 확인 주기와 포트 이름을 적용하고 기존 Pod Identity용 ServiceAccount와 RBAC를 결합한다.
기존과 같은 이름으로 갱신하므로 별도 Helm Release를 설치하지 않는다. 첫 적용 시 차트의 Pod 라벨과 기본 환경변수가 추가되어 Pod가 교체될 수 있다.

```sh
# 저장소 루트에서 실행한다. Helm, kubectl, shasum이 필요하다.
manifest=$(mktemp)
sh infrastructure/gitops/official-charts/cluster-autoscaler/render.sh > "$manifest" && kubectl diff -f "$manifest"
# 렌더링 성공과 변경 내용을 확인한 뒤에만 적용한다.
kubectl apply -f "$manifest"
kubectl -n kube-system rollout status deployment/cluster-autoscaler
```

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
