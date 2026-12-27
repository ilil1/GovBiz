# GovBiz 보안 검사

[PR 7](https://github.com/ilil1/GovBiz/pull/7)의 최초 커밋 `75ee9fe` 검사와 후속 변경을 기록한다. 표의 수는 탐지 위치 기준이며 운영 침해 건수를 뜻하지 않는다. 원격 검사에는 CI 시점의 데이터베이스와 정책이 적용된다.

## 인프라 권한과 통신 범위 수정 후 재검사

Trivy 0.77.0으로 환경별 Helm 배포 구성 35개와 Git 추적 파일을 다시 검사했다. 표는 [Terraform 전환 직후](#terraform-전환-직후의-기준값)와 현재 설정을 비교한다. 현재 검사는 2026년 12월 27일 UTC에 갱신된 취약점 DB와 다운로드한 정책 번들을 사용했다.

| 검사 대상 | CRITICAL 변경 | 적용한 설정 |
| --- | ---: | --- |
| Argo CD · 로컬과 EKS | 6 → 0 | [컨트롤러](../gitops/argocd/README.md#환경별-권한)는 환경별 리소스와 동작을 명시하고 대시보드의 클러스터 권한은 조회로 제한 |
| Argo Rollouts · EKS | 1 → 0 | [알림용 Secret](../gitops/official-charts/argo-rollouts/eks/values.yaml) 한 개의 감시 권한만 해당 네임스페이스에 부여 |
| EKS 관리 API | 1 → 1 | [사설 경로와 관리자 공인 IP 한 개](../eks/terraform/README.md#eks-관리-경로)를 허용한다. 공개 엔드포인트가 활성화되어 `AWS-0040` 탐지 |
| CodeBuild | 1 → 1 | [TCP 443 송신](../eks/docs/continuous-deployment.md#codebuild-통신-준비)만 허용한다. 모든 IPv4 목적지에 연결할 수 있어 `AWS-0104` 탐지 |
| AI Service와 평가 파이프라인 | 2 → 2 | 두 잠금 파일의 `orjson` 3.13.0에서 [CVE-2026-120506](https://github.com/advisories/GHSA-x24x-6cph-g679) 탐지 |

저장소 기본 검사에서는 **CRITICAL 11건 중 4건이 남아 병합이 차단된다.** 비공개 변수 파일 없이 검사한 결과다. 별도 Terraform 검사에서 가상 관리자 공인 IP 한 개(`/32`)를 지정하면 해당 공인 주소를 허용하는 규칙도 `AWS-0041`로 탐지된다. 두 검사 모두 예외를 추가하지 않았다.

실제 적용 시 관리자 접속, CodeBuild 빌드 및 배포 연결, Argo CD·Rollouts 권한 전환과 동기화·복구를 별도로 확인한다. 아래는 초기 조사 기록이다.

## Gitleaks

[최초 검사](https://github.com/ilil1/GovBiz/actions/runs/51867422411/job/160356379882)와 같은 스냅샷을 Gitleaks 8.30.1로 재현했다. 110개 파일의 131건 모두 `generic-api-key`였다.

| 확인한 용도 | 건수 | 판정 근거 |
| --- | ---: | --- |
| 토크나이저·평가 자료 체크섬 | 55 | 파일 무결성 및 평가 이력 식별에 쓰는 64자리 SHA-256 필드 |
| Core 인증·도구 테스트 | 52 | 테스트 전용 JWT·도구 고정값과 키 길이 경계 예제 |
| 요청·검색 결과 식별자 | 13 | API 문서, 테스트 및 Compose 검증에 반복 사용하는 예제 UUID 3개 |
| 모델 식별자 | 2 | 사용량 집계 테스트의 모델 이름 |
| 데모 데이터 식별자 | 6 | SQL 시드와 검증에서 사용하는 동일한 사업 키 |
| 공공데이터 연동 테스트 | 3 | Compose 검증 전용 URL 인코딩 예시 값 |

모두 해당 문맥에서 오탐으로 분류했다. [설정](gitleaks.toml)은 기본 규칙을 유지하고 위 규칙에서 경로와 예제 값이 함께 일치할 때만 예외를 적용한다. 체크섬은 지정한 필드명과 형식도 확인한다. 테스트 경로에 다른 값이 들어오거나 예제 JWT가 운영 경로로 이동하면 탐지되는지 합성 사례로 확인한다. 현재 Git 추적 파일만 검사하므로 과거 이력이나 운영 Secret의 안전성을 보장하지 않는다.

Terraform의 [CloudFront 설정](../eks/terraform/edge.tf)은 `argo_allowed_ipv4` 변수에서 관리자 접속 허용 IP를 읽는다. Gitleaks 예외는 해당 파일의 변수 참조 한 줄에만 적용한다. 같은 위치에 실제 값을 직접 넣으면 탐지되는지 테스트한다.

## Trivy

[최초 검사](https://github.com/ilil1/GovBiz/actions/runs/51867422395/job/160356400569)의 CRITICAL 17건을 잠금 파일과 환경별 배포 설정에 대조했다. 라이브러리 버전의 영향 범위와 실제 서비스의 해당 코드 실행 여부는 구분한다.

| 항목 | 건수 | 조치와 잔여 위험 |
| --- | ---: | --- |
| certifi | 2 | AI·평가 파이프라인의 2026.7.22를 2026.11.20으로 갱신 |
| PyJWT | 1 | AI의 2.13.0을 2.15.1로 갱신. 평가 잠금 파일도 같은 버전으로 정렬 |
| Django | 1 | Ops의 5.2.17을 5.2.20으로 갱신 |
| cross-spawn·shell-quote | 2 | pnpm 전이 의존성을 각각 7.1.2, 1.12.0으로 갱신 |
| orjson | 2 | AI·평가 간접 의존성. 3.13.0에서도 [CVE-2026-120506](https://access.redhat.com/security/cve/cve-2026-120506)이 남는다. 3.10.5에는 다른 보안 문제가 있고 기존 langgraph-sdk와 호환되지 않는다. 수정 버전 또는 상위 패키지 전환 검증까지 차단 유지 |
| CodeBuild 외부 송신 | 2 | Debian 패키지 설치를 HTTPS로 바꾸고 TCP 80 허용 제거. GitHub·패키지·이미지 저장소 때문에 TCP 443 전체 목적지 허용은 남는다. 목적지 제한에는 실제 네트워크에서 프록시나 방화벽 정책 검증 필요 |
| Argo CD 알림·Prometheus kube-state-metrics | 3 | 기본 차트에서만 탐지. 현재 values에서 두 구성 요소가 꺼져 있어 해당 ClusterRole이 생성되지 않는다 |
| Argo CD 컨트롤러·서버 | 3 | 컨트롤러의 광범위한 리소스·동작 권한 2건과 서버의 리소스 권한 1건이 실제 렌더링에도 존재. 설치·동기화·복구에 필요한 권한을 실증하기 전까지 기존 역할과 경고 유지 |
| Argo Rollouts | 1 | 컨트롤러가 Secret을 조회·나열·감시할 수 있다. 기본 권한이며 실제 배포 설정에도 존재한다. 접근 범위 축소 전 Canary 동작 검증 필요 |

기존 17건 중 7건을 수정하고 3건은 환경 설정상 미적용으로 확인했다. 남은 7건 중 Argo CD의 3건은 EKS와 로컬에서 각각 집계되므로 환경별 검사에서는 총 10건이다. 이 상태에서는 Trivy가 CI를 차단한다. 미패치 항목이나 공식 차트라는 이유로 일괄 허용하지 않는다.

### Terraform 전환 직후의 기준값

`main`의 Terraform 설정에 빌드 통신 변경을 이관했다. CodeBuild의 기존 443 규칙은 유지하고 80 규칙을 제거했다. EKS API의 공개 엔드포인트는 관리자 CIDR로 제한해도 Trivy의 공개 접근 검사 대상이다.

로컬 Trivy 0.77.0으로 Helm 렌더링 35개와 Git 추적 파일을 검사한 결과, Argo CD·Rollouts 권한 7건, Terraform 네트워크 2건, orjson 2건이 CRITICAL로 남았다. 이는 해당 시점의 검사 결과이며 CI 실행 시점의 데이터베이스에 따라 달라질 수 있다.

## 실행과 누락 방지

Linux x86_64에서 Python 3.12, PyYAML 6.0.3, Helm 4.3.0을 준비하고 저장소 루트에서 실행한다. 도구 설치와 Trivy 데이터 갱신에는 네트워크가 필요하다.

```bash
bash infrastructure/security/check.sh secrets
python3 -m unittest infrastructure.security.test_policy.SecurityPolicyTests
bash infrastructure/security/check.sh dependencies
```

- Gitleaks는 Git 인덱스의 파일을 임시 폴더로 복사한다. 커밋 전에는 검사할 변경을 먼저 스테이징한다. 값은 로그에 표시하지 않는다.
- [render.py](render.py)가 Argo CD Application에서 차트·네임스페이스·values를 읽는다. Argo CD 자체는 설치용 후처리기를 재사용하고, 통합 테스트는 로컬 데이터 설정에 테스트 값을 합친다.
- 기존에 건너뛴 MySQL·Redis·Elasticsearch·RabbitMQ에는 인스턴스별 값을, Langfuse에는 환경별 값을, Prefect·Qdrant PDB에는 각각 govbiz-evaluation·govbiz-msa 네임스페이스를 적용한다.
- Trivy가 EKS 16개, 로컬 10개, 통합 테스트 9개를 검사한다. 개수보다 실제 차트 목록과 각 YAML의 검사 결과를 대조한다. 렌더링 실패, 미등록 차트, 결과 누락, CRITICAL 판정은 실패로 처리한다.
- 저장소의 일반 인프라 파일과 의존성은 별도로 검사한다. Helm 원본에 기본값을 임의로 적용하는 검사만 렌더링 결과 검사로 대체한다. 생성 파일과 상세 JSON은 임시 폴더에만 두고 실행 종료 시 정리한다.
