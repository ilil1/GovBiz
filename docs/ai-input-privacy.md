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
