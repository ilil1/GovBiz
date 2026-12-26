# kind에서 Core Canary와 Git 자동 복구 검증

운영 EKS와 개인 개발용 kind를 그대로 두고 일회용 클러스터에서 Core의 승격과 복구를 확인한다. [실행 스크립트](../scripts/smoke/core_canary/run.sh)는 매번 고유한 이름, 전용 kubeconfig, 빈 MySQL·Redis와 임시 Git 저장소를 사용한다. GitHub 원격 저장소에 태그를 발행하지 않는다.

## 실행 방법

Docker Engine 28 이상(이미지 내보내기 API 1.48 이상), kubectl, kind v0.33.0, Git, Python 3.12 이상과 PyYAML, curl이 필요하다. 컨트롤러와 공개 이미지를 내려받을 네트워크가 필요하다. 저장소 루트에서 실행한다.

```bash
python3 -m pip install -r infrastructure/gitops/scripts/requirements.txt
bash infrastructure/gitops/scripts/smoke/core_canary/run.sh
```

JDK 21의 `JAVA_HOME`을 지정하면 Gradle로 현재 Core bootJar를 빌드한다. 지정하지 않으면 Core Dockerfile로 빌드한다. 후보 이미지는 같은 코드에 다른 이미지 라벨을 붙인다. 실제 버전 간 비즈니스 로직 호환성은 이 실험의 측정 대상에서 제외한다.

실행 후 테스트 클러스터와 두 이미지 태그를 정리한다. 콘솔에 출력된 임시 경로의 `error.json`, `slow.json`, `good.json`에서 측정값을 확인한다. [GitHub Actions](../../../.github/workflows/core-canary.yml)는 실험 결과를 14일간 보관한다. 기존 Infra CI의 단위 테스트 탐색에는 [격리 및 판정 조건 검사](../tests/test_core_canary.py)가 포함된다.

관련 PR에서는 Core Canary와 장애 복구를 모두 실행한다. 병합된 코드가 같고 두 실험의 성공 기록이 모두 유효하면 [PR 결과를 재사용](../../../docs/merge-protection.md#canary와-장애-복구-검사-재사용)한다. 하나라도 확인할 수 없거나 수동 실행하면 두 실험을 모두 새로 진행한다.

## 검증 순서

1. Argo CD Core와 Argo Rollouts를 설치하고, [Core Base](../applications/base/core-service/deployment.yaml)의 Pod 설정을 사용해 테스트용 Rollout을 만든다. 실서비스 연동을 위해 필요한 운영 자격 증명은 가져오지 않는다. 공고 동기화와 Langfuse 연동을 끄고 세션 키는 무작위로 만든다.
2. 임시 Git의 `govbiz-core/v1.*` 태그를 Argo CD가 감지하고 자동 동기화한다. 정상 버전이 `Synced` 및 `Healthy`가 되면 다음 태그를 발행한다.
3. 복제본 2개 중 후보 1개를 배치하고 45초 동안 대기한다. 별도 라우터 없이 복제본 수 기준으로 50%를 설정한다. 실제 요청 비율을 보장하지 않는다. 검사용 요청 100건은 후보 전용 Service로 전송한다.
4. Prometheus는 2초마다 후보 Pod의 두 경로를 읽는다. [테스트 프록시](../scripts/smoke/core_canary/probe.py)는 Core의 `/api/v1/health`를 호출하고 장애를 주입한 결과를 `preview:9091/metrics`에 제공한다. 실제 Core의 `preview:8080/internal/core-metrics`에서는 상태 확인과 수집 요청을 제외하므로 네 카운터가 모두 0이어야 한다. [실증용 분석](../scripts/smoke/core_canary/analysis.yaml)은 Core 수집이 실패하거나 지표가 빠지면 무효값 `-1`을 반환한다. 프록시 표본이 100건 이상이고 오류율과 지연율이 모두 5% 이하일 때만 승격한다.
5. 실패하면 Rollouts가 승격을 중단한다. 실험 실행기가 10초간 정상화 여부를 관찰하고 해당 리비전의 Degraded 상태를 확인한 뒤 [기존 Git 롤백 함수](../../eks/scripts/gitops.py#L1401)를 호출한다. 복구 태그는 이전 버전의 앱 파일을 그대로 담고 더 높은 버전 번호를 사용한다. Argo CD가 복구 태그를 동기화한 뒤 실제 Core 이미지 ID와 API 응답 10건을 확인한다.

| 시나리오 | 후보 요청 | 통과 조건 |
| --- | --- | --- |
| error | 프록시가 503 반환 | 분석 실패, 이전 이미지와 설정 복원 |
| slow | 2.1초 지연 후 200 반환 | 분석 실패, 이전 이미지와 설정 복원 |
| good | 정상 응답 | 분석 성공, 후보 이미지로 승격 |

## 결과 해석

`detectionSeconds`는 후보 요청을 보내기 시작해 분석 결과를 확인할 때까지, `totalSeconds`는 같은 시점부터 최종 이미지 및 API 확인까지의 시간이다. 서비스 전체의 중단 시간이나 운영 RTO로 해석하지 않는다.

[실험 실행기](../scripts/smoke/core_canary/lab.py)는 기존 실패 리비전 판정, 복구 순서, 태그 충돌 방지와 실제 Git 태그 발행 코드를 호출한다. ECR 이미지 조회, 원격 CI 확인, 운영 배포 기록 생성, Application 소유권과 Deployment 준비 상태 확인은 실험 전용 검사로 대체한다. Argo CD 자체는 이 테스트에서 복구 태그를 작성하지 않는다. 클러스터 밖에서 실행되는 Python 프로세스가 발행을 담당한다.

이 실험은 AWS IAM·ECR·ALB, 운영 데이터 복원, 실제 사용자 요청 또는 배포 완료 후 장기 모니터링을 검증하지 않는다. EKS 및 로컬 개발용 Deployment와 Argo CD Application은 변경하지 않는다.

## 로컬 kind 실측 예시

같은 임시 클러스터에서 아래 순서로 각 시나리오를 한 번씩 실행했다. 각 행의 두 시간은 모두 첫 후보 요청부터 측정했다.

| 후보 요청 100건 | 품질 판정까지 | 최종 확인까지 | 실제 이미지 확인 | 최종 API 성공 |
| --- | ---: | ---: | --- | ---: |
| HTTP 503 | 43.90초 | 75.84초 | 이전 이미지 복구 (`govbiz-core/v1.2.2`) | 10/10 |
| HTTP 200, 2.1초 지연 | 46.78초 | 77.44초 | 이전 이미지 복구 (`govbiz-core/v1.3.2`) | 10/10 |
| 정상 HTTP 200 | 43.39초 | 74.76초 | 후보 이미지 승격 (`govbiz-core/v1.4.1`) | 10/10 |
