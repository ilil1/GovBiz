# 시드니 AWS 인프라와 Argo CD 관리

Terraform으로 `ap-southeast-2`의 AWS 리소스를 관리합니다. 클러스터가 준비되면 [별도 Terraform 구성](argocd/)으로 Argo CD와 대시보드를 설치하고 [설치 도구](../docs/bootstrap.md)가 Application을 등록합니다. 이후 Argo CD가 Helm과 Kustomize 설정을 읽습니다. 로컬 kind와 Compose에는 Terraform이 필요하지 않습니다.

| 파일 | 관리 범위 |
| --- | --- |
| [argocd/](argocd/) | AWS와 별도 상태로 관리하는 govbiz-gitops Namespace와 Argo CD Helm 릴리스 |
| [network.tf](network.tf) | VPC `10.80.0.0/16`, 2개 AZ의 공용·사설 서브넷, IGW, NAT 1개와 경로 |
| [cluster.tf](cluster.tf) · [identity.tf](identity.tf) | EKS 1.36, 노드 그룹 2개, 로그 7일, Pod Identity, VPC CNI NetworkPolicy, CoreDNS, kube-proxy, EBS CSI |
| [release.tf](release.tf) | 사설 CodeBuild 실행기, IAM, 보안 그룹, EKS 읽기 그룹 연결, 변경 불가 태그를 쓰는 ECR 5개 |
| [archive.tf](archive.tf) | MySQL 백업 S3, 35일 수명 주기, 백업용 쓰기와 복원용 읽기 권한 분리 |
| [autoscaler.tf](autoscaler.tf) | 선택적으로 업무 노드 상한을 2대로 늘리고 해당 ASG의 탐색 태그와 전용 IAM·Pod Identity 관리 |
| [edge.tf](edge.tf) · [viewer](viewer/) | 기존 내부 ALB 조회, CloudFront VPC origin 하나, API·Langfuse 배포 및 접속 IP 확인 |

## AWS 접근 없이 검사

Terraform CLI 1.14.7, Helm 4.3.0, Python 3.13과 [PyYAML](../../gitops/scripts/requirements.txt)을 준비합니다. [AWS](.terraform.lock.hcl)와 [Argo CD](argocd/.terraform.lock.hcl) 각각의 잠금 파일로 공급자 버전을 고정합니다. 저장소 루트에서 실행합니다.

```sh
bash infrastructure/eks/scripts/check_terraform.sh
```

검사 도구는 임시 디렉터리에서 두 구성을 초기화하고 원격 상태를 열지 않습니다. 공급자 설치에는 레지스트리 또는 로컬 미러가 필요합니다. 포맷과 스키마, [AWS 모의 계획](tests/sydney.tftest.hcl), [Argo CD 신규 설치와 소유권 충돌](argocd/tests/argocd.tftest.hcl)을 검사합니다. 테스트에서만 [클라이언트 렌더링](argocd/tests/render.tf)을 활성화해 공급자가 생성한 매니페스트를 후처리하고 기존 Helm 4 결과와 [리소스별로 대조](argocd/tests/compare.py)합니다. Infra CI에서도 같은 검사를 실행합니다. CI와 일반 서비스 릴리스는 AWS 인프라를 적용하지 않습니다.

## 최초 설치 준비

이 절차는 빈 환경을 기준으로 합니다. **기존 리소스가 남아 있으면 적용 전에 아래 인수 절차를 확인합니다.** EKS를 삭제해도 ECR·백업 버킷·IAM·CloudFront 등이 남아 있을 수 있습니다.

1. 배포 커밋의 필수 CI 통과, 대상 계정, 시드니의 EKS 버전·인스턴스 가용성·한도와 비용 승인을 확인합니다. 먼저 아래 [EKS 관리 경로](#eks-관리-경로)를 준비합니다.
2. AWS CodeConnections에서 `ilil1/GovBiz` 접근을 승인하고 연결이 `AVAILABLE`인지 확인합니다. [입력 예시](terraform.tfvars.example)를 비공개 파일로 복사해 AWS 계정 ID, 연결 ARN과 신뢰하는 GitHub 사용자의 숫자 ID를 입력합니다. [배포 연결 절차](../docs/continuous-deployment.md#최초-연결-순서)에 따라 `deploy_https_cidrs`를 확인합니다. 연결 승인과 GitHub 환경 보호는 운영자 권한이 필요합니다.
3. 같은 계정 시드니 리전에 **전용 비공개 상태 버킷**을 먼저 준비합니다. 버전 관리, 암호화, 공개 접근 차단과 설치 담당자만의 읽기·쓰기 권한을 확인합니다. MySQL 백업 버킷과 분리합니다. [S3 백엔드](https://developer.hashicorp.com/terraform/language/backend/s3)는 `govbiz/sydney/terraform.tfstate`에 상태를 보관하고 `.tflock`으로 동시 수정을 막습니다. 잠금 객체에는 생성·읽기·삭제 권한이 필요합니다.

```sh
cd infrastructure/eks/terraform
export AWS_PROFILE=govbiz-eks AWS_REGION=ap-southeast-2
umask 077
cp -n terraform.tfvars.example terraform.tfvars
# terraform.tfvars를 편집하고 TF_STATE_BUCKET과 AWS_ACCOUNT_ID를 직접 지정한 뒤 진행
aws sts get-caller-identity
aws s3api head-bucket --bucket "$TF_STATE_BUCKET" --expected-bucket-owner "$AWS_ACCOUNT_ID"
aws s3api get-bucket-versioning --bucket "$TF_STATE_BUCKET"
aws s3api get-public-access-block --bucket "$TF_STATE_BUCKET"
terraform init -lockfile=readonly -backend-config="bucket=$TF_STATE_BUCKET" \
  -backend-config="allowed_account_ids=[\"$AWS_ACCOUNT_ID\"]"
terraform plan -out=sydney.tfplan
```

생성·수정·교체·삭제 목록을 검토합니다. 예상과 다른 교체 또는 삭제가 있으면 중단합니다. 승인 후에만 같은 폴더에서 `terraform apply sydney.tfplan`으로 검토한 계획을 적용합니다. 단계가 바뀌면 입력 파일의 기존 설정을 유지하고 새 계획을 만들어 다시 검토합니다. 실제 적용 시 비용이 발생합니다.

## EKS 관리 경로

[Kubernetes 관리 API](https://docs.aws.amazon.com/eks/latest/userguide/cluster-endpoint.html)는 사설 엔드포인트만 사용합니다. `kubectl`, Helm, Argo CD 설치와 복구 명령은 VPC 내부의 관리 호스트 또는 사설망에 연결된 관리자 PC에서 실행합니다. 서비스 사용자의 CloudFront 접속과 대시보드 IP 설정은 별도입니다.

- **신규 설치** · VPC를 만든 뒤 같은 VPC의 관리 호스트 또는 VPC용 CloudShell에 연결한 전용 보안 그룹 ID를 `admin_security_group_id`로 지정합니다. Terraform은 해당 그룹에서 클러스터로 가는 TCP 443만 허용합니다. 기본값 `null`이면 관리자용 규칙을 추가하지 않습니다. 호스트·VPN은 별도로 준비하고 관리자 IAM 주체에 필요한 EKS 접근 권한과 Kubernetes 권한을 확인합니다.
- **기존 클러스터** · 공개 접근을 닫기 전에 별도로 승인한 사설 관리 경로에서 API 호스트가 사설 IP로 해석되는지 확인합니다. 전용 kubeconfig로 `kubectl get nodes`와 설치·복구에 필요한 권한 검사(예: `kubectl auth can-i get deployments -n govbiz-msa`)를 수행합니다. 경로가 없거나 권한이 부족하면 전환을 중지합니다. 기존 인바운드 규칙을 그대로 쓰면 `null`을 유지합니다. 규칙을 인수할 때는 출발지 그룹을 지정하고 `aws_vpc_security_group_ingress_rule.admin_api[0]`으로 가져옵니다. 이전 `admin_cidr` 입력을 제거하고 전환 후 같은 검사를 반복합니다.

## 적용 순서

1. **기본 환경** · 처음에는 예시의 네 옵션을 끕니다. 노드는 `ap-southeast-2a` 사설 서브넷에서 두 그룹 각각 1대로 시작합니다. EKS 제어 영역과 내부 ALB는 두 AZ의 서브넷을 사용합니다. CodeBuild는 생성된 VPC·사설 서브넷·클러스터 보안 그룹을 직접 참조합니다. 배포 프로젝트 이름은 `terraform output -raw deploy_project_name`으로 확인합니다.
2. **클러스터 준비** · 전용 kubeconfig를 사용해 [AWS Load Balancer Controller와 전용 권한](../docs/api-entrypoint.md#실제-적용-전-준비), Metrics Server를 준비합니다. 컨트롤러 설치 시 `terraform output -raw vpc_id`를 사용합니다. 기존 [배포 연결 절차](../docs/continuous-deployment.md#최초-연결-순서)를 따라 GitHub 환경과 변수를 준비하고 승인한 운영자의 워크플로만 받도록 `enable_webhook = true`를 적용합니다. 새 클러스터의 읽기 권한은 최초 설치 중 첫 배포 요청 전에 동기화됩니다.
3. **선택적 자동 확장** · `enable_autoscaler = true`이면 업무 노드만 1~2대로 확장합니다. 실제 희망 수는 Autoscaler가 관리합니다. 해제할 때는 [축소 조건](../docs/autoscaling.md)을 확인하고 먼저 업무 노드를 안전하게 1대로 줄입니다. 기존 Autoscaler Application은 Terraform이 삭제하지 않습니다.
4. **Argo CD와 서비스 설치** · [비공개 입력 준비](../docs/bootstrap.md#비공개-입력과-오프라인-확인) 후 [Argo CD와 대시보드](argocd/)를 설치합니다. 이어서 [최초 설치](../docs/bootstrap.md#실제-설치)에서 `bootstrap.py`를 실행합니다. Terraform이 백업용 S3와 Pod Identity를 준비하고, Argo CD가 [MySQL 백업 CronJob과 백업용 PVC](../docs/reliability.md#mysql-정기-백업의-gitops-관리)를 동기화합니다.
5. **외부 경로** · [Gateway의 내부 ALB](../docs/api-entrypoint.md)가 정상일 때 `enable_api_edge = true`로 설정합니다. [컨트롤러 태그](https://kubernetes-sigs.github.io/aws-load-balancer-controller/latest/guide/ingress/annotations/#resource-tags)로 `govbiz-eks`와 `govbiz-msa/api-gateway`에 맞는 ALB 하나를 찾고 소유 계정·리전·VPC·내부 유형을 확인합니다. 조회한 ARN과 DNS가 원본에 연결됩니다. `terraform output -raw api_origin`을 Vercel에 등록합니다.
6. **선택적 대시보드** · [Argo CD](../docs/argocd-dashboard.md)는 `argo_allowed_ipv4`와 별도의 `argo_origin_secret`을 사용합니다. [Langfuse](../../gitops/applications/overlays/eks/api-gateway/README.md)는 `enable_langfuse_edge = true`, `langfuse_allowed_ipv4`, 별도의 `langfuse_origin_secret`을 사용합니다. 결과는 `terraform output -raw langfuse_origin`으로 확인합니다. 각 IP를 비우면 해당 화면의 외부 접속을 거부합니다.

두 origin 비밀값은 각각 Gateway Secret과 일치하는 64자리 소문자 16진수로 지정합니다. Vercel 프록시 비밀값을 재사용하지 않습니다. 보호된 입력 파일 또는 비밀 저장소를 통해 `TF_VAR_argo_origin_secret`, `TF_VAR_langfuse_origin_secret`으로 공급합니다. 이후 계획에도 같은 값을 공급합니다. Terraform의 [sensitive 설정](https://developer.hashicorp.com/terraform/language/manage-sensitive-data)은 일반 출력에서 값을 가리지만 상태와 저장한 계획에는 값이 남습니다. Git·CI 로그·아티팩트에 입력 파일, 계획, 상태 또는 JSON 덤프를 올리지 않습니다.

## 기존 자원 인수와 보존

- 이전 eksctl·CloudFormation 또는 다른 Terraform 상태가 관리하는 AWS 자원은 자동으로 인수하지 않습니다. AWS 계정과 리전, 이전 소유자, 이름·ARN·태그, 기존 백업과 연결된 EBS 볼륨을 확인합니다. 기존 스택의 관리 관계를 정리하기 전에 스택을 삭제하거나 두 도구에서 같은 자원을 동시에 변경하지 않습니다.
- 남겨 둔 자원은 원래 소유자에게서 보존한 채 분리됐는지 확인하고 승인 후 [가져오기](https://developer.hashicorp.com/terraform/language/import)를 진행합니다. 예를 들어 기존 Core 저장소는 `aws_ecr_repository.service["core-service"]`에 `govbiz-demo/core-service`를 연결합니다. S3는 버킷과 별도 리소스인 버전 관리·암호화·공개 차단·수명 주기까지 대조합니다. 기존 클러스터를 인수할 경우 네트워크 CIDR, 노드 템플릿, IAM 이름 등 원본 값과 일치하도록 조정해 무단 교체가 없도록 합니다.
- 백업 버킷과 ECR은 [prevent_destroy](https://developer.hashicorp.com/terraform/language/meta-arguments/lifecycle#prevent_destroy)를 사용합니다. 리소스 선언을 삭제하면 이 보호도 사라집니다. 전체 `destroy`를 운영 종료 수단으로 사용하지 않습니다. 종료 시 CloudFront 원본 의존성, Ingress·ALB, 백업, Retain 볼륨, 과금 중인 자원과 상태 보관을 각각 확인합니다.
