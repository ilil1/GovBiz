# GovBiz용 Codex 스킬

Codex가 이 저장소의 하위 경로에서도 읽는 프로젝트 스킬이다. 필요한 작업을 한국어로 요청하거나 다음과 같이 직접 선택한다.

| 출처 | 호출 예시 |
| --- | --- |
| Superpowers | `$brainstorming` 공고 검색 조건을 확장하기 전에 빠진 요구사항을 찾아 줘. |
| Superpowers | `$writing-plans` 확정한 API 변경을 서비스별 구현 단계로 나눠 줘. |
| Superpowers | `$test-driven-development` 신청 마감일 경계값을 실패하는 테스트로 먼저 재현해 줘. |
| Superpowers | `$systematic-debugging` 평가 이력에 점수가 누락된 원인을 추적해 줘. |
| Superpowers | `$verification-before-completion` 이번 변경의 검증 범위를 점검해 줘. |
| gstack | `$plan-eng-review` 이 평가 재시도 설계를 검토해 줘. |
| gstack | `$review` 현재 작업 트리의 변경을 검토해 줘. |
| gstack | `$plan-design-review` 운영 모니터링 화면의 사용 흐름과 접근성을 검토해 줘. |
| gstack | `$gstack-ship` 변경을 검증하고 한국어로 커밋한 뒤 작업 브랜치에 푸시하고 main 대상 PR을 만들어 줘. |

## 적용 범위

[개발 규칙](../../AGENTS.md)에 따라 변경 범위별 로컬 검증과 CI 결과를 구분한다. [PR 제출 절차](../../docs/merge-protection.md)를 따른다.
`$gstack-ship`은 사용자가 요청한 커밋·작업 브랜치 푸시·PR 제출까지만 수행한다. 자동 병합이나 배포는 하지 않는다.
전체 플러그인의 시작 훅과 외부 모델 리뷰, 텔레메트리, 브라우저 설치는 포함하지 않았다.

[Superpowers 원본](https://github.com/obra/superpowers/tree/522986dabe61efd8bee711a6ffe30df679cf6195)의 다섯 스킬을 프로젝트의 테스트·설계 절차에 맞췄다.
[gstack 원본](https://github.com/garrytan/gstack/tree/5e799b65190b66681baa41d6810e049fb21b4ea0)의 Codex용 출력에서 세 검토 절차와 체크리스트를 선택했다. 같은 버전의 [ship](https://github.com/garrytan/gstack/tree/5e799b65190b66681baa41d6810e049fb21b4ea0/ship)을 [GovBiz용 Codex 스킬](gstack-ship/SKILL.md)로 조정했다. 검증과 게시에는 저장소의 개발 지침, Git, GitHub CLI와 [ship.py](../../infrastructure/release/ship.py)를 사용한다.
UI/UX 검토에서는 사용자가 제공한 화면이나 직접 확인한 결과를 기획과 함께 사용한다.

선택 사항인 gstack 검토 보조 도구와 전용 Bun의 설치 경로는 `~/.local/share/govbiz-codex/gstack-5e799b6519/`이다. 프로젝트 실행에는 필요하지 않다.
보조 도구는 설계 점검 항목 조회, 테스트·CI 변경 목록 집계, 리뷰 지적의 파일·줄 대조를 지원한다.
다른 환경에 이 디렉터리만 복사하면 지침은 사용할 수 있으나 별도 설치한 로컬 보조 명령은 제공되지 않는다.
원본 출처와 고지 사항은 [라이선스](licenses/)에 있다.
