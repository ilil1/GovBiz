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

GovBiz CI의 `Trivy` 작업은 아래에 승인한 4건 외에 CRITICAL이 하나라도 있거나 검사를 완료하지 못하면 실패합니다. Helm 렌더링 결과에는 예외를 적용하지 않습니다.

1. [렌더링 스크립트](render.py)가 Argo CD Application에 지정된 차트와 환경별 설정을 읽어 EKS·로컬·통합 테스트용 Kubernetes 매니페스트를 생성합니다. Argo CD 자체는 설치용 후처리기를 사용합니다. [결과 검증](coverage.py)에서 렌더링한 YAML마다 Kubernetes 검사 결과가 있는지 확인합니다.
2. 저장소에서는 의존성 잠금 파일, Terraform, Dockerfile 등 지원되는 파일을 검사합니다. Helm 차트는 첫 번째 단계에서 실제 배포 설정으로 검사합니다. 이 작업은 빌드된 컨테이너 이미지나 실행 중인 AWS 리소스를 검사하지 않습니다.

### 로컬 확인

Linux x86_64 환경에서 Python 3.12, PyYAML 6.0.3과 Helm 4.3.0을 준비하고 저장소 루트에서 실행합니다. [검사 스크립트](check.sh)가 Trivy의 체크섬을 확인합니다. 정책과 취약점 DB가 갱신되면 같은 커밋에서도 결과가 달라질 수 있습니다.

```bash
python3 -m unittest infrastructure.security.test_policy.SecurityPolicyTests
bash infrastructure/security/check.sh dependencies
```

### Trivy 예외

[저장소 검사 판정](trivy_policy.py)은 아래 조건과 일치하는 경고만 각각 한 번 허용합니다. CI 로그의 `ACCEPTED`는 위험을 수용한 항목이며 `BLOCKED`는 병합을 막는 항목입니다. 같은 경고가 두 번 나오거나 다른 경로·리소스·버전에서 발견되면 차단합니다.

| 검사 대상 | 예외 조건 | 수용 사유 |
| --- | --- | --- |
| `infrastructure/eks/terraform/cluster.tf` | `AWS-0040` · `aws_eks_cluster.govbiz` | 관리자 PC에서 직접 접속하기 위해 공개 API를 유지합니다. 외부 접근은 [관리자 IPv4 한 개](../eks/terraform/README.md#eks-관리-경로)로 제한합니다. |
| `infrastructure/eks/terraform/release.tf` | `AWS-0104` · `aws_vpc_security_group_egress_rule.deploy["443"]` | GitHub·ECR·패키지 저장소의 IP 변경에 대응하기 위해 [TCP 443 송신](../eks/docs/continuous-deployment.md#codebuild-통신-준비)의 목적지 IP를 제한하지 않습니다. |
| `backend/ai-service/uv.lock` | `CVE-2026-120506` · `orjson 3.12.0` | 수정 버전이 확인될 때까지 AI 서비스의 간접 의존성을 유지합니다. |
| `llm-evaluation-pipelines/uv.lock` | `CVE-2026-120506` · `orjson 3.12.0` | 같은 사유로 평가 파이프라인의 간접 의존성을 유지합니다. |

[Terraform 테스트](../eks/terraform/tests/sydney.tftest.hcl)에서 관리자 IP와 송신 포트 제한을 별도로 확인합니다. `orjson`은 Trivy 상태가 `affected`이고 `FixedVersion`이 비어 있을 때만 허용합니다. 수정 버전이 보고되면 CI가 다시 차단하므로 의존성을 갱신하고 해당 예외를 삭제합니다.
