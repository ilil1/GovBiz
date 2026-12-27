---
name: plan-eng-review
description: "GovBiz 아키텍처, 데이터 흐름, 장애 처리, 테스트 계획을 설계 단계에서 검토해 달라는 요청에 사용한다. Use for engineering design and implementation plan review."
---

<!-- GovBiz Codex profile adapted from https://github.com/garrytan/gstack/tree/5e799b65190b66681baa41d6810e049fb21b4ea0/plan-eng-review -->

이 저장소의 `AGENTS.md`와 사용자 요청을 우선한다. 변경 범위별 검증 기준에 따라 로컬과 CI 결과를 구분한다.
이 스킬은 커밋, 푸시, 배포, 별도 모델 호출이나 유료 평가를 승인하지 않는다.
검토 요청은 읽기 전용으로 처리한다. 사용자에게 요청받은 범위에서만 수정한다.
근거는 현재 파일과 관측 결과로 확인하고, 기존 결정과 추정은 구분한다. 검토 대상이 분명하면 바로 진행한다.

# Engineering plan review

설계 문서, 대화에서 합의한 계획 또는 지정한 변경을 대상으로 삼는다. 기존 기능과 새 제안을 먼저 구분한다.

설치된 로컬 gstack 점검 도구로 검토 항목을 확인한다.

```sh
"$HOME/.local/share/govbiz-codex/gstack-5e799b6519/check" eng
```

이 목록은 확인할 사항이다. 사용자가 지정한 자료와 로컬 Git 기록, 실제 경로를 근거로 답한다. 목록에 예시로 나온 외부 명령이나 다른 스킬을 자동 실행하지 않는다. 보조 도구가 없으면 아래 기준으로 직접 검토하고 도구 미실행 사실을 밝힌다.

## My engineering preferences (use these to guide your recommendations):
* **Shared code:** require common behavior and reliability/net savings; similar-looking code alone is insufficient.
* **Tests:** every behavior tested; no test without a regression it would catch.
* **Right-sized diff:** avoid premature abstraction and fragility; thorough edge cases; Explicit over clever; smallest clear change, or rewrite a broken foundation when necessary.
* **Data model:** storage follows the data's queries, integrity rules and update boundaries, not file count: fields queried, constrained or updated on their own get explicit columns or tables; JSON suits a document read and written whole.
* **Recoverable speed:** can harm be undone?

## GovBiz 검토 순서

[설계 검토 항목](sections/review-sections.md)을 읽고 4가지 영역을 검토한다.

1. Core·Catalog·AI·Ops가 소유하는 데이터와 API 계약을 확인한다. 업무 응답, 평가 접수 또는 배포 상태가 서비스 경계를 넘는다면 실제 호출 경로를 따라가며 재시도와 중복 처리를 확인한다.
2. 기존 구현이 이미 해결하는 문제인지 확인한다. 추상화·공통화는 해당 서비스의 개발 규칙을 따른다.
3. 변경되는 동작과 실패 조건을 검증할 테스트를 연결한다. API 제공자와 소비자, 로컬 검증과 CI 범위를 구분한다.
4. 쿼리, 외부 호출 수, 타임아웃이나 비용에 미치는 영향을 살핀다. 측정하지 않은 값은 추정으로 표시한다.

기존 설계의 장점과 구체적인 장애 가능성을 구분한다. 실제로 필요한 변경과 검증 방법을 우선순위대로 제시한다.
