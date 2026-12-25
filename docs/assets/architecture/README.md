# GovBiz 아키텍처 이미지

> 기존 그림의 `argocd` 네임스페이스는 현재 [설치 설정](../../../infrastructure/gitops/argocd/README.md)에서 `govbiz-gitops`로 통합했습니다. EKS는 Argo CD와 Rollouts를 함께 설치하고 개인 kind는 Argo CD와 대시보드만 선택 설치합니다.

주요 서비스 연결을 기술 로고와 함께 정리한 문서용 이미지입니다.
**로컬 구성 기록(2026-09-12)**, **초기 배포 예정안(2026-09-13)**,
**Vercel + AWS 배포 구성(2026-09-16 정리)**, **통합 전 Mac Kubernetes(2026-09-20)**,
**LLMOps Kubernetes 통합 구성(2026-10-11)**, **Docker Compose 전체 구성(2026-10-12)**,
**AWS EKS 확장 구성(2026-10-12)**을 별도 파일로 관리합니다.
이미지 제작은 앱 실행 코드나 배포 설정을 변경하지 않습니다.

## 운영 배포 프로세스 — 2026-10-13

메인 README 5.2.6의 두 가로 흐름도입니다. 기존 아키텍처 그림의 색상·카드 스타일을 유지하고
단계별 도구에 공식 아이콘을 배치했습니다. 화살표는 HTTP 통신이 아닌 배포 진행 순서입니다.

| 그림 | 파일 | 읽는 순서 |
|---|---|---|
| 검증·이미지·배포 설정 | [PNG](govbiz-deployment-build.png) · [SVG](govbiz-deployment-build.svg) | 기존 GitHub main → 필수 CI → CodeBuild → ECR → Helm·Git 배포 태그 |
| EKS 반영·웹 전환 | [PNG](govbiz-deployment-release.png) · [SVG](govbiz-deployment-release.svg) | Argo CD → PreSync Job → EKS → PostSync·상태 확인 → Vercel |

- 그림의 ⑤는 전환 전 구성입니다. [현재 앱 배포](../../../infrastructure/gitops/README.md#argo-cd-배포-단위)는 Kustomize로 Git 배포 태그를 만들고, DB·외부 서비스에는 별도 Helm Application을 사용합니다.
- Core·Catalog·AI·Ops와 평가 실행기에 각각 이미지를 지정해 EKS Deployment 5개를 갱신합니다.
- 아이콘은 [AWS 공식 세트](https://aws.amazon.com/architecture/icons/),
  [GitHub Brand Toolkit](https://brand.github.com/foundations/logo),
  [CNCF Artwork](https://github.com/cncf/artwork), [Vercel Geist](https://vercel.com/geist/brands),
  [Kubernetes Contributors](https://github.com/kubernetes/community/tree/main/icons)에서 가져왔습니다.
  GitHub Actions는 GitHub 공식 마크와 제품명으로 표시합니다. Argo CD에는 CNCF의 Argo 로고를 사용합니다.
- 원본 아이콘의 색·비율을 유지합니다. Kubernetes Job 아이콘은 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/),
  브랜드 로고는 각 출처의 사용 지침을 따릅니다. [출처·파일 SHA-256](deployment-icon-sources.json)을 보관합니다.
- SVG에 아이콘을 내장하고 PNG는 2배 해상도로 생성합니다. 앱·배포 설정은 바꾸지 않습니다.

```sh
node docs/assets/architecture/build-deployment.mjs
node docs/assets/architecture/build-deployment.mjs --render
```

`--render`는 아래 Kubernetes 그림과 같은 Playwright·Chromium 및 `GOVBIZ_DIAGRAM_*` 설정을 사용합니다.
변경 후 PNG·SVG를 함께 생성하고 메인 README의 `?v=`를 각 파일 SHA-256 앞 12자리로 갱신합니다.

## Kubernetes 적용 아키텍처

메인 README 5.2.4의 [이미지](govbiz-kubernetes-application.png)는 발표자료 15페이지의 그림 영역을 추출한 것입니다.
application·observability EC2의 실제 Pod 배치와 Service를 통한 요청 경로를 함께 표시합니다.
초록은 업무 요청 전달, 파랑은 Core의 내부 호출, 보라는 Ops의 평가·결과 조회, 주황은 Nginx의 관리 화면 접속입니다.
Ops Pod에는 API와 상태 동기화 컨테이너가 함께 있으며, Service 표시 위치는 실행 서버를 뜻하지 않습니다.

발표자료 PDF는 저장소에서 관리하지 않습니다. 그림을 갱신할 때는 로컬에 보관한 해당 발표자료의
경로를 아래 `/path/to/presentation.pdf` 대신 지정하고, 저장소 루트에서 Poppler로 그림 영역을
다시 추출합니다. PDF 파일 자체는 변경하지 않습니다.

```sh
pdftoppm -f 15 -l 15 -r 192 -x 88 -y 438 -W 2384 -H 926 -singlefile -png \
  /path/to/presentation.pdf \
  docs/assets/architecture/govbiz-kubernetes-application
```

PNG는 2,384×926px이며, 메인 README의 `?v=`에는 파일 SHA-256 앞 12자리를 사용합니다.

## Kubernetes 내부 리소스 구조 — 2026-10-13

메인 README 5.2.5의 세 그림입니다. 긴 Mermaid 연결도를 공식 Kubernetes 아이콘과
고정된 행 배치로 바꾸고, 관리·요청·저장소 관계를 분리했습니다.
현재 EKS 설정의 HPA·Cluster Autoscaler·노드 배치와 Argo CD Core·상시 대시보드 구성을 반영하며 로컬 web은 별도로 표시합니다.

| 그림 | 파일 | 읽는 순서 |
|---|---|---|
| Namespace별 전체 배치 | [PNG](govbiz-kubernetes-resources-overview.png?v=4309a2a47752) · [SVG](govbiz-kubernetes-resources-overview.svg?v=eb91ab17ea08) | 업무 → 평가 → 관측 → Argo CD. EKS의 실행 개수와 물리 노드 배치를 함께 표시하며 Namespace와 Node를 구분합니다. |
| Ops의 리소스 관계 | [PNG](govbiz-kubernetes-resources-flow.png) · [SVG](govbiz-kubernetes-resources-flow.svg) | 생성·관리 → 실제 요청 → 데이터 보존. 행마다 반복한 Ops·MySQL Pod는 같은 예시입니다. |
| 플랫폼 기반 구성 | [PNG](govbiz-kubernetes-resources-platform.png?v=ea4c7501bc8a) · [SVG](govbiz-kubernetes-resources-platform.svg?v=435ef92ebbdb) | Argo·Control Plane·Node → EKS 진입과 업무 API·Argo 웹 분기 → Metrics Server·HPA → 대기 Pod·Cluster Autoscaler·EC2 → 기반 기능 → 설정·접근 제어. |

- **파란 실선**: 생성·배포·실행 관리와 자동확장 제어. **초록 실선**: 실제 요청. **황색 점선**: 마운트·바인딩.
- EKS Core·AI는 HPA 각각 최소 2개·최대 3개, Gateway는 최소 1개·최대 3개이며 CPU requests 대비 평균 사용률 목표는 60%입니다.
  Cluster Autoscaler는 배치 대기 Pod에 맞춰 application 최소 1대·최대 2대, observability 고정 1대로 전체 최소 2대·최대 3대를 유지합니다.
  Core·AI의 필수 노드 분산과 PDB에 따른 퇴거 제한·축소 조건을 함께 표시합니다.
- 평가·관측은 observability에 배치하고 Catalog·Ops는 각각 업무 DB와 같은 application 노드에 배치합니다.
- `govbiz-gitops`는 별도 Namespace이며 EKS는 Core 4개와 상시 대시보드 1개, 총 Pod 5개를 observability Node에 배치합니다. 같은 네임스페이스의 Argo Rollouts 컨트롤러는 노드를 지정하지 않습니다.
  application-controller는 StatefulSet, repo-server·ApplicationSet controller·Redis는 각각 Deployment입니다.
  대시보드 `argocd-server`도 Deployment이며 CloudFront `/argocd/` → 기존 내부 ALB·Gateway → ClusterIP `8080` → 서버 Pod로 접속합니다.
  GovBiz 업무 웹은 Vercel에서 제공하고 Argo 웹은 EKS에서 제공합니다. 플랫폼 그림에 Gateway의 두 경로를 별도 화살표로 표시합니다.
  관리자 IPv4·전용 origin 비밀값·HTTPS·`admin` 인증을 사용하며 별도 PVC·ALB·프록시 Pod·EC2는 추가하지 않습니다. 로컬 kind는 웹 서버 없는 Core Pod 4개입니다.
  플랫폼 그림의 Argo는 EKS의 5개 Pod를 요약합니다. [서비스별 Application 5개](../../../infrastructure/eks/docs/argo-cd.md#서비스별-배포)가 각각 Deployment와 PDB를 관리합니다.
- Headless Service는 중계 서버로 그리지 않습니다. CoreDNS가 알려준 Pod IP로 직접 접속합니다.
- 그림은 저장소의 배포 설정을 나타냅니다. 실제 동기화 결과와 Pod 수는 클러스터에서 확인합니다.
- 기본 Chart의 migration Job과 자동 배포 시 이를 교체하는 prepare·resume Job을 구분합니다.
- Ops 생성·요청·저장소 관계는 최신 설정과 일치하므로 구조를 유지합니다.
- SVG는 폭 1,440px, PNG는 2배 해상도입니다. 외부 이미지 요청 없이 볼 수 있도록 SVG에 아이콘을 내장합니다.
- 아이콘은 [Kubernetes Contributors의 공식 세트](https://github.com/kubernetes/community/tree/main/icons)를
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)로 사용했습니다. 아이콘 원본은 수정하지 않고
  그림에서 크기·배치만 조정합니다. [원본 출처·고정 커밋·SHA-256](kubernetes-resource-icon-sources.json)을 보관합니다.
  Argo CD 로고는 기존 [로고 출처 목록](kubernetes-logo-sources.json)의 파일을 재사용합니다.

재생성은 Node.js 24에서 다음 명령을 사용합니다. SVG 생성에는 추가 패키지가 필요 없습니다.

```sh
node docs/assets/architecture/build-kubernetes-resources.mjs
node docs/assets/architecture/build-kubernetes-resources.mjs --render
```

`--render`는 기존 그림 생성 도구와 같이 Playwright·Chromium을 사용합니다.
필요하면 `GOVBIZ_DIAGRAM_NODE_MODULES`에 Playwright가 있는 모듈 디렉터리,
`GOVBIZ_DIAGRAM_CHROME`에 Chrome 실행 파일을 지정합니다. 앱 의존성·잠금 파일을 바꾸지 않습니다.
렌더링은 네트워크를 차단하고 아이콘 해시·로딩·글자 너비와 캔버스 경계를 확인합니다.
그림 수정 후 PNG·SVG를 함께 갱신하고 메인 README의 `?v=`를 각 파일 SHA-256 앞 12자리로 갱신합니다.

현재 EKS 설정 근거: [Core HPA](../../../infrastructure/gitops/applications/overlays/eks/core-service/hpa.yaml) · [AI HPA](../../../infrastructure/gitops/applications/overlays/eks/ai-service/hpa.yaml) ·
[분산 배치·Argo 관리 범위](../../../infrastructure/eks/scripts/gitops.py) ·
[Gateway HPA](../../../infrastructure/gitops/applications/overlays/eks/api-gateway/hpa.yaml) ·
[Cluster Autoscaler·PDB·축소 조건](../../../infrastructure/eks/docs/autoscaling.md) ·
[Argo 설치·노드 배치](../../../infrastructure/eks/docs/argo-cd.md#현재-argo-자원-배치) ·
[EKS 대시보드 설치·접속](../../../infrastructure/eks/docs/argocd-dashboard.md) ·
[고정 Argo CD Core 3.5.3 리소스](https://raw.githubusercontent.com/argoproj/argo-cd/v3.5.3/manifests/core-install.yaml).

공식 구조 근거: [Deployment](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/),
[Service·Headless](https://kubernetes.io/docs/concepts/services-networking/service/#headless-services),
[StatefulSet](https://kubernetes.io/docs/concepts/workloads/controllers/statefulset/),
[PV·PVC](https://kubernetes.io/docs/concepts/storage/persistent-volumes/),
[클러스터 구성 요소](https://kubernetes.io/docs/concepts/overview/components/).

## 메인 README 서비스 요청 관계 — 2026-10-06

- [PNG](govbiz-service-requests.png) · [SVG](govbiz-service-requests.svg) · [Mermaid 원본](govbiz-service-requests.mmd)
- React 웹과 React Native 앱을 같은 높이에 두고 Core·Ops·Catalog·AI·평가 실행기의 요청 관계를 표시합니다.
- 메인 README는 표시 환경의 자동 배치 차이를 피하도록 PNG를 사용합니다. Mermaid 11.12.0에서
  두 클라이언트의 상단 좌표가 같은지 확인한 뒤 SVG와 2배 해상도 PNG로 내보냈습니다.
- 메인 README에서는 가로 420px로 축소해 가운데 배치하며, 전체 해상도는 `크게 보기` 링크로 제공합니다.
- Mermaid 원본을 수정하면 PNG·SVG도 함께 갱신하고 웹·앱의 높이, 연결선과 글자 겹침을 확인합니다.
  이 그림은 서비스 요청 관계이며 클라우드 배포 현황이나 DB 연결 전체를 표현하지 않습니다.

## Vercel + AWS EKS 전체 구성 — 2026-10-13

![GovBiz Vercel·AWS EKS 전체 구성도](govbiz-aws-eks-architecture.png?v=b58d9717978a)

- [PNG 크게 보기](govbiz-aws-eks-architecture.png?v=b58d9717978a) · [SVG 원본](govbiz-aws-eks-architecture.svg?v=c0183997bc43)
- [요청·저장소·노드·배포 경로와 검증 범위](README-aws-eks.md)
- [생성 스크립트](build-aws-eks.mjs) · [AWS 로고 출처·해시](aws-logo-sources.json)

로컬 통합 구성에 Vercel·CloudFront·내부 ALB·EKS·EC2 워커·EBS·ECR·S3를 반영한 별도 그림입니다.
MySQL은 EKS 내부에 유지하며, 모바일·MyBatis·업무·평가·관측 연결과 저장소별 색상을 보존했습니다.
Catalog → 공고 제공처 API, AI Service → OpenAI의 외부 호출은 별도 보라색 영역에서 표시합니다.
사설 Pod의 NAT Gateway → Internet Gateway 출구와 VPC 밖 API를 구분합니다.
이전의 CI 통과 → CodeBuild·ECR → Helm·Git 태그 → Argo CD·EKS → Vercel 흐름입니다. 앱의 배포 설정 생성 단계는 Kustomize로 변경했습니다.
EKS 내부 `govbiz-gitops` 영역에는 observability 노드에 배치하는 Core 4개·상시 대시보드 1개와
Kubernetes API를 통한 배포 제어 경로를 표시합니다. 대시보드는 기존 CloudFront `/argocd/`·내부 ALB·Gateway를 거쳐 관리자 IPv4 제한·HTTPS·`admin` 인증으로 접근합니다.
하단 배포 흐름도 같은 Argo CD를 가리킵니다. 개인 kind에서도 대시보드를 포함한 5개 Pod를 선택 설치합니다.
운영 설정은 기본 EC2 2대·최대 3대, Core·AI 각각 2\~3개 분산, 평가 서비스의 observability 배치입니다.
로드밸런싱 확대도에 ALB → Gateway Pod → Core·AI Service와 준비된 Pod의 관계를 표시합니다.
HPA의 Pod 조절 → 배치 대기 → Cluster Autoscaler의 application EC2 추가는 녹색 제어선으로 구분합니다.
상단 EC2 역할 표와 아래 Namespace 논리 구분을 분리하며, 실제 배포·자동 축소 관찰 결과는 구성도 설명 문서에 별도로 기록합니다.

## Docker Compose 로컬 전체 구성 — 2026-10-12

![GovBiz Docker Compose 로컬 전체 구성](govbiz-compose-architecture.png?v=5ddfbcabf5e6)

- [PNG 크게 보기](govbiz-compose-architecture.png?v=5ddfbcabf5e6) · [SVG 원본](govbiz-compose-architecture.svg?v=a1cd78fb8a4c)
- [실행 경로·저장소·프로젝트 간 연결](README-compose.md) · [생성 스크립트](build-compose.mjs)

호스트 Vite·Expo, Catalog 분리형 업무 Compose와 LLMOps 전용 Compose를 표시합니다.
루트 기본 통합 Ops와 별도 LLMOps Ops의 차이, named volume과 선택 artifact overlay를 구분합니다.
Kubernetes의 namespace·PVC·port-forward와 다른 실행 경로이며 두 그림을 별도로 유지합니다.

## Kubernetes 로컬 전체 구성 — 2026-10-13

![GovBiz 업무·평가·관측과 Argo CD를 포함한 로컬 Kubernetes 구성](govbiz-local-architecture.png?v=b2f2fe6608fd)

- [전환 후 구성 PNG](govbiz-local-architecture.png?v=b2f2fe6608fd) · [SVG 원본](govbiz-local-architecture.svg?v=4ed582fc2150)
- [namespace·데이터·내부 통신·접근 방식](README-local.md)
- [생성 스크립트](build-local.mjs) · [Kubernetes 로고 출처·해시](kubernetes-logo-sources.json) · [RabbitMQ·MyBatis 로고 출처·해시](logo-sources.json)

LLMOps까지 Kubernetes로 전환한 구조입니다. 하나의 kind 클러스터 안에서 업무(`govbiz-msa`),
평가(`govbiz-evaluation`), 관측(`govbiz-observability`) namespace를 구분합니다.
로컬 배포는 필수 CI·GHCR 검증 → 불변 배포 태그 → Argo 자동 동기화로 연결합니다. 기존 환경의 최초 인계·활성화는 별도입니다.
GitOps 전환 시 같은 kind 단일 노드에서 실행하는 `govbiz-gitops` Namespace·Argo CD Pod 5개와
로컬 Kubernetes API를 통한 앱 6개 배포 제어를 표시합니다. EKS의 observability EC2 배치는 적용하지 않습니다.
기본 개발 모드에서는 Argo가 업무 서비스를 소유하지 않으며 `dev.py`와 같은 Deployment를 동시에 관리하지 않습니다.
React/Vite 웹과 React Native·Expo 모바일 앱은 같은 Core API·공통 계약을 사용하고, 관리자 Ops는 웹에서 접근합니다.
Prefect·실행기·Langfuse와 저장소를 내부 Service·PVC로 연결하고, 도구 UI는 port-forward로 접근합니다.
외부 API 영역에는 Catalog → 공고 제공처 API, AI Service → OpenAI와 개발 PC를 통한 인터넷 출구를 표시합니다.
보라색 화살표는 주요 외부 호출이며, 현재 비활성인 평가 실행기의 직접 모델 호출과 구분합니다.
실제 이전 기록과 그림의 범위는 [그림 설명](README-local.md#그림의-기준)을 따릅니다.

## 통합 전 Mac Kubernetes · 비공개 GHCR · Argo CD 기록

![GovBiz 현재 로컬 Kubernetes 구성](govbiz-kubernetes-architecture.png)

- [과거 구성 PNG](govbiz-kubernetes-architecture.png) · [SVG 원본](govbiz-kubernetes-architecture.svg)
- [요청·배포 경로와 검증 범위](README-kubernetes.md)
- [생성 스크립트](build-kubernetes.mjs) · [로고 출처·해시](kubernetes-logo-sources.json)

Mac의 Vite 웹 → port-forward → Core, 독립 Catalog·AI·Ops와 DB,
비공개 GHCR·infra digest 갱신·Argo CD 자동 반영을 표시합니다.
10분 schedule 실제 발동 미확인과 유료 AI·수집 비활성을 구분하며 클라우드 운영 완료로 표현하지 않습니다.

## Vercel + AWS 배포 구성 — 과거 기록

- [배포 구성 PNG](govbiz-aws-architecture-deployed.png): 5,640 × 3,800.
- [배포 구성 SVG](govbiz-aws-architecture-deployed.svg): 수정 가능한 벡터 원본.
- [배포 경로·근거·확인 범위·재생성 방법](README-aws-deployed.md).

`govbiz.vercel.app → Vercel 서버 미들웨어 → CloudFront VPC origin → 비공개 EC2`와 RDS를 표시합니다.
백엔드 자동 배포 설정은 GitHub Actions/OIDC 예정 경로가 아니라 **CodeBuild → ECR → SSM → EC2**입니다.
기존 배포 확인 기록과 저장소 설정 기준이며, 작성 시 만료된 AWS 세션으로 실시간 상태는 재조회하지 못했습니다.

## Vercel + AWS 초기 배포 예정안

- [Vercel + AWS PNG](govbiz-aws-architecture.png): 5,640 × 3,800.
- [Vercel + AWS SVG](govbiz-aws-architecture.svg): 수정 가능한 2,820 × 1,900 벡터 원본.
- [설계 범위·주의사항·재생성 방법](README-aws.md).
- [AWS 이미지 생성 스크립트](build-aws.mjs) · [사용 로고 출처·해시](aws-logo-sources.json).

별도 도메인을 구매하지 않고 Vercel 기본 주소로 화면과 `/api`를 함께 사용하는 제안입니다.
Vercel external rewrites → CloudFront 기본 HTTPS 주소 → VPC origin → 비공개 EC2 Nginx로 API를 전달합니다.
외부 API 호출용 NAT·IGW와 비공개 RDS MySQL·ECR 이미지 저장·SSM 배포 경로도 표시합니다.
CloudFront·NAT 등 운영 비용이 발생하는 배포 예정안이며 실제 설정을 적용한 것은 아닙니다.
기존 로컬 구성 이미지와 생성 스크립트는 보존합니다.

## 로컬 구성 기록

![GovBiz 시스템 아키텍처](govbiz-architecture.png)

## 제공 파일

- [PNG](govbiz-architecture.png): 4,200 × 3,040. 발표 자료와 GitHub 문서에 바로 사용할 수 있습니다.
- [SVG](govbiz-architecture.svg): 2,100 × 1,520의 벡터 원본. 확대해도 선명하며 텍스트·배치 수정이 가능합니다.
- [생성 스크립트](build.mjs): 로고와 배치를 조합하고 PNG를 렌더링합니다.
- [로고 출처·SHA-256 목록](logo-sources.json): 다운로드한 로고 파일의 출처와 무결성 정보입니다.

SVG 안에 로고를 데이터 URI로 포함했으므로 외부 로고 서버 연결 없이 볼 수 있습니다.
한글 폰트는 Arial, Apple SD Gothic Neo, Noto Sans KR, Malgun Gothic 순으로 대체합니다.
다른 OS에서 SVG의 글자 폭이 달라질 수 있어 발표에는 확인 완료된 PNG를 권장합니다.

## 로컬 구성 이미지의 기준과 한계

- [Compose](../../../infrastructure/compose.yaml): React/Vite, Core, AI Service, MySQL, Elasticsearch, Redis, Qdrant, RabbitMQ 구성.
- [CI](../../../.github/workflows/ci.yml): Git push·PR → GitHub Actions의 테스트·빌드·컨테이너 통합 검증.
- Docker 개발 환경의 실행·갱신은 수동입니다. CI에서 운영 환경으로 자동 배포하는 화살표는 넣지 않았습니다.
- Redis는 비회원 검색 결과·조건의 30분 보관과 로그인 후 복원에 사용합니다. AI 검색 캐시나 회원 세션 DB로 표시하지 않았습니다.
- Elasticsearch는 **Core에서 직접 호출**하는 Nori·BM25 키워드 검색 색인입니다.
  Qdrant는 **Core → FastAPI → Qdrant** 경로의 의미 검색과 근거 벡터 검색을 담당합니다.
  Core가 키워드·의미 검색 후보를 RRF로 결합한 뒤 기존 AI 랭킹으로 전달합니다.
  MySQL은 원본이며 두 검색 엔진은 재생성 가능한 파생 색인입니다.
  [Elasticsearch 적용 상세](../../elasticsearch-lexical-search.md)의 실제 구현을 기준으로 표시했습니다.
  그림의 `:9200`은 컨테이너 내부 포트이며 Compose에서 호스트에 공개하지 않습니다.
- RabbitMQ와 Core 내부 리포트 소비자는 현재 저장소에 포함되어 있어 기존 미커밋 표시를 제거했습니다.
  별도 Worker 서버가 아니라 Core 내부 소비자임을 표시합니다.
- 그림은 코드·설정의 구조를 설명하며 현재 실행·배포 상태를 보증하지 않습니다.
  이번 이미지 갱신으로 컨테이너를 실행하거나 색인 복구·DB migration·리포트 작업을 시작하지 않았습니다.
- 공고 제공처는 설정에 따라 활성화됩니다. OAuth·SMTP·Bizno 등 보조 외부 연동은 주요 흐름의 가독성을 위해 생략했습니다.
- AWS·Netlify·Cloudflare·MongoDB는 현재 구성으로 확인되지 않아 넣지 않았습니다.
- 화살표는 서비스 간 요청·응답/데이터 교환 관계이며, 각각이 별도 배포 서버라는 의미는 아닙니다.
- 브라우저 로고는 클라이언트 사용 예시입니다. 세 브라우저의 호환성 테스트 완료를 의미하지 않습니다.

## 로고 출처

로고를 AI로 다시 그리지 않고 배포된 원본 파일을 비율을 유지해 배치했습니다.
로고 자체의 색·경로·형태는 변경하지 않았습니다.

- Git, GitHub, GitHub Actions, Docker, React, TypeScript, Vite, Kotlin, FastAPI, Python,
  MySQL, Elasticsearch, Redis, RabbitMQ, Chrome, Firefox, Safari, pnpm, Gradle, pytest:
  [Devicon v2.17.0](https://github.com/devicons/devicon/tree/v2.17.0).
  [동봉 MIT 라이선스](DEVICON-LICENSE).
- Spring Boot: [Spring 공식 프로젝트 아이콘](https://spring.io/img/projects/spring-boot.svg).
- Qdrant: [공식 브랜드 리소스](https://qdrant.tech/brand-resources/)의 컬러 브랜드마크.
- MyBatis: [공식 로고](https://mybatis.org/images/mybatis-logo.png).
- OpenAI: [Simple Icons 14.15.0](https://www.npmjs.com/package/simple-icons/v/14.15.0)의 OpenAI 로고.
  [동봉 라이선스](SIMPLE-ICONS-LICENSE), [OpenAI 브랜드 안내](https://openai.com/brand/).

로고·브랜드의 권리는 각 소유자에게 있습니다. 프로젝트의 사용 기술을 식별하기 위한 것이며 후원·제휴를 뜻하지 않습니다.
공개 발표·배포 시 각 브랜드의 사용 조건도 확인해야 합니다. 세부 다운로드 URL은 `logo-sources.json`에 있습니다.

## 수정·재생성

저장소 루트에서 실행합니다. 기본 명령은 로컬 아이콘만 읽고 SVG와 출처 목록을 생성합니다.

```bash
node docs/assets/architecture/build.mjs
```

아이콘을 다시 받으려는 경우에만 `--download-icons`를 사용합니다. 공개 로고 URL 외의 서비스나 유료 AI API를 호출하지 않습니다.
이 옵션은 `icons/`의 동일 이름 로고와 라이선스 파일을 다시 받으므로 변경한 로고가 있으면 먼저 보존하세요.

PNG 렌더링에는 별도 도구 환경의 Playwright와 Chrome/Chromium이 필요합니다. 프로젝트의 production 의존성에는 추가하지 않았습니다.

```bash
# 기존 도구 환경의 node_modules와 실제 Chrome 실행 파일 경로를 지정합니다.
GOVBIZ_DIAGRAM_NODE_MODULES=/path/to/tooling/node_modules \
GOVBIZ_DIAGRAM_CHROME=/path/to/chrome \
node docs/assets/architecture/build.mjs --render
```

Playwright가 기본 경로에서 해석되거나 Chromium이 설치되어 있다면 해당 환경변수는 생략할 수 있습니다.
렌더러는 네트워크 요청을 차단하고 내장된 로고만 로드합니다. 모든 로고의 로딩과 글자의 최대 폭·캔버스 경계를 검사합니다.
생성 후 PNG를 열어 연결선·레이블·한국어 글자와 상태 표시를 육안으로 확인하세요.

이번 제작에서는 24개 로고 로딩, 텍스트 경계, 4,200 × 3,040 PNG 렌더링과 육안 확인을 완료했습니다.
문서용 자산만 추가했으므로 애플리케이션 전체 테스트나 유료 API 평가는 실행하지 않았습니다.
