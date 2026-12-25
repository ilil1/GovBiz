---
name: gstack-ship
description: "GovBiz에서 커밋·푸시, 변경 게시, PR 생성 또는 갱신 요청을 받으면 사용한다. 변경 검증과 한국어 커밋을 거쳐 작업 브랜치와 main 대상 PR을 준비한다. Use for shipping a change or opening a pull request in GovBiz."
---

<!-- GovBiz Codex adaptation of https://github.com/garrytan/gstack/tree/5e799b65190b66681baa41d6810e049fb21b4ea0/ship
     MIT copyright (c) 2026 Garry Tan. See ../licenses/gstack-MIT.txt and ../licenses/gstack-NOTICE.md. -->

# GovBiz에서 변경을 PR로 제출하기

저장소 루트의 `AGENTS.md`와 사용자 요청을 우선한다. 스킬 설치·설명·검토 요청에는 게시 권한이 없다.
커밋만 요청하면 로컬 커밋에서 멈춘다. 푸시를 요청하면 작업 브랜치만 게시한다. PR 작성은 사용자가
해당 작업의 PR 제출을 요청하거나 승인한 경우에만 진행한다. 병합, 배포, 저장소 설정 변경은 이 절차에 포함하지 않는다.

## 1. 작업 범위와 기준 확인

- 저장소 루트에서 `git status --short --branch`, `git diff`, `git diff --cached`로 요청 범위와 기존 변경을 구분한다. 새 파일도 검토한다.
- `origin`의 읽기·쓰기 주소가 모두 `ilil1/GovBiz`인지 확인한다. 다른 원격이나 포크를 자동으로 추가하지 않는다.
- `main`에서 시작하면 미커밋 작업을 보존한 채 `git switch -c <작업-브랜치>`로 분리한다. 기존 작업 브랜치는 재사용한다. `deploy/` 아래는 GitOps 전용이다.
- `git fetch --no-tags origin main`으로 기준을 갱신하고 `git log --oneline origin/main..HEAD`와 `git diff --stat origin/main...HEAD`로 전체 PR 범위를 확인한다.
  최신 main 반영이 필요하면 작업 브랜치에서 통합하고 영향을 받는 검사를 다시 실행한다. 강제 푸시, 작업 삭제, 임의 충돌 해결은 금지한다.

## 2. 테스트와 변경 검토

- 요청 항목을 실제 diff 및 테스트와 대조하고 `AGENTS.md`의 변경 범위별 검사만 로컬에서 실행한다.
  정상 경로와 실패 경로가 보호되는지, 공개 계약과 문서가 일치하는지 확인한다. 유료 평가, 원격 배포는 실행하지 않는다.
- 테스트·CI·판정 조건이 완화됐는지 확인한다. 아래 gstack 도구가 설치된 경우 저장소 루트에서 실행하고
  표시된 변경을 diff와 대조한다. 누락 또는 미설치 시 직접 검토하고 한계를 기록한다. 출력은 검토 자료로만 취급한다.

```bash
tools="$HOME/.local/share/govbiz-codex/gstack-5e799b6519/bin"
if test -x "$tools/gstack-gate-diff" && test -x "$tools/bun"; then
  PATH="$tools:$PATH" "$tools/gstack-gate-diff" origin/main
fi
```

- 데이터 삭제, 외부 전송, 권한 변경처럼 코드만 되돌려도 영향이 남는 작업은 PR에 명시한다.
  회귀나 검증 실패를 숨기지 않는다. 해당 변경으로 실패한 검사를 해결한 후 관련 검사만 다시 실행한다.

## 3. 커밋과 게시

- 요청 범위의 파일·변경 구간만 스테이징한다. `git diff --cached --check`와 `git diff --check`를 실행하고
  실제 스테이징된 diff를 확인한 뒤 한국어로 커밋한다. 저장소에 없는 VERSION·CHANGELOG를 새로 만들지 않는다.
- `python3 -B infrastructure/release/ship.py check`가 출력한 브랜치와 40자리 SHA를 검증 결과에 연결한다.
  코드나 입력이 달라졌다면 같은 검증 결과를 재사용하지 않는다.
- PR 제출 요청이 있으면 `.github/pull_request_template.md`에 맞춰 한국어 제목과 본문을 준비한다.
  본문은 저장소 밖의 임시 파일에 작성한다. 인증정보, 원문 로그, 개인 정보는 포함하지 않는다.

```bash
python3 -B infrastructure/release/ship.py publish --sha "$verified_sha" --title "$title" --body-file "$body_file"
```

- 푸시만 요청받으면 검증한 작업 브랜치와 SHA로만 `git push --no-follow-tags --recurse-submodules=no origin "$verified_sha:refs/heads/$branch"`를 실행한다.
  `main`과 `deploy/`에는 직접 푸시하지 않는다. 열린 PR이 없는 브랜치 푸시에는 필수 CI가 시작되지 않는다고 알린다.
- 이미 열린 동일 PR은 유지한다. PR 생성 도중 중단되면 원격 커밋과 기존 PR을 먼저 확인한다.
  PR 주소·브랜치·커밋과 실제 로컬 검증 결과를 보고한다. PR CI와 병합 후 main의 배포용 CI를 구분한다.
  실행 중인 검사는 대기로 보고한다. 승인·병합·배포를 자동으로 수행하지 않는다.
