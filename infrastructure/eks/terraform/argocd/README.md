# EKS의 Argo CD와 대시보드 설치

[시드니 AWS 인프라](../README.md)가 준비되면 이 디렉터리에서 Terraform을 한 번 더 실행합니다.
AWS와 같은 상태 버킷에서 별도 키 `govbiz/sydney/argocd.tfstate`를 사용합니다.
AWS 리소스만 계획할 때 Kubernetes API가 필요하지 않습니다. 로컬 kind와 Compose에는 이 단계를 실행하지 않습니다.

| 관리 대상 | 담당 |
| --- | --- |
| `govbiz-gitops` Namespace와 `argocd` Helm 릴리스 | [Terraform](argocd.tf) |
| Secret 생성, 배포 순서, Application·AppProject 등록과 결과 확인 | [bootstrap.py](../../scripts/bootstrap.py) |
| 업무 서비스, 저장소, Argo Rollouts와 모니터링 도구 동기화 | [Argo CD](../../../gitops/argocd/README.md) |

## 설치 순서

1. 필수 CI를 통과한 최신 main에서 [최초 설치 준비와 비공개 입력](../../docs/bootstrap.md#비공개-입력과-오프라인-확인)을 마칩니다. 두 노드 그룹과 네트워크 정책, 클러스터 관리자 권한을 확인합니다.
2. Terraform 1.14.7, AWS CLI, kubectl과 PyYAML이 설치된 Python 3.13 환경을 사용합니다. 후처리가 `python3`를 실행하므로 같은 가상 환경을 활성화합니다.
3. [AWS 상태 버킷의 계정과 접근 설정](../README.md#최초-설치-준비)을 확인합니다. 저장소 루트에서 다음 명령으로 계획을 생성합니다. `config`는 완성된 기존 비공개 파일의 경로입니다.

```sh
set -eu
umask 077
export AWS_PROFILE=govbiz-eks AWS_REGION=ap-southeast-2
: "${TF_STATE_BUCKET:?}" "${AWS_ACCOUNT_ID:?}"
config="$HOME/govbiz-eks-private.json"
dir=infrastructure/eks/terraform/argocd
python3 -c 'import yaml'
aws sts get-caller-identity
owner=$(python3 -B infrastructure/eks/scripts/bootstrap.py "$config" --installation-id)
terraform -chdir="$dir" init -lockfile=readonly -backend-config="bucket=$TF_STATE_BUCKET" \
  -backend-config="allowed_account_ids=[\"$AWS_ACCOUNT_ID\"]"
terraform -chdir="$dir" plan -var="account_id=$AWS_ACCOUNT_ID" \
  -var="installation_id=$owner" -out=argocd.tfplan
```

[공급자 설정](providers.tf)은 계정과 시드니 `govbiz-eks`의 ARN 및 ACTIVE 상태를 확인합니다.
두 공급자 모두 해당 클러스터의 API 주소와 CA를 사용하며 [AWS CLI](https://docs.aws.amazon.com/cli/latest/reference/eks/get-token.html)로 인증합니다.
다른 클러스터의 `KUBE_*`·`HELM_KUBE*` 환경 변수가 없는 셸에서 실행합니다.
비공개 JSON은 Terraform에 전달하지 않습니다. 설치 ID는 기존 소유권 라벨과 같은 값입니다.

4. 신규 계획에는 Namespace와 Helm 릴리스 두 건만 생성됩니다. 삭제·교체·예상 밖 수정이 있으면 중단합니다. 확인한 계획과 소스가 그대로일 때만 아래 명령을 실행합니다.

```sh
terraform -chdir="$dir" apply argocd.tfplan
```

5. 적용 성공 후 [업무 서비스 최초 설치](../../docs/bootstrap.md#실제-설치)를 진행합니다. [대시보드 외부 접속](../../docs/argocd-dashboard.md)은 별도로 설정합니다.

## 소유권과 재시도

- Terraform은 기존 Namespace와 `argocd-server` Service의 `govbiz.io/bootstrap` 라벨, Service의 Helm 릴리스 이름 및 네임스페이스를 확인합니다. 삭제 중이거나 소유자가 다르면 중단합니다. 강제 교체·인수와 상태에 없는 동명 릴리스의 업그레이드를 허용하지 않습니다. 두 리소스에는 `prevent_destroy`를 설정했습니다.
- 이전 Helm CLI 설치의 릴리스 라벨은 새 Service 라벨과 별개입니다. 기존 설치가 남아 있거나 상태가 유실됐다면 적용을 중단하고 기존 상태, Namespace 및 릴리스 소유자를 먼저 확인합니다. 이름만으로 자동 인수하거나 재설치하지 않습니다.
- 같은 상태와 비공개 파일을 보존합니다. Terraform 단계에서 실패하면 원인을 해결한 후 새 계획을 검토합니다. Application 등록 도중 중단된 경우에는 같은 파일로 `bootstrap.py --install`을 다시 실행합니다.
- [공식 차트](../../../gitops/official-charts/argo-cd/) 10.9.6과 공통·EKS values를 사용합니다. [Helm 공급자](https://registry.terraform.io/providers/hashicorp/helm/3.3.0/docs/resources/release)는 Helm 4 CLI의 서버 측 적용 옵션을 사용하지 않습니다. 공급자의 `postrender`가 기존 [후처리](../../../gitops/scripts/helm/plugins/govbiz-argocd/render.py)를 직접 호출합니다. 차트 체크섬과 후처리 코드, Argo CD 설정의 해시를 릴리스 설명에 기록해 경로가 같은 파일의 변경도 계획에 반영합니다.
