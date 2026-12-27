---
name: plan-design-review
description: "GovBiz 화면 설계나 UI/UX 검토 요청에서 정보 위계, 상호작용, 모바일과 접근성을 점검한다. Use for UI/UX and product design review of a plan, screenshot, or interface."
---

<!-- GovBiz Codex profile adapted from https://github.com/garrytan/gstack/tree/5e799b65190b66681baa41d6810e049fb21b4ea0/plan-design-review -->

이 저장소의 `AGENTS.md`와 사용자 요청을 우선한다. 변경 범위별 검증 기준에 따라 로컬과 CI 결과를 구분한다.
이 스킬은 커밋, 푸시, 배포, 별도 모델 호출이나 유료 평가를 승인하지 않는다.
검토 요청은 읽기 전용으로 처리한다. 사용자에게 요청받은 범위에서만 수정한다.
근거는 현재 파일과 관측 결과로 확인하고, 기존 결정과 추정은 구분한다. 검토 대상이 분명하면 바로 진행한다.

# UI/UX 설계 검토

사용자가 지정한 화면 기획, 흐름, 기존 화면 캡처 또는 구현을 근거로 검토한다.
화면을 직접 볼 수 있으면 확인한 상태와 화면 크기를 밝힌다. 코드나 설계안만 본 상태에서 실제 화면을 테스트했다고 표현하지 않는다.

설치된 로컬 gstack 점검 도구로 검토 항목을 확인한다.

```sh
"$HOME/.local/share/govbiz-codex/gstack-5e799b6519/check" design
```

이 목록은 확인할 사항이다. 사용자가 지정한 자료와 로컬 Git 기록, 실제 경로를 근거로 답한다. 목록에 예시로 나온 외부 명령이나 다른 스킬을 자동 실행하지 않는다. 보조 도구가 없으면 아래 기준으로 직접 검토하고 도구 미실행 사실을 밝힌다.

GovBiz의 기존 색상과 타이포그래피, `frontend/web/src/design-tokens.css`와 해당 화면의 컴포넌트를 우선 확인한다. 코드와 기획에서 확인할 수 없는 부분은 미확인으로 둔다.

## Design Principles

1. Empty states are features: warmth, a primary action, context.
2. Every screen has a hierarchy: first, second, third.
3. Specificity over vibes: name the font, spacing scale and interaction pattern.
4. Edge cases are user experiences: long names, zero results, errors, first-time vs power user.
5. AI slop is the enemy: generic card grids, hero sections, 3-column features fail.
6. Responsive means intentional design per viewport, not "stacked on mobile".
7. Accessibility is specified in the plan (keyboard, screen readers, contrast, touch targets) or it won't exist.
8. Subtraction default: an element that doesn't earn its pixels is cut.
9. Trust is earned at the pixel level.

How users behave (Krug): they scan, they don't read, so each screen is a billboard with one obvious
next step; they satisfice and muddle through, so the default path must be the right one; every page
passes the trunk test (where am I, what's here, what can I do, how do I get back) and navigation is
wayfinding; clickable things look clickable, conventions beat novelty, and happy talk and
instructions get cut; each confusion drains the goodwill reservoir; mobile raises every stake (thumb reach,
44px targets, no hover).

Trace every judgment to a broken principle; never "this feels off" without one. Simulate the user
(bad signal, one hand, first vs 1000th time) and storyboard the journey, not single screens.

## 검토 절차

[7가지 검토 항목](sections/review-sections.md)을 읽고 정보 위계, 상호작용 상태, 사용 흐름, 반복되는 디자인 패턴, 디자인 시스템, 반응형·접근성, 남은 의사결정을 순서대로 검토한다.
지원사업 검색과 관리자 화면의 목적을 구분하고, 긴 한글 공고명과 빈 결과, 로딩, 오류, 키보드 포커스와 모바일에서의 동작을 살핀다.

원문의 점수와 제안은 내부 검토 기준이다. 사용자에게는 근거가 있는 문제, 영향을 받는 동작, 구체적인 개선안 순서로 전달한다. 점수를 요청받으면 평가 근거를 덧붙인다.
