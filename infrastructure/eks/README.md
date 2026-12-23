# GovBiz EKS 운영 안내

시드니 EKS에 백엔드와 평가 환경을 설치합니다. 웹은 Vercel에서 배포합니다.

## 설치와 운영 순서

1. [노드와 네트워크 구성](docs/sydney-demo.md)을 확인하고 [클러스터 설정](cluster/cluster.yaml)의 관리자 접근 범위를 설치 환경에 맞춥니다.
2. [Core·AI Canary와 MySQL 백업·복구](docs/reliability.md)의 S3 및 Pod Identity를 준비하고 [최초 설치 안내](docs/bootstrap.md)에 따라 [bootstrap.py](scripts/bootstrap.py)로 클러스터 기본 리소스와 Argo CD 애플리케이션을 등록합니다.
3. [API 진입점](docs/api-entrypoint.md)에서 내부 ALB와 CloudFront 연결을 확인합니다.
4. [자동 배포](docs/continuous-deployment.md)와 [Argo CD 동기화](docs/argo-cd.md)를 확인합니다. [대시보드](docs/argocd-dashboard.md)는 Argo CD와 함께 설치하고 외부 접속을 별도로 설정합니다.

## 디렉터리별 관리 범위

| 경로 | 관리 대상 |
| --- | --- |
| [cluster](cluster/) | eksctl 설정, StorageClass, 배포 권한 |
| [cloudformation](cloudformation/) | 배포 스택, 노드 풀 권한, API와 Langfuse의 CloudFront |
| [자동 확장 안내](docs/autoscaling.md) | [Cluster Autoscaler](../gitops/official-charts/cluster-autoscaler/)와 [서비스별 PDB](docs/autoscaling.md#pdb와-autoscaler-적용) |
| [scripts](scripts/) | [최초 설치](scripts/bootstrap.py), [이미지 발행과 웹 배포](scripts/release.py), [배포 태그 발행과 동기화 확인](scripts/gitops.py) |
| [docs](docs/) | 설치와 운영 절차 |

API Gateway는 [공통 Base](../gitops/applications/base/api-gateway/)와 [EKS Overlay](../gitops/applications/overlays/eks/api-gateway/)에서 관리합니다.

[평가 실행기의 외부 HTTPS 설정](docs/continuous-deployment.md#eks-유료-평가와-실행기-외부-통신)은 EKS Overlay에서 관리합니다.
