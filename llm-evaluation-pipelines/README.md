# Prefect 기반 LLM 평가 파이프라인

GovBiz는 공고에 대한 답변을 평가할 때 같은 실행기로 저장 답변을 다시 채점하거나 새 답변을 생성해 비교한다.
`serve.py`가 Prefect에 평가 작업을 등록하고, 요청을 받은 실행기가 `orchestration/`에서 실행 순서를 제어한다.
평가 로직은 `engine/`에서 관리하며 Prefect 없이도 저장 답변을 채점할 수 있다.

```text
llm-evaluation-pipelines/
├── pyproject.toml, uv.lock        # 실행기 의존성과 잠금 파일
├── serve.py                       # Prefect 등록과 실행 대기
├── engine/                        # govbiz-evaluation-engine
│   ├── pyproject.toml, setup.py   # 평가 엔진 설치 및 패키징
│   ├── evaluators/                # 답변 생성 요청, 상태·인용 채점, DeepEval 판정
│   ├── prompt_comparison/         # 관리자 프롬프트 비교 전용
│   │   ├── question_generation.py  # 공고별 문항·기대 답변 생성과 검증
│   │   └── pair_judge.py          # 변경 전후 답변의 순서를 바꿔 A/B 판정
│   ├── reports/                   # 기준·후보 지표 비교 및 보고서 생성
│   ├── integrations/              # OpenAI 호출, Ops 예산 승인·정산 및 결과 저장
│   └── tests/
├── orchestration/                 # govbiz-orchestration의 Prefect 실행 코드
│   ├── flows.py                   # 수동·정기 요청 처리, 실행 명세 확인
│   ├── capture.py                 # 기준·후보 평가와 비교 순서
│   ├── tasks.py                   # 평가 엔진 호출과 작업별 재시도
│   ├── clients.py                 # Langfuse 점수 등록
│   ├── memory_results.py          # 실행 기록 보관과 Ops 전송 준비
│   └── tests/
└── tests/                         # 설치 패키지, 실행 진입점, 리소스 경로 검증
    └── fixtures/                  # 관리자 등록 자료 예시와 합성 테스트 입력
```

## 패키지와 평가 자료

`govbiz-orchestration` 패키지는 `pipelines.serve`와 `pipelines.orchestration`을 설치한다.
`govbiz-evaluation-engine`은 기존 `support_program_evidence` 모듈 이름을 유지한다.
실행 흐름이 평가 엔진을 호출하며, 엔진은 Prefect나 `pipelines`를 가져오지 않는다.

실행기와 AI 서비스는 `packages/govbiz-ai-runtime/`의 답변 생성 코드를 공유한다.
Ops와 실행기는 `packages/govbiz-evaluation-contracts/`의 자료 카탈로그와 실행 명세를 공유한다.
공통 모듈 `model_operations.py`에 정의한 문항 순서와 판정 단계로 Ops는 최대 호출 수를 계산하고
실행기는 해당 호출 번호로 승인을 요청한다. 미측정 문항의 번호는 비워 둔다.
실행기는 서비스 내부 모듈을 직접 가져오지 않고 Ops HTTP API로 예산을 승인·정산하고 결과를 전송한다.

여러 공고의 검색 순위를 평가하는 [검색 평가 도구](../evaluation/support-program-search/README.md)는
별도 프로세스로 실행한다. 공고 수집과 일일 보고서는 구현되거나 Prefect에 등록된 작업이 없다.

T3와 T6 모두 Ops가 T1의 게시 버전에서 질문·공고 근거·저장 답변을 읽어 실행 설정과 함께
명세에 고정한다. `serve.py`는 두 Deployment를 같은 Runner에 등록한다. 동시에 한 건씩 실행한다.

| 평가 | Deployment | 실행 명세 전달 |
| --- | --- | --- |
| T3 수동 | `answer-evaluation` | Ops가 접수 후 명세를 Flow Run 매개변수로 보낸다. |
| T6 정기 | `scheduled-answer-evaluation` | Ops API가 일정을 직접 등록하면 Prefect가 계획 ID만 담은 회차를 예약한다. 실행기는 Ops에 회차 승인을 요청해 명세를 받는다. |

Ops Service의 [실행 연동 모듈](../backend/ops-service/README.md#평가-실행-도구와-ops의-연동)은
Prefect HTTP 요청과 상태 변환을 담당한다. 이 디렉터리의 `orchestration/`은 실행기 안에서
Prefect SDK로 Flow와 Task를 실행한다. 채점 계산은 `engine/`에서 수행한다.

`LLMOPS_EXECUTION_WEBHOOK_ENABLED=true`이면 `serve.py`가 시작할 때 Prefect에
`govbiz-evaluation-status` 자동화와 Webhook 블록을 등록하거나 갱신한다.
Prefect는 두 평가 Deployment의 실행·취소 진행과 종료 이벤트를 감지해 Ops 내부 API에 실행 ID를 보낸다.
Ops는 [Prefect의 최신 상태를 조회해 평가 이력을 갱신](../backend/ops-service/README.md#실행-상태의-백그라운드-확인)한다.
실행이 완료되면 일괄 저장 시 검증한 결과와 연결한다. 검증된 결과가 없으면 `RESULT_ERROR`로 표시한다.
자동화 등록에 실패해도 평가 실행기는 기동하며, 등록 오류를 해결한 뒤 재기동하면 다시 등록한다.

정기 실행은 `evaluate_scheduled_answer`가 계획 ID와 현재 Flow Run ID로 Ops의 승인을 요청한다.
Ops는 회차 접수 시점에 상세 공고 답변에 적용된 프롬프트를 실행 명세에 고정한다.
운영 프롬프트가 바뀌어도 같은 실행 ID의 승인 재요청에는 처음 승인한 명세를 반환한다.
실행기는 Langfuse에서 지시문을 다시 조회하지 않고 승인받은 본문과 해시를 사용한다.
Ops가 승인하면 `evaluate_saved_capture.fn`을 같은 실행 안에서 호출한다. 두 경로 모두
`orchestration/flows.py`에서 명세를 검증하고 평가 입력을 메모리에 준비한다.
차단되거나 중복된 회차는 모델 호출 없이 끝난다. 승인 요청의 통신 실패만 최대 두 번 재시도하며
평가 Flow 자체는 자동 재시도하지 않는다. [Ops의 일정 등록과 회차 승인](../backend/ops-service/README.md#종료일이-있는-일별-정기-평가)을 참고한다.

실행기 이미지에 평가 원문이나 저장 답변을 포함하지 않는다. `bundle_runner_inputs.py`는 코드 검증에
필요한 의존성 명세와 잠금 파일만 묶는다. `tests/fixtures/`는 테스트에서만 사용한다.
[과거 답변과 실행 기록](../evaluation/answer-history/)은 Ops의 이력 조회와 오프라인 재현용이다.
과거 공고 답변을 재채점할 때는 등록된 자료와 저장 답변의 해시가 일치해야 한다.
과거 접수 상태를 재현하는 격리 테스트에서만 실행기에 해당 기록을 읽기 전용으로 연결한다.

실행 명세의 파일 식별자는 디렉터리를 옮겨도 유지한다. 예를 들어 `pipelines/evaluation/flows.py`는
현재 저장소의 `llm-evaluation-pipelines/orchestration/flows.py`와 설치된 `pipelines.orchestration.flows`를 가리킨다.
검증에 필요한 파일이 누락되면 이전 디렉터리를 탐색하지 않고 검증을 중단한다.

새 답변 평가에서 `orchestration/flows.py`는 `engine/evaluators/faithfulness.py`와
`answer_relevancy.py`를 차례로 호출한다. `evaluate.py`는 문항별 판정 결과를 검증하고
점수를 집계한다. `engine/integrations/`의 `budget_client.py`와 `artifact_client.py`가
Ops에 예산 승인·정산과 결과 저장을 요청한다. 실행기는 답변과 호출별 사용량을 중간에 저장하고
문항별 결과·비교 결과·실행 기록은 한 번에 전송한다. Ops는 실행 조건과 결과를 대조한 뒤
최종 결과와 검증 성공 표시를 한 트랜잭션으로 저장한다.

`orchestration/tasks.py`의 `compare-evaluation-results` 작업이
[`engine/reports/reporting.py`](engine/reports/reporting.py)의 `create_report`를 호출한다.
평가 자료와 문항이 같은지 확인하고 후보·기준의 지표와 문항별 결과를 JSON으로 정리한다.
`orchestration/clients.py`는 문항별 점수를 Langfuse에 등록한다.
React 평가 보고서는 Ops에 저장된 `comparison`을 조회해 점수와 문항별 변화를 표시한다.
이 화면을 열 때 모델을 다시 호출하거나 HTML 파일을 생성하지 않는다.

[AI HTTP 검증 도구](../backend/ai-service/integration/serve_flow.py)는 별도로 실행한다.
이 도구는 호출 수를 제한하고 사용량을 기록하며 Prefect 실행기 이미지에는 포함하지 않는다.

## 프롬프트 자동 비교

[관리 화면과 접수 API](../backend/ops-service/README.md#실제-공고로-프롬프트-변경-전후-비교)는
공식 공고 본문을 고정하고 유료 실행 승인 후 기존 `answer-evaluation`에 자료 준비를 요청한다.
`engine/prompt_comparison/question_generation.py`는 공고별로 한 번씩 맞춤 질문 4개와 기대 답변, 핵심 조건,
금지 주장, 원문 인용을 생성한다. 지정 문단에서 연속된 인용문이 확인되어야 하며 복합 조건은 근거가 둘 이상,
근거 부족 문항은 인용이 없어야 한다. 형식과 인용 검사를 통과하면 판정 모델에 별도 요청을 보낸다.
질문별 구체성, 답변, 조건, 금지 주장, 근거의 5개 항목이 모두 통과한 공고에 한해 Ops가 원문과 호출
기록을 다시 대조하고 자료를 게시한다. 두 버전과 모든 반복 회차에서 같은 자료를 사용한다.

`ops-sync`가 기존 `answer-evaluation`에 변경 전 실행을 전달하고, 저장과 완료가 확인되면 변경 후 실행을
전달한다. 변경 전 실행이 실패·취소되면 대기 중인 후속 실행을 취소하고 그 예약을 반환한다.
응답을 확인할 수 없는 전송에는 처음 요청한 실행의 멱등성 키를 재사용한다.

- 변경 전과 변경 후에 각각 일반 새 답변 평가와 같은 `engine/evaluators/`의 채점 코드를 실행한다.
  답변 상태와 필수 근거 인용 여부를 검사하고 DeepEval로 근거 충실도와 질문 관련성을 측정한다.
- 변경 후 실행에서만 `orchestration/flows.py`가 같은 실험의 변경 전 답변을 읽어
  `engine/prompt_comparison/pair_judge.py`에 전달한다. 이 모듈은 문항과 요청 해시를 확인한 뒤
  프롬프트·버전·모델 이름을 가리고 두 답변의 순서를 바꿔 OpenAI 판정 모델에 두 번 제시한다.
  두 판정이 같은 답변을 고른 경우에만 우세로 집계한다. 양쪽 모두 동률이면 동률로, 나머지는 불일치로 표시한다.
- 핵심 조건 충족률은 공고별로 생성하고 검증한 조건을 충족한 비율이고, 금지 주장 위반율은 근거 없는 단정 등
  지정한 위반 항목에 해당한 비율이다. 근거 부족 문항은 본문만으로 확인할 수 없다고 안내하는지를 검사한다.
  두 방향에서 각 답변의 판정이 일치한 항목끼리 짝지어 평균을 계산한다. 다른 지표는 양쪽에서 측정한
  문항만 집계한다. 모든 쌍이 완료돼야 전체 결과가 표시되며 누락이나 불일치를 0점으로 바꾸지 않는다.
- 문항당 각 버전에서 답변 1회와 DeepEval 최대 5회, 변경 후에 추가 비교 2회까지 최대 14회를 예약한다.
  준비 단계에는 반복 횟수와 관계없이 공고당 생성 1회와 검증 최대 1회를 추가한다.
  공고 15개·60문항·1회는 최대 870회, 입력 28,508,160토큰, 출력 1,800,000토큰이다.
  실제 사용량은 호출별 장부에서 정산한다. 이 수치는 사용량 상한이며 비용이나 실측 점수가 아니다.

결과는 선택한 공고 본문과 질문에 한정된다. 문항 생성 오류나 AI 판정 편향이 있을 수 있으며
판정 순서를 뒤집어도 두 모델의 독립성이나 공고 전체의 정확성을 보장하지 않는다.

## 설치와 실행

개발 환경에서는 저장소 루트에서 의존성을 설치한다. 실행 명세에 쓰는 의존성 파일은
[LLMOps 운영 안내](../infrastructure/llmops/README.md)의 빌드 절차로 준비한다.

```bash
python3 infrastructure/llmops/scripts/bundle_runner_inputs.py
uv sync --project llm-evaluation-pipelines --locked --no-editable --extra dev
uv run --project llm-evaluation-pipelines --locked --no-editable govbiz-orchestration
```

가상환경을 활성화하면 어느 디렉터리에서든 `govbiz-orchestration`으로 실행기를 시작할 수 있다.
Docker와 Kubernetes는 `python -m pipelines.serve`로 같은 함수를 실행한다. 실행기는 요청별 기록 권한을
확보하고 평가 도중 요청 정보, 생성된 답변과 사용량 증빙을 Ops에 저장한다. 종료 시점에 메모리에만
남아 있던 데이터는 유실될 수 있다. 기존 실행의 답변과 사용량 증빙은 Ops에서 조회할 수 있다.

채점과 Langfuse 점수 등록을 마치면 실행기는 문항별 결과·비교 결과·실행 기록을 한 번에 Ops로 보낸다.
이미 저장한 기록은 변경된 경우에만 본문을 다시 전송한다. Ops는 한 트랜잭션에서 최종 결과를 저장하고
추가 변경을 차단한다. 저장 도중 실패하면 최종 변경만 롤백하고 기존 중간 기록을 유지한다.
실행기는 저장 성공을 확인해야 Flow를 완료하며 확인되지 않은 사용량을 0으로 정산하지 않는다.

실행기는 이전 버전의 `.journal` 디렉터리를 스캔하거나 DB로 자동 전송하지 않는다.
이전 실행 기록이 남은 환경에서는 실행기 교체 전에 결과 볼륨의 미전송 기록을 확인한다.
공용 잠금 위치는 `LLMOPS_WORK_DIR`, Prefect 자체 저장 위치는 `PREFECT_HOME`으로 설정한다.

`serve.py`는 `govbiz-ops-evidence-evaluation` Flow를 `answer-evaluation`이라는 이름으로
Prefect에 등록한다. Ops는 `govbiz-ops-evidence-evaluation/answer-evaluation`으로 이 Deployment를
찾는다. 실행기는 한 번에 한 건씩(`limit=1`) 처리하며 등록만으로 유료 평가를 시작하지 않는다.

수동 평가에서는 저장 답변 확인(`replay`)과 새 답변 생성·평가(`live`)를 선택한다. 정기 평가는 `live`로 실행한다.
과거 판정 전용(`judge`) 및 복구·재평가(`recovery`) 작업은 신규 실행을 중단했다.
Ops에서 기존 이력을 조회하고 관리자가 승인한 기준 답변을 그대로 비교에 사용할 수 있다.
기존 환경은 [Prefect 평가 등록명 전환](../docs/ops-upgrade-runbook.md#prefect-평가-등록명-전환)을 참고한다.

새 답변 평가는 DeepEval 4.3.7로 공고 내용에 대한 답변의 근거 충실도와 질문에 대한
답변의 관련성을 항상 판정한다. 관련성 점수는 사실성이나 질문에 필요한 내용의 완전한
포함을 보장하지 않으며, AI 판정은 사람 검토를 대체하지 않는다. 실제 공고 검색 성능은
측정하지 않는다. 사례당 답변 생성 최대 1회, 충실도 판정 최대 3회, 관련성 판정 최대
2회의 모델 호출을 승인 범위와 예산에 포함한다. 각 유료 호출의 입력 토큰을 전송 전에
계수하고 예산 승인 및 사용량 정산을 거친다. 판정에는 누적 입력 토큰 한도가 필요하다.
`engine/evaluators/deepeval_judge.py`는 두 지표의 판정 단계와 점수 범위를 검증한다.
`engine/integrations/openai_client.py`는 DeepEval 판정, 문항 생성·검증, A/B 판정에 공통으로 쓰인다.
입력 토큰을 계산하고 `budget_client.py`로 호출 승인을 받은 뒤 OpenAI에 요청해 사용량을 기록하고 정산한다.
답변 생성은 `govbiz-ai-runtime`을 사용한다. 두 지표와 A/B 판정의 중간 결과는 `artifact_client.py`로 저장한다.
`faithfulness.py`는 공고 근거와 답변의 주장을 대조하고 `answer_relevancy.py`는 질문과 답변의 관련성을 판정한다.
확인할 주장이나 문장이 없으면 해당 점수는 미측정이며, 판정 실패나 사용량 불명은 성공
점수로 바꾸지 않는다. DeepEval 익명 통계 전송과 자동 dotenv 읽기는 비활성화한다.

Langfuse에는 사례별 근거 충실도(`semanticFaithfulness`)와 질문 관련성(`semanticAnswerRelevancy`)을
숫자 점수로 등록한다. 정상 응답에서는 요청한 점수 ID와 응답 ID가 일치하는지 확인한다.
등록 요청이 시간 초과되면 해당 점수만 최대 60초 동안 재조회하며 자동 재전송은 하지 않는다.
ID·지표명·값이 일치해야 다음 단계로 진행한다. 0점은 등록하며 미측정 지표는 건너뛴다.
답변 생성 Trace가 있으면 해당 Trace에, 없으면 평가 실행 ID를 사용한 세션에 연결한다.

평가자는 같은 공고 자료와 판정 모델·설정 버전의 결과만 비교하며, 측정 사례가 다르면
점수 차이를 계산하지 않는다. 저장 답변을 다시 채점할 때는 모델을 호출하지 않는다.
아래 회귀 검증은 모델 호출을 대역으로 처리하며 유료 평가를 실행하지 않는다.

외부 모델 호출 없는 평가·파이프라인 회귀 검증:

```bash
uv run --project llm-evaluation-pipelines --locked --no-editable --extra dev python -m pytest llm-evaluation-pipelines/engine/tests llm-evaluation-pipelines/tests llm-evaluation-pipelines/orchestration/tests
```

검색 평가 검증은 근거 답변 평가와 별도 프로세스로 실행한다. 저장된 실행 기록은 자동 수집 대상에서 제외한다.

```bash
uv run --project backend/ai-service --locked --extra dev python -m unittest discover -s evaluation/support-program-search/tests
python3 -B -m unittest discover -s evaluation/support-program-search/tests/review
```

AI HTTP 앱과의 통합 검증에는 테스트 전용 의존성 그룹을 별도로 설치한다.
`integration` 그룹은 운영 실행기에는 설치하지 않는다.

```bash
uv sync --project llm-evaluation-pipelines --locked --no-editable --extra dev --group integration
PYTHONPATH=backend/ai-service llm-evaluation-pipelines/.venv/bin/python -m pytest backend/ai-service/integration
```

실행 파일·의존성 잠금·공용 계약이 바뀌면 `execution_release.json`도 갱신하고 Ops와
실행기를 같은 릴리스로 배포한다. 접수한 명세와 실제 설치 코드·입력 해시가 다르면
모델 호출 전에 거절한다. 이전 코드로 접수한 미실행 요청은 새 명세로 다시 접수해야
할 수 있다. 컨테이너·Compose·GitOps 설정은 `infrastructure/`에서 관리한다.
