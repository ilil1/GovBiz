# kind에서 AI Service의 품질 판정과 자동 롤백 확인

[실행 스크립트](../scripts/smoke/core_canary/run.sh)는 임시 단일 노드 kind에 Argo CD Core, Argo Rollouts, Prometheus, Git 서버와 AI Service를 설치한다. AI는 `govbiz-msa`, Prometheus는 `govbiz-observability`에서 실행한다. [수집 정책](prometheus.md)은 해당 kind의 API 주소와 포트에 맞춘다. 기존 kubeconfig를 사용하지 않는다. 테스트가 끝나면 해당 클러스터와 실험용 이미지 태그를 정리한다.

단일 노드에는 `govbiz.io/workload-pool=application`을 설정한다. 관측 노드가 없는 상태에서 EKS용 Prometheus Deployment가 준비돼야 실험을 진행한다. 이 검증으로 실제 노드 장애 시 복구 시간까지 측정하지는 않는다.

## 실행

Docker Engine 28 이상, kind v0.33.0, kubectl, Helm v4.3.0, Python 3.12 이상, Git, curl과 공개 이미지·패키지 저장소 접근이 필요하다. 저장소 루트에서 실행한다.

```bash
python3 -m pip install -r infrastructure/gitops/scripts/requirements.txt
bash infrastructure/gitops/scripts/smoke/core_canary/run.sh ai-canary
```

기본 실행과 CI는 현재 [AI Dockerfile](../../../backend/ai-service/Dockerfile)로 이미지를 빌드한다. 로컬에서 호환되는 GovBiz AI 이미지를 이미 빌드했다면 `LAB_AI_RUNTIME`에 그 로컬 이미지 태그를 지정할 수 있다. 이때 [테스트용 이미지](../scripts/smoke/core_canary/ai.Dockerfile)는 해당 이미지의 Python 가상환경과 모델·토크나이저 캐시를 가져오고 현재 작업 트리의 AI Service와 공용 AI 런타임 소스를 복사한다. 의존성이 변경됐다면 기본 빌드를 사용한다.

## 검증 방법

1. 임시 저장소에 기준 태그를 발행하고 Argo CD의 동기화 리비전, 정상 상태와 실행 중인 이미지 ID를 확인한다. 후보는 같은 소스에 다른 이미지 라벨을 부여한다.
2. [AI Base](../applications/base/ai-service/)에 [EKS 배포 전략](../applications/overlays/eks/ai-service/rollout.yaml)을 적용한다. 복제본을 2개로 고정하고 첫 가중치 33%에서 후보 전용 Service로 요청을 보낸다. Prometheus는 [EKS 공식 차트와 Kustomize 설정](prometheus.md)을 임시 클러스터에 렌더링한다. 실험 시간을 줄이기 위해 일시 정지는 180초에서 75초로, Prometheus 수집 간격은 10초에서 2초로 조정한다.
3. [테스트 전용 진입점](../scripts/smoke/core_canary/ai_server.py)은 실제 FastAPI 애플리케이션에 Gov 에이전트 판단용 대역을 연결한다. 입력 검사와 HTTP 오류 처리, [AI 지표 수집](../../../backend/ai-service/app/canary_metrics.py)은 실제 코드를 사용한다. 모델 키는 가짜 값이고 OpenAI 주소는 Pod 내부 루프백으로 제한한다.
4. 새 후보 해시의 [네 카운터](prometheus.md#coreai-메트릭)가 각각 하나씩 수집되고 모두 0인지 확인한 후 `POST /internal/v1/gov-agent/decide`로 합성 질문 30건을 병렬 전송한다. 누적 응답 시간이 증가했는지 확인하고 HTTP 상태와 응답 내용, 후보별 요청·오류·지연 건수, 실제 AnalysisRun 판정을 대조한다. [EKS 분석 쿼리](../applications/overlays/eks/ai-service/analysis.yaml)의 최소 요청량 20건, 오류율과 지연율 각각 5% 이하 기준을 유지한다.
5. 오류와 지연이 발생하면 실패한 리비전과 Rollouts 상태를 확인하고 [기존 Git 복구 코드](../../eks/scripts/gitops.py)로 임시 저장소에 복구 태그를 발행한다. 정상 후보는 승격한다. 마지막에 일반 AI Service로 10건을 추가 요청해 모두 정상인지, 실행 중인 이미지 ID와 안정 ReplicaSet이 예상대로 바뀌었는지 확인한다.

| 시나리오 | 후보 응답 | 기대 결과 |
| --- | --- | --- |
| error | 모델 판단 실패로 HTTP 503 | 이전 버전 복구 |
| slow | 26초 후 HTTP 200, 25초 초과 | 이전 버전 복구 |
| good | HTTP 200, SEARCH 반환 | 신규 버전 승격 |

콘솔의 `Test evidence` 경로에서 `error.json`, `slow.json`, `good.json`을 확인한다. [AI 전용 CI](../../../.github/workflows/ai-canary.yml)는 [공통 실증 작업](../../../.github/workflows/core-canary.yml)을 호출하고 결과 JSON을 14일간 보관한다. AI 코드만 바뀌면 Core의 DB 복구 실험은 실행하지 않는다.

`main`에서는 Git 트리가 같고 AI 전용 PR 실행이 성공한 경우에만 [AI 검사 결과를 재사용](../../../docs/merge-protection.md#canary와-장애-복구-검사-재사용)한다. 코드가 다르거나 기록을 확인할 수 없으면 오류·지연·정상 시나리오를 모두 실행한다. 수동 실행은 언제나 새로 측정한다.

이 실험은 모델 답변의 정확도, 실제 사용자 트래픽의 분배 비율, AWS 권한 및 ECR, EKS 장애 복구 시간을 검증하지 않는다. GitHub와 ECR 대신 임시 Git과 kind 노드의 로컬 이미지를 사용한다. 배포 기록과 소스 확인은 실험용 저장소에 맞게 대체한다.

## 로컬 kind 실측 예시

단일 노드에서 기존 로컬 이미지의 의존성과 현재 소스를 조합해 각 시나리오를 한 번씩 실행했다. 시간은 후보 요청 30건의 전송 시작부터 측정했다. 최종 확인에는 이미지 ID 대조와 일반 Service를 통한 후속 요청 10건이 포함된다.

| 시나리오 | 품질 판정까지 | 최종 확인까지 | 결과 |
| --- | ---: | ---: | --- |
| error | 75.20초 | 131.94초 | 자동 복구 |
| slow | 72.99초 | 107.84초 | 자동 복구 |
| good | 74.27초 | 149.21초 | 후보 승격 |

오류와 지연 시나리오에서는 이전 이미지로 돌아왔고, 정상 시나리오에서는 후보 이미지가 실행됐다. 세 경우 모두 후속 요청 10건이 전부 성공했다. 측정값에는 분석 대기 시간과 클러스터 상태 조회 시간이 포함되며 운영 환경의 복구 시간으로 해석할 수 없다.
