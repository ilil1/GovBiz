# Argo CD 배포 설정

[Application](applications/)에서 배포할 Git 경로, Helm 차트, 동기화 정책을 확인합니다.
[AppProject](projects/)에서 허용된 저장소, 대상 네임스페이스, Kubernetes 리소스 종류를 확인합니다.
[클러스터 설정](argocd-config.yaml)은 EKS 초기 설치 시 적용하는 `argocd-cm`입니다.

| 경로 | 배포 단위 | 동기화 |
| --- | --- | --- |
| [applications/eks](applications/eks/) · [projects/eks](projects/eks/) | 업무·실행기 1개, Gateway 1개, DB·외부 솔루션 9개 | 각각 자동 |
| [applications/local](applications/local/) · [projects/local](projects/local/) | 웹·업무·실행기 1개, 선택 가능한 DB·외부 솔루션 9개 | 등록한 단위별 자동 |
| [applications/local-evaluation](applications/local-evaluation/) · [projects/local-evaluation](projects/local-evaluation/) | 기존 PVC에 연결하는 Prefect와 평가 실행기 2개 | 수동 |

## 배포 설정을 읽는 순서

1. CI에서 차트 경로와 버전, 환경별 values 파일, 배포 태그 규칙을 확인합니다. [Core MySQL](applications/eks/govbiz-data-core-mysql.yaml) 등 데이터 차트와 공식 차트는 Helm으로, [Gateway](applications/eks/govbiz-api-gateway.yaml)는 Kustomize로 렌더링합니다. 생성된 리소스를 AppProject 권한과 대조하고 PVC 이름과 Secret 참조를 검사합니다.
2. EKS 초기 설치 도구는 검증된 소스와 발행 태그를 확인하고 AppProject와 Application을 등록합니다. 개별 공식 차트 신규 설치 도구는 클러스터에서 내보낸 목록으로 이름 충돌과 설치 조건을 확인합니다.
3. Argo CD가 등록된 소스를 렌더링해 클러스터에 적용합니다. 이후에는 각 Application에 설정된 태그 또는 브랜치를 추적합니다.

## 공통 프로젝트와 환경별 권한

[projects/common](projects/common/)의 AppProject 8개는 MySQL 3개, Redis, Elasticsearch, RabbitMQ, Qdrant, Prefect의 권한을 정의합니다. EKS와 로컬은 같은 파일을 읽고 각자 등록합니다. 환경별 Application의 태그와 values 경로는 서로 독립적입니다.

- EKS 전용 프로젝트는 업무 서비스·평가 실행기, Gateway, Langfuse입니다.
- 로컬 전용 프로젝트는 웹을 포함한 통합 앱과 Langfuse입니다. 로컬 Langfuse에는 EKS의 저장소와 버킷 Job 권한을 부여하지 않습니다.
- 기존 PVC에 연결하는 로컬 독립 평가는 [별도 프로젝트](projects/local-evaluation/govbiz-evaluation.yaml)를 사용합니다.

[공식 차트 신규 설치 도구](scripts/platform_argo.py)는 Application의 대상 네임스페이스를 기준으로 기존 리소스와 충돌하는지 확인합니다. 개별 공식 차트는 [신규 설치 절차](../docs/platform-argo.md#공식-차트-신규-설치)를 따릅니다.

## 배포 설정 읽기

- [govbiz-eks](applications/eks/govbiz-eks.yaml)는 `release` 경로에서 배포 태그를 추적합니다. Core와 AI의 복제 수는 HPA가 관리합니다.
- [API Gateway](applications/eks/govbiz-api-gateway.yaml)는 별도 태그의 Kustomize 경로를 추적합니다.
- [Core MySQL](applications/eks/govbiz-data-core-mysql.yaml)은 공통 Helm 차트와 Core 전용 values를 참조합니다.
- [Langfuse](applications/eks/govbiz-observability.yaml)는 공식 차트와 Git의 [EKS values](../official-charts/langfuse/eks/values.yaml)를 연결합니다. 차트 버전을 변경하면 잠금 파일과 해당 Application의 두 소스 버전을 함께 확인합니다.

모든 배포 단위는 자동 삭제와 자동 복구를 끄고 리소스 소유권 충돌 시 중단합니다. 업무 앱은 동기화 실패 시 최대 5회 재시도하고 나머지는 자동 재시도하지 않습니다.

## 등록 절차

[EKS](applications/eks/Kustomization), [로컬](applications/local/Kustomization), [독립 평가](applications/local-evaluation/Kustomization)의 Kustomization은 배포할 Application과 필요한 AppProject를 묶습니다. EKS와 로컬은 [공통 프로젝트](projects/common/Kustomization)를 함께 사용합니다.

1. EKS와 로컬 등록 스크립트는 [platform_argo.py](scripts/platform_argo.py)의 `argo_units()`를 호출합니다. 이 함수는 [app_manifests.py](../scripts/release/app_manifests.py)의 공통 `build()`로 환경별 Kustomization을 렌더링하고 각 Application을 해당 AppProject와 짝지어 반환합니다. AppProject의 `sourceRepos`와 Application의 Git 소스는 `https://github.com/ilil1/GovBiz.git`로 고정합니다. 실행 대상 저장소가 다르면 등록 계획 생성을 중단합니다.
2. [독립 평가](applications/local-evaluation/Kustomization)에서만 등록 계획을 만들 때 Python이 두 Git 소스의 `REQUIRED_GIT_SHA`를 검증한 40자리 커밋 SHA로 교체합니다. Git의 YAML 파일은 수정하지 않습니다. Prefect 공식 차트 버전과 다른 환경의 태그·브랜치는 유지합니다.
3. 렌더링한 목록에서 요청한 배포 단위만 선택합니다. EKS에서는 같은 설치 식별자가 있는 리소스를 건너뛰고 다른 설치의 리소스가 있으면 중단합니다. 새 리소스만 `kubectl create`로 등록합니다.

기본 구성을 오프라인으로 확인하려면 `infrastructure/gitops`에서 다음 명령을 실행합니다.

```sh
kubectl kustomize argocd/applications/eks
kubectl kustomize argocd/applications/local
kubectl kustomize argocd/applications/local-evaluation
```

위 출력에는 선택 설치 대상과 독립 평가의 SHA 자리표시자가 포함됩니다. 전체 출력을 클러스터에 적용하지 않습니다.

Argo CD가 Application의 프로젝트, 허용 저장소와 배포 대상을 확인합니다. CI는 [배포 선언 테스트](../tests/test_argocd_manifests.py)로 저장소 주소가 고정되고 독립 평가의 SHA만 변경되는지 미리 확인합니다.

EKS 최초 설치 시 업무 앱의 태그 하한은 시작 실행 번호로 조정합니다.
평가 실행 시 확인된 PVC, 노드와 이미지 설정은 계획을 만들 때 채웁니다.

- [EKS 최초 설치](../../eks/bootstrap.md)와 [플랫폼 등록](../docs/platform-argo.md)에서 환경과 배포 단위를 선택합니다.
- [로컬 통합 배포](../docs/local-auto-sync.md)와 [독립 평가](../docs/evaluation-kubernetes.md)는 같은 실행기를 중복 관리하지 않도록 구분합니다. 신규 Prefect와 기존 PVC용 Prefect는 같은 Application 이름을 사용합니다.
- 디렉터리 전체를 일괄 적용하지 않습니다. 기존 등록 스크립트에서 AppProject와 Application을 함께 준비합니다. YAML을 커밋해도 이미 설치한 Argo CD의 Application 자체는 자동으로 바뀌지 않습니다. 등록된 Application은 각자 설정한 소스를 계속 추적합니다.
