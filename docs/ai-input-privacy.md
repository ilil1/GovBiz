# GovBiz에서 AI에 전달하는 개인정보 줄이기

검색 대화와 공고 질문은 한 번의 사용자 입력으로 여러 AI 요청을 만든다. Gov 에이전트가 의도를 분류할 때 개인정보를 가려도 후속 서비스가 원래 질문을 다시 읽으면 보호가 이어지지 않는다. 이 문제를 가상 데이터로 재현하고, Core가 각 요청을 구성할 때 같은 규칙을 적용하도록 바꿨다.

## 검증 사례

| Core에서 관찰한 지점 | 수정 전 가상 입력 | 수정 후 기대하는 전달값 |
|---|---|---|
| 검색 조건 해석 클라이언트 | 수출 010-0000-0000 | 수출 [전화번호] |
| 이전 검색 조건 재사용 | 수출 demo@example.invalid | 수출 [이메일] |
| 기업의 지원 목적 | 인증 000-00-00000 | 인증 [사업자등록번호] |
| 공고 근거 검색·생성 직전 | 신청 기간 demo@example.invalid 000000-1000000 | 신청 기간 [이메일] [주민등록번호] |

수정 전 검색 대화 테스트는 전화번호가 남아 실패했다. 공고 답변 테스트도 원문이 그대로 전달돼 예상한 인자와 일치하지 않았다. 두 테스트는 실제 모델 호출 없이 Core에서 나가는 값을 검사한다.

| 검증 시점 | 실행 | 실패 | 건너뜀 |
|---|---:|---:|---:|
| 수정 전 검색 대화·공고 답변 | 70 | 2 | 미집계 |
| 수정 후 동일 범위 | 70 | 0 | 0 |
| 수정 후 Gov 에이전트·도우미·토큰 검증 추가 | 60 | 0 | 0 |

수정 후 JDK 21에서 실행한 7개 테스트 클래스의 합계는 130건이다. 이 중 개인정보 보호를 위해 새로 추가한 사례는 2건이다.

## 설계

- [공통 마스킹 규칙](../backend/core-service/src/main/kotlin/ai/govbiz/core/_common/helper/AiPiiMaskingHelper.kt)은 식별자 패턴을 유형별 표기로 치환한다.
- [검색 조건 해석](../backend/core-service/src/main/kotlin/ai/govbiz/core/supportprogram/service/conversation/SupportProgramConversationService.kt)은 현재 메시지와 검색 조건, 추가 질문과 초안, 대기 중인 제안, 직전 검색에 같은 규칙을 적용한다. 지역과 지원 목적 등 일반적인 검색 정보는 유지한다.
- [공고 근거 답변](../backend/core-service/src/main/kotlin/ai/govbiz/core/supportprogram/service/evidence/SupportProgramEvidenceService.kt)은 검색과 생성이 공통으로 사용하는 질문을 먼저 가린다. Gov 에이전트를 거치지 않는 직접 호출도 이 서비스를 사용한다.

## 재현 방법

JDK 21에서 저장소 루트를 기준으로 실행한다.

```sh
cd backend/core-service
./gradlew test --tests '*SupportProgramConversationServiceTest' --tests '*SupportProgramEvidenceServiceTest' --no-daemon
```

[검색 대화 테스트](../backend/core-service/src/test/kotlin/ai/govbiz/core/supportprogram/service/conversation/SupportProgramConversationServiceTest.kt)의 `masksPersonalDataInMessagesAndReusedSearchContexts`와 [공고 답변 테스트](../backend/core-service/src/test/kotlin/ai/govbiz/core/supportprogram/service/evidence/SupportProgramEvidenceServiceTest.kt)의 `masksQuestionBeforeEvidenceRetrievalAndGeneration`을 확인한다. 결과는 Core의 `build/reports/tests/test/index.html`에서 볼 수 있다.

## 보장 범위

이 검증은 지정한 사용자 입력 필드와 네 가지 패턴을 다룬다. 이름·주소·비표준 표기나 공고 본문은 검사 대상에서 제외했다. 정규식은 비슷한 형식의 일반 숫자도 가릴 수 있다. 실제 외부 전송, 최종 답변의 민감정보 포함 여부, 프롬프트 인젝션과 탈옥 방어율은 별도 검증이 필요하다.

## AI 서비스의 요청·응답 검사와 운영 통계

Core의 식별자 치환 이후에도 AI 서비스는 [단계별 검사](../backend/ai-service/app/ai_security.py)를 수행한다.
[NeMo Guardrails와 Presidio](../backend/ai-service/app/ai_guardrails.py)는 AI 서비스 안에서 실행된다.
이 검사를 위해 별도 서버를 띄우거나 외부 모델에 원문을 전송하지 않는다.

| 단계 | 검사와 처리 |
| --- | --- |
| 사용자 입력·공고 및 신청 자료 | Gov 에이전트와 검색 대화, 도우미 입력, 검색 질의, 공고 청크와 후보, 중복 지원 검토 자료, 신청서 추출 텍스트에서 GovBiz가 인증정보를, NeMo가 지시 변경 패턴을 검사한다. |
| 도우미 도구 호출 | NeMo가 실행할 도구와 인자 형식을 등록된 스키마와 대조한다. 인자의 문구도 검사한 뒤 묶음 안의 도구를 실행한다. |
| 도구 결과 | Presidio가 일반 텍스트의 이메일·전화번호·주민등록번호·사업자등록번호 패턴을 가린다. 카드 연결용 식별자와 날짜 등은 유지한다. 결과 내용 검사와 NeMo의 호출·응답 짝 확인은 별도로 센다. |
| 최종 답변 | 공고 답변·도우미 답변·신청서 초안·중복 지원 검토 결과에 인증정보, 개인 식별 패턴, 지시 변경이나 내부 지침 표기가 남으면 차단한다. 하이픈 없는 10자리 숫자는 도구 결과에서만 사업자등록번호로 처리한다. 검색 대화는 검증된 응답 코드에서 서버가 안내 문구를 선택한다. |

- 입력과 근거 검사에서 차단되면 해당 단계의 모델 호출을 중지한다. 답변 차단 시에는 이미 사용한 토큰이 있다.
- AI HTTP 경계에서 차단하면 422와 고정 코드 AI_SECURITY_BLOCKED를 반환한다. 각 Core 클라이언트는 기존 오류 계약에 따라 처리한다.
  도우미 도구 결과 차단은 해당 도구 실패로 처리하며, 차단한 원문은 모델에 전달하지 않는다.
- 관리자 화면의 AI 보안 모니터링은 Core가 AI 응답에서 수집해 MySQL에 저장한 검사와 차단 이력을 조회한다.
  여러 서버의 기록이 합산되고 재시작 후에도 유지된다. 적용 전 프로세스 통계는 소급하지 않는다.
  한 번의 검사에 여러 문단이 포함돼도 한 건으로 세고 처음 감지한 사유만 기록한다. 한 요청에서 여러 번 검사할 수 있다.
  차단율은 차단 횟수를 전체 검사 횟수로 나눈 값이다. 검사 기록이 없으면 계산하지 않는다.
- 같은 검사에 두 라이브러리가 참여하면 보안 검사 1건, 공동 검사 1건으로 세고 각 엔진의 검사 참여 건수에도 한 번씩 포함한다.
  한 도구 결과의 여러 값을 가려도 마스킹은 한 건이다. 해당 내용 검사가 차단되면 차단만 집계한다.
- 보안 이력에는 Core 수신 시각, 기능, 검사 단계, 차단 사유와 처리 엔진, 수집된 경우 추적 ID를 남긴다.
  검토 시 관리자 ID, 시각, 판정과 버전을 추가한다. 원문과 관리자 자유 입력은 저장하지 않는다.
  검토는 사후 분류이며 기존 차단 건수와 검사 규칙을 변경하지 않는다.
- Core가 응답을 받지 못했거나 통계 저장에 실패한 경우와 Core를 거치지 않은 검사는 집계에서 빠진다.
  수집 실패는 기능과 오류 종류만 기록하며 서비스의 기존 응답을 유지한다.
- 조회 종료일의 차단이 5건 이상이고 직전 6일 중 검사가 있었던 날의 평균 차단 수의 2배 이상이면 화면에 증가 안내를 표시한다.
  비교 가능한 날이 3일 이상일 때만 표시하며 별도의 알림은 발송하지 않는다. 전일 대비 수치는 전날 하루 전체와 비교한다.
- 정규식 기반이라 공고에 공개된 연락처도 차단할 수 있다. 이름·주소, 모든 비표준 표기, 이미지에만 있는 지시,
  의미를 바꿔 표현한 요청 전반을 식별하지 못한다. 독립 평가 실행기에는 HTTP 라우터의 검사가 적용되지 않는다.

AI 서비스의 검증 사례는 [보안 회귀 테스트](../backend/ai-service/tests/test_ai_security.py)에 있다.
가상 입력과 고정 응답으로 호출 전 차단과 결과 차단, 원문 없는 통계를 확인한다.
