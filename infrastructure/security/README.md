# 보안 검사

## Gitleaks로 Git 추적 파일 검사

Infra CI의 `repository` 작업은 [검사 스크립트](check.sh)로 Git 인덱스의 파일을 임시 폴더에 복사하고 Gitleaks로 검사합니다. 문서와 테스트도 포함합니다. 탐지 값은 로그에서 가리며, 비밀정보가 탐지되거나 검사가 실패하면 CI가 실패합니다. 이전 커밋과 Git이 추적하지 않는 파일은 검사 범위에 포함되지 않습니다.

### 예외 처리

[설정 파일](gitleaks.toml)은 기본 규칙을 유지합니다. `generic-api-key`로 탐지되는 예제 값과 체크섬에만 경로와 값 또는 줄 형식을 함께 적용합니다. 테스트 디렉터리 전체를 검사에서 제외하지 않습니다.

- 토크나이저와 평가 자료는 지정된 필드의 SHA-256 체크섬만 허용합니다.
- 인증 테스트의 고정값, API 예제 UUID, 시드 데이터의 사업 키, 공공데이터 연동 테스트의 예제 값은 지정한 경로에서만 허용합니다.
- [CloudFront 설정](../eks/terraform/edge.tf)은 관리자 허용 IP를 읽는 변수 참조만 허용합니다.

[회귀 테스트](test_policy.py)는 예제 값의 일부를 바꾸거나 운영 코드로 옮겼을 때, 또는 Terraform 변수 참조 대신 합성 값을 넣었을 때 탐지되는지 확인합니다.

### 로컬 확인

Linux x86_64에서는 저장소 루트에서 `bash infrastructure/security/check.sh secrets`를 실행합니다. 스크립트는 고정한 Gitleaks 버전을 내려받아 체크섬을 확인합니다. 커밋 전에는 검사할 파일이 스테이징됐는지 확인합니다.

다른 환경에서 Gitleaks 8.30.1을 이미 설치했다면 다음 명령으로 예외 처리 테스트만 실행할 수 있습니다.

```bash
GITLEAKS_BIN="$(command -v gitleaks)" python3 -m unittest infrastructure.security.test_policy.SecretPolicyTests
```

CodeQL과 Promptfoo의 실행 조건은 [PR 보안 검증](../../docs/merge-protection.md#보안-검증)에 정리했습니다.

## Trivy로 의존성과 배포 설정 검사

GovBiz CI의 `Trivy` 작업은 두 검사 중 하나라도 CRITICAL을 탐지하거나 검사를 완료하지 못하면 실패합니다. 기존 경고와 수정 버전이 없는 의존성에도 같은 기준을 적용합니다.

1. [렌더링 스크립트](render.py)가 Argo CD Application에 지정된 차트와 환경별 설정을 읽어 EKS·로컬·통합 테스트용 Kubernetes 매니페스트를 생성합니다. Argo CD 자체는 설치용 후처리기를 사용합니다. [결과 검증](coverage.py)에서 렌더링한 YAML마다 Kubernetes 검사 결과가 있는지 확인합니다.
2. 저장소에서는 의존성 잠금 파일, Terraform, Dockerfile 등 지원되는 파일을 검사합니다. Helm 차트는 첫 번째 단계에서 실제 배포 설정으로 검사합니다. 이 작업은 빌드된 컨테이너 이미지나 실행 중인 AWS 리소스를 검사하지 않습니다.

### 로컬 확인

Linux x86_64 환경에서 Python 3.12, PyYAML 6.0.3과 Helm 4.3.0을 준비하고 저장소 루트에서 실행합니다. [검사 스크립트](check.sh)가 Trivy의 체크섬을 확인합니다. 정책과 취약점 DB가 갱신되면 같은 커밋에서도 결과가 달라질 수 있습니다.

```bash
python3 -m unittest infrastructure.security.test_policy.SecurityPolicyTests
bash infrastructure/security/check.sh dependencies
```

### 경고 확인

같은 취약점이 여러 잠금 파일에서 탐지되면 파일별로 집계합니다. EKS 관리 API는 [관리자 IP 제한](../eks/terraform/README.md#eks-관리-경로)과 공개 엔드포인트 사용 여부를 구분합니다. CodeBuild는 [송신 포트](../eks/docs/continuous-deployment.md#codebuild-통신-준비)와 목적지 제한 여부를 구분합니다. 검증에 사용하는 비공개 변수 파일은 저장소 검사에 포함되지 않습니다.
