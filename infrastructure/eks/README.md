# GovBiz EKS 운영 안내

시드니 EKS에 백엔드와 평가 환경을 설치합니다. 웹은 Vercel에서 배포합니다.

## 설치와 운영 순서

1. [노드와 네트워크 구성](docs/sydney-demo.md)을 확인하고 [Terraform 설치 절차](terraform/README.md)에 따라 관리 IP와 계정을 지정해 AWS 인프라를 준비합니다.
2. [Core·AI Canary와 MySQL 백업·복구](docs/reliability.md)의 S3 및 Pod Identity를 준비하고 [최초 설치 안내](docs/bootstrap.md)에 따라 [Terraform으로 Argo CD와 대시보드](terraform/argocd/)를 설치합니다. 이후 [bootstrap.py](scripts/bootstrap.py)로 클러스터 기본 리소스와 Argo CD 애플리케이션을 등록합니다.
3. [API 진입점](docs/api-entrypoint.md)에서 내부 ALB와 CloudFront 연결을 확인합니다.
4. [자동 배포](docs/continuous-deployment.md)와 [Argo CD 동기화](docs/argo-cd.md)를 확인합니다. [대시보드](docs/argocd-dashboard.md)는 Argo CD와 함께 설치하고 외부 접속을 별도로 설정합니다.
5. 웹 배포가 필요하면 [Playwright 화면 검사](docs/continuous-deployment.md#운영-웹-화면-검증)가 Vercel 신규 배포의 홈·로그인을 PC와 모바일에서 먼저 확인합니다. 통과한 배포만 운영 도메인으로 전환하고, 전환 후에는 운영 화면과 배포 버전을 다시 확인합니다.

## 디렉터리별 관리 범위

| 경로 | 관리 대상 |
| --- | --- |
| [terraform](terraform/) | VPC·EKS·IAM·ECR·CodeBuild·MySQL 백업 S3·CloudFront |
| [terraform/argocd](terraform/argocd/) | govbiz-gitops Namespace와 Argo CD·대시보드 Helm 릴리스 |
| [GitOps 기반 리소스](../gitops/cluster/eks/) · [배포 검증 권한](../gitops/argocd/release-rbac/) | Argo CD가 동기화하는 Namespace, StorageClass, PVC와 읽기 전용 권한 |
| [자동 확장 안내](docs/autoscaling.md) | [Cluster Autoscaler](../gitops/official-charts/cluster-autoscaler/)와 [서비스별 PDB](docs/autoscaling.md#pdb와-autoscaler-적용) |
| [scripts](scripts/) | [최초 설치](scripts/bootstrap.py), [이미지 발행과 웹 배포](scripts/release.py), [배포 태그 발행과 동기화 확인](scripts/gitops.py) |
| [백업 Base](../gitops/reliability/base/) · [EKS Overlay](../gitops/reliability/overlays/eks/) | [MySQL 백업 Application](../gitops/argocd/applications/eks/mysql-backup/)이 동기화하는 Core·Catalog·Ops의 CronJob, 백업용 PVC, ServiceAccount, 스크립트 ConfigMap |
| [MySQL 복구 절차](docs/reliability.md#삭제된-공고만-선택-복구) | Core·Catalog의 [삭제 시각·건수로 복원](docs/reliability.md#공고-삭제-시각과-건수로-선택하기) 후 [트랜잭션별 일괄 복구](docs/reliability.md#선택한-삭제-트랜잭션-일괄-복구) 또는 [개별 공고 선택](scripts/recover_programs.py). [수동 GTID 복원](scripts/restore_mysql.py)은 기존 개별 선택 지원 |
| [docs](docs/) | 설치와 운영 절차 |

API Gateway는 [공통 Base](../gitops/applications/base/api-gateway/)와 [EKS Overlay](../gitops/applications/overlays/eks/api-gateway/)에서 관리합니다.

[평가 실행기의 외부 HTTPS 설정](docs/continuous-deployment.md#eks-유료-평가와-실행기-외부-통신)은 EKS Overlay에서 관리합니다.
