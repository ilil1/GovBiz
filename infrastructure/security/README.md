# Git 추적 파일의 비밀정보 검사

Infra CI의 `repository` 작업은 [검사 스크립트](check.sh)로 Git 인덱스의 파일을 임시 폴더에 복사하고 Gitleaks로 검사합니다. 문서와 테스트도 포함합니다. 탐지 값은 로그에서 가리며, 비밀정보가 탐지되거나 검사가 실패하면 CI가 실패합니다. 이전 커밋과 Git이 추적하지 않는 파일은 검사 범위에 포함되지 않습니다.

## 예외 처리

[설정 파일](gitleaks.toml)은 기본 규칙을 유지합니다. `generic-api-key`로 탐지되는 예제 값과 체크섬에만 경로와 값 또는 줄 형식을 함께 적용합니다. 테스트 디렉터리 전체를 검사에서 제외하지 않습니다.

- 토크나이저와 평가 자료는 지정된 필드의 SHA-256 체크섬만 허용합니다.
- 인증 테스트의 고정값, API 예제 UUID, 시드 데이터의 사업 키, 공공데이터 연동 테스트의 예제 값은 지정한 경로에서만 허용합니다.
- [CloudFront 설정](../eks/terraform/edge.tf)은 관리자 허용 IP를 읽는 변수 참조만 허용합니다.

[회귀 테스트](test_policy.py)는 예제 값의 일부를 바꾸거나 운영 코드로 옮겼을 때, 또는 Terraform 변수 참조 대신 합성 값을 넣었을 때 탐지되는지 확인합니다.

## 로컬 확인

Linux x86_64에서는 저장소 루트에서 `bash infrastructure/security/check.sh secrets`를 실행합니다. 스크립트는 고정한 Gitleaks 버전을 내려받아 체크섬을 확인합니다. 커밋 전에는 검사할 파일이 스테이징됐는지 확인합니다.

다른 환경에서 Gitleaks 8.30.1을 이미 설치했다면 다음 명령으로 예외 처리 테스트만 실행할 수 있습니다.

```bash
GITLEAKS_BIN="$(command -v gitleaks)" python3 -m unittest infrastructure.security.test_policy.SecretPolicyTests
```

CodeQL과 Promptfoo의 실행 조건은 [PR 보안 검증](../../docs/merge-protection.md#보안-검증)에 정리했습니다.
