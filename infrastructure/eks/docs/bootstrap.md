# 빈 EKS에 GovBiz 최초 설치

먼저 [백업용 S3와 Pod Identity](reliability.md)를 준비합니다. 비공개 입력을 완성한 뒤 Terraform으로 Argo CD와 대시보드를 설치하고, `bootstrap.py --install`로 서비스 등록을 시작합니다. 설치 도구는 Core·AI 등록 전에 Argo Rollouts와 Prometheus를 설치하고 업무 서비스와 평가 실행기가 준비된 후 MySQL 백업 전용 Application을 등록합니다.

[Argo CD 선언](../../gitops/argocd/README.md)에서 EKS용 프로젝트와 앱을 읽습니다. 업무 서비스는 첫 배포 태그를 확인한 뒤 등록합니다.

[bootstrap.py](../scripts/bootstrap.py)는 이미 생성된 시드니 `govbiz-eks` 클러스터에 처음으로 GovBiz를 설치합니다.
기존 Deployment 내보내기, 복원 기록, 이전 PVC, Application 패치가 필요하지 않습니다.
[EKS 관리 경로](../terraform/README.md#eks-관리-경로)에 등록한 공인 IP를 사용하는 관리자 PC에서 실행합니다. CodeBuild는 계속 클러스터 읽기 권한만 사용합니다.

설치 계획을 만들 때 `bootstrap.py`의 `OFFICIAL_APPS`에서 Qdrant·Prefect·Langfuse의 Application 이름을 가져옵니다.
`index_inventory()`는 설치 예정 PVC를 네임스페이스·종류·이름으로 구분합니다. 같은 리소스가 두 번 포함되거나 목록에 Secret이 섞이면 설치 준비를 중단합니다.

## 설치 전 준비

- [시드니 Terraform 설정](../terraform/README.md)으로 application·observability 노드 그룹을 준비합니다.
  두 그룹 모두 `govbiz.io/http-pool=shared` 라벨이 필요합니다. EBS CSI 드라이버, AWS Load Balancer Controller의
  `alb` IngressClass, Metrics Server, NetworkPolicy를 지원하는 CNI와 외부 이미지·Git 저장소 접근이 필요합니다.
- [배포 기반 설정](continuous-deployment.md#최초-연결-순서)에서 ECR 5개, CodeConnections, CodeBuild, EKS access entry,
  GitHub의 `eks-production` 환경과 저장소 변수, webhook을 준비합니다. 새 클러스터에 기존 Application이나 DB를 먼저 설치하지 않습니다.
  `ilil1/GovBiz`의 최신 main에 필수 CI가 모두 통과한 뒤 `EKS_RELEASE_ENABLED=true`로 설정합니다.
- 깨끗한 Git 체크아웃에서 Python 3.13, [PyYAML](../../gitops/scripts/requirements.txt),
  kubectl, Terraform 1.14.7, AWS CLI, GitHub CLI와 Git을 사용합니다. 시드니 계정의 EKS 관리자와 workflow 실행 권한이 있는 GitHub 계정으로 로그인합니다.
  저장소가 비공개라면 Argo CD에 **해당 저장소 읽기 전용** 자격증명을 별도로 공급합니다.

- 설치 계정에는 `deploy/eks/foundation`, `deploy/eks/release-rbac`, `deploy/eks/mysql-backup` 브랜치 발행 권한이 필요합니다. Argo Rollouts에는 `deploy/eks/argo-rollouts/2.40.5`, Prometheus에는 `deploy/eks/observability/prometheus/31.3.1`, Grafana에는 `deploy/eks/observability/grafana/15.5.0` 발행 권한이 필요합니다. 기반 리소스·RBAC·백업 브랜치는 클러스터 리소스와 배포 권한, MySQL 접근에 영향을 주므로 설치 관리자와 승인된 배포 워크플로만 쓸 수 있도록 보호합니다. 이후 EKS 플랫폼 발행 시 각 디렉터리가 변경된 경우에만 해당 브랜치를 갱신합니다.
- 기존 설치에서 같은 설정으로 재실행하면 업무 서비스가 정상이라면 재배포 없이 기반 리소스와 검증 권한의 동기화를 확인합니다. 최초 등록 전 기존 권한이나 대상이 다르거나 다른 Argo CD Application이 관리 중이면 중단합니다.
- 선택 단계인 [Cluster Autoscaler 설치](autoscaling.md#cluster-autoscaler-설치)에서는 설치 도구가 기존 리소스 충돌을 검사하고 Argo CD가 Kustomize로 RBAC를, 공식 Helm 차트로 Deployment를 생성합니다. 관리자 PC에 Helm은 필요하지 않습니다. AWS 준비가 덜 된 경우에도 기본 서비스는 설치됩니다.

## 비공개 입력과 오프라인 확인

저장소 루트에서 실행합니다. `--init`은 권한 0600의 새 파일을 만들며 기존 파일을 덮어쓰지 않습니다.

```sh
config="$HOME/govbiz-eks-private.json"
python3.13 -B infrastructure/eks/scripts/bootstrap.py "$config" --init
```

- MinIO Client 이미지는 [Langfuse EKS 설정](../../gitops/official-charts/langfuse/eks/values.yaml)의 Job에서 digest로 고정합니다.
  기존 입력 파일을 재사용하면 이전 `images.mc`와 Git의 이미지를 비교하고 입력 파일에서 `images` 항목을 제거합니다. 기존 Secret 값은 유지합니다.
  MySQL·Redis·Elasticsearch·RabbitMQ 이미지는 각 차트의 EKS 설정을 사용합니다.
  배포 전에 노드 아키텍처, 레지스트리 접근 권한과 Elasticsearch의 `analysis-nori` 포함 여부를 확인합니다.
- `external`에 OpenAI·공고 제공처 키와 초기 Langfuse 관리자 이메일·비밀번호(12자 이상)를 입력합니다.
  비공개 저장소는 `repositoryToken`에 읽기 전용 토큰을 입력합니다. 공개 저장소는 빈 문자열로 둡니다.
- `generated`에는 DB 계정 비밀번호와 서비스 간 인증값, [Langfuse 최초 프로젝트 키](https://langfuse.com/self-hosting/administration/headless-initialization) 등이 생성됩니다.
  변경 없이 보호된 위치에 보관합니다. `GOVBIZ_PROXY_SECRET`은 이후 외부 API 연결 시 CloudFront 원본 설정과 일치시킵니다.
  파일과 Secret 본문을 Git, 채팅, CI 로그에 넣지 않습니다.

```sh
python3.13 -B infrastructure/eks/scripts/bootstrap.py "$config"
```

이 명령은 단계별 리소스 개수만 출력합니다. 업무 앱의 Secret·PVC 참조를 읽을 때 EKS Overlay를 렌더링합니다.
등록 계획에는 단계별 AppProject와 Application의 이름, 종류, 네임스페이스만 포함합니다.
공식 차트의 배포 브랜치는 각 차트의 `chart.lock.yaml` 버전으로 결정합니다.
CI에서 계획의 대상과 [단계별 Kustomization](../../gitops/argocd/applications/eks/)의 렌더링 결과가 일치하는지 확인합니다.
CI에서 DB·외부 솔루션 차트와 Gateway Overlay를 검증합니다. 오프라인 계획은 실제 이미지 접근 권한이나 키의 유효성을 확인하지 않습니다.

## Argo CD와 대시보드 설치

[Argo CD Terraform 절차](../terraform/argocd/README.md#설치-순서)로 `govbiz-gitops` Namespace와 `argocd` 릴리스를 준비합니다.
`--installation-id`는 완성된 입력을 검증한 뒤 설치 ID만 출력합니다. 해당 ID로 소유자를 확인하므로 이후에도 같은 비공개 파일을 사용합니다.
Terraform 적용에 실패하거나 기존 설치와 충돌하면 다음 단계로 진행하지 않습니다.

## 실제 설치

아래 명령은 AWS 리소스와 GitHub Actions를 사용합니다. EBS·내부 ALB·빌드 비용이 발생합니다.
기본 설정으로 10Gi PVC 11개를 만들고 공식 차트가 Qdrant 10Gi와 Prefect 1Gi를 추가로 요청합니다.
새 설치에만 사용합니다. EKS 자체, IAM과 외부 인증 연결, CloudFront·Vercel, 공고 수집과 유료 AI 색인은 별도입니다.

```sh
python3.13 -B infrastructure/eks/scripts/bootstrap.py "$config" --install "$AWS_ACCOUNT_ID"
```

1. AWS 계정과 대상 클러스터, 최신 main의 필수 CI, 노드 라벨과 설치 도구를 확인합니다.
2. 설치 도구가 Namespace와 대시보드 Service의 설치 ID 및 Helm 소유권을 확인합니다. CRD 3개와 컨트롤러, 저장소 서버와 대시보드가 준비된 뒤 다음 단계로 진행합니다. 재시도할 때도 같은 확인을 거치며 릴리스를 수정하지 않습니다. 비공개 저장소를 사용하면 이 단계에서 저장소 접근용 Secret을 먼저 만듭니다.
3. 설치 도구가 기존 리소스 소유권을 확인하고 필수 CI를 통과한 main 커밋을 `deploy/eks/foundation`에 발행합니다. 전용 Application을 등록하면 Argo CD가 [업무용 Namespace 3개, StorageClass, PVC 11개](../../gitops/cluster/eks/)를 Kustomize로 동기화합니다. 설치 도구가 해당 리비전의 Synced 상태와 실제 리소스를 확인한 뒤 업무용 Secret을 생성합니다.
   `WaitForFirstConsumer` 정책으로 첫 Pod가 배치될 때 EBS가 연결됩니다. 이 단계에서만 PVC가 Pending인 동안 Application의 Progressing 상태를 허용합니다.
4. 설치 도구가 필수 CI를 통과한 main 커밋을 `origin`의 `deploy/eks/release-rbac` 브랜치에 발행하고 전용 AppProject와 Application을 등록합니다. Argo CD가 [Kustomize 설정](../../gitops/argocd/release-rbac/)을 동기화하면 설치 도구가 해당 리비전과 실제 Role·RoleBinding 6개의 권한 및 대상을 확인합니다. 실패하면 배포 요청을 보내지 않습니다.
   설치 도구는 [Argo Rollouts 전용 Application](../../gitops/argocd/applications/eks/platform/argo-rollouts/)을 등록합니다. Argo CD가 공식 차트 2.40.5와 승인된 Git 설정을 동기화하고 CRD 5개와 v1.8.3 컨트롤러가 준비돼야 다음 단계로 진행합니다. 기존 직접 설치본이 있으면 [소유권 확인 절차](reliability.md#argo-rollouts-설치와-보존-정책)를 먼저 확인합니다.
   업무 Application 5개가 모두 없으면 설치 도구가 [배포 워크플로](../../../.github/workflows/eks-release.yml)를 `target=bootstrap`으로 한 번 호출합니다. 같은 소스 커밋의 필수 CI를 확인한 뒤 두 작업이 병렬로 실행됩니다.
   - `platform-publish`는 변경된 플랫폼의 태그와 공식 차트 values 브랜치를 발행합니다.
   - `bootstrap-backend`는 CodeBuild에서 업무 Application 5개, Core·AI Rollout 2개와 Deployment 3개가 모두 없는지 빌드 전과 태그 발행 직전에 확인합니다. 하나라도 남아 있거나 조회에 실패하면 발행을 중단합니다. 검증을 통과하면 ECR 이미지 5개와 업무 배포 태그를 발행합니다.
5. 설치 도구는 같은 실행 ID의 `platform-publish` 작업 성공과 태그·브랜치를 확인합니다. 이때 `bootstrap-backend`는 업무 Application 등록을 기다릴 수 있으므로 워크플로 전체의 완료를 기다리지 않습니다.
   DB·외부 솔루션 9개와 API Gateway의 AppProject·Application 소유권을 모두 확인한 뒤 두 디렉터리에서 각각 `kubectl create -k`를 병렬 실행합니다. 9개는 MySQL 3개, Redis, Elasticsearch, RabbitMQ, Qdrant, Prefect, Langfuse입니다.
   Langfuse는 [Sync Wave](../../gitops/official-charts/README.md#langfuse-초기-설치와-애플리케이션-동기화)로 저장소를 준비합니다. 버킷 생성 Job이 성공하면 Web·Worker를 적용합니다.
   10개 Application을 매 회차 병렬 조회합니다. 먼저 정상화된 대상도 다시 확인하며 같은 회차에 10개 모두 동기화 작업이 성공하고 Synced·Healthy여야 다음 단계로 넘어갑니다.
6. 설치 도구는 [GitHub 실행 API](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)가 반환한 실행 ID로 `govbiz-eks/v1.<실행 ID>.1`을 찾습니다. 발행 기록의 소스 SHA·AWS 대상·이미지 5개를 검증하고 등록 직전에 main과 필수 CI, 최신 원격 태그를 다시 확인합니다.
   이후 [Prometheus](../../gitops/docs/prometheus.md)를 별도 등록합니다. 공식 차트 버전과 Git 리비전이 모두 일치하고 동기화가 성공한 뒤 Synced·Healthy가 확인돼야 업무 서비스를 등록합니다. Prometheus와 Grafana는 `govbiz-observability`에 배포하고 Pod 탐색용 Role과 RoleBinding은 `govbiz-msa`에 둡니다. 기존 Application이 이전 네임스페이스를 가리키면 [전환 절차](../../gitops/docs/prometheus.md#기존-설치-전환)를 먼저 확인합니다.
7. 서비스 태그 5개가 모두 같은 최초 배포 커밋을 가리키는지 확인한 뒤 10개 Application의 상태를 다시 확인합니다. 재확인 중 이상이 생기면 남은 대기 시간 안에 복구를 기다리고 태그도 다시 검증합니다. [서비스별 디렉터리](../../gitops/argocd/applications/eks/services/)에서 Ops·Catalog·AI·Core를 병렬 등록합니다. 네 Application이 같은 조회 회차에 모두 최초 배포 커밋으로 동기화되고 정상 상태가 되면 평가 실행기를 등록합니다. CodeBuild는 업무 태그 발행 후 등록 대기와 배포 결과 확인에 최초 설치에서 최대 100분(기존 공통 상한 유지), 일반 배포에서 최대 20분을 사용합니다.
   EKS의 PreSync가 빈 Ops DB를 초기화하고, PostSync가 실행 환경을 확인합니다.
   도구는 Argo의 Synced·Healthy를 확인합니다. 정확한 Git revision·이미지·hook·최종 CI는 Actions의 `bootstrap-backend` 작업에서 확인합니다.
   최초 설치 명령은 Vercel 전환을 제외합니다. 이후 일반 main 배포는 웹 전환까지 포함합니다.

8. [MySQL 백업](reliability.md#mysql-정기-백업의-gitops-관리)은 동일 설치의 소유권과 PVC 규격을 확인한 뒤 `govbiz-mysql-backup`을 등록합니다. Argo CD가 CronJob 3개, 백업용 PVC 3개, ServiceAccount 2개와 스크립트 ConfigMap을 동기화합니다. 새 PVC는 첫 예약 작업이 실행돼야 연결될 수 있어 최대 30분 기다립니다. 최초 전체 백업과 후속 로그의 S3 업로드 성공은 별도로 확인합니다.

9. 이후 Cluster Autoscaler의 AWS 조건을 확인합니다. 준비가 덜 된 경우 `Cluster Autoscaler deferred`와 원인을 출력합니다. AWS 조회 실패와 리소스 충돌은 오류로 보고합니다.
   AWS 준비 후 같은 입력 파일과 계정으로 위 `--install` 명령을 다시 실행합니다. 같은 설치의 Secret·PVC와 필수 등록이 모두 있고 앱이 Synced·Healthy이면 업무 배포를 건너뛰고 기반 리소스와 RBAC 동기화를 확인한 뒤 Autoscaler 설치를 재시도합니다.

10. Autoscaler가 보류되더라도 [Grafana](../../gitops/docs/grafana.md)를 별도로 등록합니다. `govbiz-observability`에 관리자 Secret을 설치 단위로 생성하고 Argo CD의 차트 버전·Git 리비전과 Synced·Healthy 상태를 확인합니다. 이 단계에서 실패하면 원인을 해결하고 같은 설치 입력으로 재시도합니다. 웹 전환의 필수 Application 15개와 Canary 판정 조건은 유지합니다.

## 단계별 등록과 재시도

[bootstrap.py](../scripts/bootstrap.py)는 각 단계에서 AppProject와 Application의 이름과 소유권을 모두 확인합니다.
배포 워크플로를 요청하기 전에 업무 서비스와 평가 실행기의 AppProject·Application 5쌍을 모두 조회합니다. 다른 설치가 관리하는 항목이 하나라도 있으면 요청을 중단합니다.
단계 전체가 비어 있으면 Git 디렉터리를 직접 지정해 `kubectl -n govbiz-gitops create -k <경로> --field-manager=govbiz-bootstrap-<설치 ID>`를 실행합니다.
임시 Kustomization을 만들거나 Git 파일을 수정하지 않습니다.

| 순서 | Git 디렉터리 | 다음 단계로 넘어가는 조건 |
| --- | --- | --- |
| 기반 | [foundation](../../gitops/argocd/applications/eks/foundation/) | 대상 커밋 동기화 후 소유권·스토리지 설정 확인 |
| 권한 | [release-rbac](../../gitops/argocd/applications/eks/release-rbac/) | Synced·Healthy 및 실제 조회 권한 확인 후 배포 요청 |
| 1 | [platform](../../gitops/argocd/applications/eks/platform/) | Gateway와 병렬 등록 후 10개 모두 Succeeded·Synced·Healthy |
| 1 | [gateway](../../gitops/argocd/applications/eks/gateway/) | DB·외부 솔루션과 병렬 등록 후 동일한 10개 상태 확인 |
| 2 | [업무 서비스 4개](../../gitops/argocd/applications/eks/services/) | 병렬 등록 후 네 서비스 모두 동기화 작업이 Succeeded이고 Synced·Healthy |
| 3 | [평가 실행기](../../gitops/argocd/applications/eks/services/evaluation-runner/) | 실행기 동기화와 PostSync 성공 및 정상 상태 확인 |
| 4 | [mysql-backup](../../gitops/argocd/applications/eks/mysql-backup/) | 승인 리비전의 Succeeded·Synced·Healthy 및 리소스 소유권 확인 |
| 5 | [cluster-autoscaler](../../gitops/argocd/applications/eks/platform/cluster-autoscaler/) | AWS 준비 시 등록 및 정상 동기화 확인, 미준비 시 보류 |

최초 설치에서는 업무 서비스 배포 성공 후 GitHub Actions의 [platform-rollout](continuous-deployment.md#웹-빌드-전-상태-및-배포-리비전-검증)가 Application 15개의 상태를 병렬 조회하고 플랫폼 10개의 배포 리비전을 확인합니다. `release-check`와 웹 빌드, 도메인 전환은 생략합니다.

DB·외부 솔루션과 Gateway의 대기 시간은 동시에 시작합니다. Gateway는 30분 안에 준비되어야 하며 10개 전체의 동기화 대기 상한은 50분입니다. Langfuse 버킷 Job 6회에 각 5분, Argo CD 재시도 간격 합계 12분 30초와 준비 시간을 고려했습니다. AWS 준비 후 별도로 등록하는 Cluster Autoscaler는 최대 30분 기다립니다. 최초 설치용 GitHub Actions 작업의 상한 165분에는 이미지 빌드와 업로드 시간도 포함됩니다.

Argo CD가 최초 시도 후 최대 5회 재시도합니다. 설치 스크립트는 다시 등록하지 않고 진행 중인 작업이 끝나고 `Succeeded`·`Synced`·`Healthy`가 확인될 때까지 기다립니다. 플랫폼이나 Gateway가 최종 실패(`Failed`·`Error`)하거나 시간 초과하면 업무 서비스 등록 전에 중단합니다. 설치 스크립트의 시간 초과는 Argo CD 작업을 취소하지 않습니다.

[서비스별 Application](../../gitops/argocd/applications/eks/services/)과 [API Gateway Application](../../gitops/argocd/applications/eks/gateway/govbiz-api-gateway.yaml)에 자동 동기화와 태그 범위를 선언합니다. Core·AI·API Gateway는 복제본 수에 별도 비교 예외를 두지 않습니다.
플랫폼 단계에서 제품별 Helm Application이 PDB 8개를, 업무 단계에서 서비스별 Kustomize Application이 [PDB 5개](autoscaling.md#pdb와-autoscaler-적용)를 동기화합니다. [관리 대시보드](argocd-dashboard.md)는 설치 후 Gateway의 인증서·접근용 Secret과 CloudFront의 허용 IP를 설정해야 외부에서 접속할 수 있습니다.
HPA의 최소·최대 복제 수와 CPU 목표는 [EKS Overlay](../../gitops/applications/overlays/eks/)에서 관리합니다. CI는 Core·AI Rollout에 고정 복제본 수가 없는지 확인합니다. 최초 업무 배포 태그를 발행할 때는 서비스별 Application 선언 5개의 소스 경로, 배포 대상과 동기화 정책을 검증합니다.
설치 도구는 Application의 spec을 수정하지 않습니다.

- 같은 `govbiz.io/bootstrap` 라벨이 있으면 건너뜁니다. 다른 설치의 라벨이 있거나 삭제 중이면 쓰기 전에 중단합니다.
- 생성 직후 라벨을 기록하기 전에 중단될 수 있습니다. 라벨이 없으면 Kubernetes의 `managedFields`에서 같은 설치 ID의 생성 요청이 `spec`을 관리하는지 확인합니다. 일치하지 않으면 중단합니다. 이 기록은 재시도 구분용이며 접근 권한은 Kubernetes RBAC가 관리합니다.
- 설치 라벨을 기록할 때 UID와 `resourceVersion`을 함께 보냅니다. 조회 이후 교체되거나 변경된 리소스는 덮어쓰지 않습니다.
- 한 단계의 일부만 생성됐다면 해당 단계에만 `kubectl kustomize`를 실행합니다. 누락된 항목에만 설치 라벨과 최종 설정을 포함해 `kubectl create -f -`로 생성합니다. 이름이 충돌해도 기존 항목을 수정하거나 삭제하지 않습니다.

Gateway와 플랫폼은 서로 독립적으로 등록됩니다. 한쪽만 성공하면 성공한 쪽을 유지하며 다른 쪽의 누락된 리소스만 다시 생성합니다. 일부만 생성된 경우 원인을 해결한 뒤 같은 설정 파일로 다시 실행합니다.
다른 설치의 namespace·Secret·PVC 등을 자동 인계하거나 삭제하지 않습니다.
일부 워크로드만 있거나 동기화 이력이 있는 앱의 워크로드가 전부 사라진 경우에는 자동 신규 설치로 처리하지 않습니다.
- 업무 AppProject만 생성됐다면 새 실행의 태그를 확인한 뒤 누락된 Application을 등록합니다. 네 서비스 중 어느 하나만 먼저 등록됐거나 평가 실행기 Application이 남아 있어도 최초 발행을 반복하지 않습니다. 예를 들어 Catalog 등록 후 Ops 생성이 실패하면 새 평가 실행기 등록을 중단하고 Catalog를 유지합니다. 필수 설치가 미완료라면 `target=platform`을 실행한 뒤 빠진 서비스만 등록하고 기존 태그의 동기화 결과를 확인합니다.
권한·네트워크 문제를 해결하고 실패한 Job, Application과 Actions 로그를 먼저 확인합니다. 실패한 리소스를 자동 삭제하거나 DB를 초기화하지 않습니다.
이전 운영 데이터를 옮기는 작업은 [기존 환경 이전 절차](../README.md)를 사용합니다.

## 기존 설치와 볼륨 보존

기존 설치는 원래 사용한 입력 파일로 `--install`을 한 번 다시 실행해 누락된 Application을 등록합니다. 설치 ID가 일치하는 기존 리소스를 그대로 사용합니다. 다른 설치의 라벨, 다른 Application의 추적 정보, 삭제 중인 리소스, 다른 StorageClass 또는 용량 축소 요청을 발견하면 발행 전에 중단합니다. 신규 리소스는 해당 설치가 등록한 Application의 추적 정보로 확인합니다.

기존에 `bootstrap.py`가 생성한 백업 CronJob과 백업용 PVC는 삭제하지 않습니다. `govbiz-mysql-backup`이 같은 이름의 리소스를 이어서 관리합니다. 기존 백업용 PVC의 용량은 50Gi와 일치해야 합니다. 이전 스크립트 ConfigMap은 실행 중인 작업의 참조를 확인할 때까지 유지합니다. 이후 백업 설정 변경은 플랫폼 배포로 반영합니다.

[기반 리소스](../../gitops/cluster/eks/Kustomization)에 `Prune=false`와 `Delete=false`를 적용합니다. Git에서 제거하거나 Application을 삭제해도 자동으로 지우지 않습니다. StorageClass는 `Retain`으로 유지합니다. 네임스페이스나 PVC를 직접 삭제하는 작업까지 막지는 않으며 데이터 백업은 별도로 필요합니다. Qdrant와 Prefect의 PVC는 계속 공식 차트가 관리합니다.
