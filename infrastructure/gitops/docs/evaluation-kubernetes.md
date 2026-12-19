# 평가 실행 환경의 Kubernetes 통합

독립 평가 배포는 [수동 Application](../argocd/applications/local-evaluation/)과 [공유 AppProject](../argocd/projects/local-evaluation/govbiz-evaluation.yaml)를 사용합니다.


개인 kind의 평가 계획은 지정한 커밋의 [공식 Prefect 차트의 로컬 설정](../official-charts/prefect/local/existing-pvc.yaml)과 [평가 실행기 Overlay](../applications/overlays/local/evaluation-runner/)를 사용한다. 상태 조회와 백업은 Prefect의 공식 차트·Git 소스와 실행기의 Kustomize 경로를 확인한다. 구형 배포 경로를 자동으로 변환하지 않는다. EKS의 Prefect Server는 [공식 Helm 차트 설정](../official-charts/prefect/eks/)을 사용한다.

2026-10-08부터 배포 대상의 실행 환경은 Kubernetes로 통일하고 서비스·데이터 경계는 유지한다.
Compose는 로컬 개발에 유지하고, 이전 중에는 기존 인스턴스와 원본 데이터를 보존한다.
개인 환경의 Prefect·실행기·결과 서버는 2026-10-10에 Kubernetes로 실제 이전했다.
같은 날 [Langfuse와 전용 저장소도 실제 이전](langfuse-kubernetes.md)했고, 실행기는 내부 Langfuse
Service를 사용한다. 2026-10-11 웹 배포까지 전체 Argo Application은 9개이며,
이전한 평가·관측의 원본 Compose 중지 대상은 9개다.
개인 환경의 이 전환과 웹·운영 데이터·외부 접근을 포함한 전체 이전 완료는 구분하며,
[전체 Kubernetes 배포 기준](../README.md#최종-배포-목표와-완료-기준)을 적용한다.

현재 배포 설정은 Prefect와 평가 실행기로 구성한다. 최종 결과는 Ops MySQL에 저장한다. 아래의 날짜별 기록은 당시 이전 작업을 설명한다.

## 개인 환경의 실제 이전 완료 범위 — 2026-10-10

당시 `govbiz-evaluation`에서 Prefect·평가 실행기·이전 파일 조회 서버가 각각 `1/1 Ready`로
Ops API·sync도 새 내부 주소로 전환했고, 업무·평가 7개와 관측 1개의 Argo Application이 모두
`Synced/Healthy`이며 마지막 수동 동기화가 성공했다. 자동 동기화·prune는 활성화하지 않았다.

Ops·평가 서비스의 배포 소스는 필수 CI 5개와 이미지 발행이 성공한
`2cab4881fa8b128687a35d0da409ac2c4ee08002`로 고정했다. main의 후속 문서 병합이 기존 CI를
취소해 이전을 계속 지연시키던 문제를 피하면서, 아래 기록의 동일 SHA·receipt·공개 digest를
다시 확인했다. 실제 사용한 발행은 MSA `37924582504`, 실행기 `37939919551`이다.
Core·Catalog·AI는 기존 `e7898ec` 배포를 유지했고, Ops와 평가 실행 소스의 migration·실행 명세
변경이 없음을 확인했다.

- 접수를 버전 11로 닫고 Ops API·sync와 원본 Compose writer를 중지한 뒤 암호화 백업을 생성했다.
  백업 SHA-256은 `c4f09af8dd296511b13104332e18299a30fbfad31ef887e7842b4c9f2d742250`이며
  암호화 파일·키·상세 실행 기록은 저장소 밖에 보관한다.
- Prefect와 결과를 각각 1Gi RWO PVC로 복원했다. 두 PV의 회수 정책은 `Retain`이고,
  SQLite 무결성·UID/GID 10001 쓰기·Pod 교체 후 보존을 확인했다.
- 기동 후 인증된 HTTP로 보고서 8건·등록 결과 파일 32개·Prefect 완료 이력 6건·공유 검토 사본
  2건을 백업과 대조했다. 실제 클러스터에서 저장 서비스 NetworkPolicy의 허용·차단도 확인했다.
- 실제 Ops Pod에서 Prefect·결과 저장소, 실행기 Pod에서 Prefect·Ops FQDN·기존 Langfuse 인증
  통신을 확인했다. `ops-service.govbiz-msa.svc.cluster.local`을 개인 Ops의 허용 Host에 추가했다.
- 접수는 버전 12로 재개했다. 기존 웹 `http://localhost:5173/`의 Core·Ops 포워딩도 새 Pod로
  연결했다. 새 실행 경로는 `관리 화면 → Kubernetes Ops → Prefect → 실행기 → 결과 PVC →
  당시 조회 전용 서비스 → Ops sync/보고서 조회`였다. 이 단계의 Langfuse 점수 기록은 Compose를 이용했고,
  이후 위 Langfuse 이전에서 Kubernetes 내부 Service로 전환하고 접수를 버전 20으로 재개했다.
- 무료 평가 `cfa53e06-c659-4b69-bd89-466eb774133a`가 사례 6개·모델 호출 0회로 완료됐다.
  Prefect flow는 `c275984e-9140-4ba4-8db3-71c491064731`이며, 관리자 로그인·CSRF·동일 요청의
  동일 flow 반환·상세 조회 없는 자동 상태 반영·보고서 HTTP 200·로그아웃 후 접근 차단을 확인했다.
- 첫 평가 `840b94db-9884-4adb-9d50-9a9880893b58`는 Langfuse 점수 조회 시간 초과로 실패했다.
  두 번째 평가는 완료됐지만 확인 클라이언트의 목록 조회가 15초 제한에 걸렸다. 응답 회복 후
  **완료된 동일 요청 ID를 재사용해** 기존 smoke의 나머지 검증을 통과했다. 시간 제한을 늘리거나
  실패 기록을 삭제하지 않았다. 평가 부하 중 응답 지연의 근본 원인과 재발 여부는 후속 확인 대상이다.
- 당시 원본 Compose 평가 컨테이너는 모두 중지했고 볼륨은 유지했다.
  당시 Langfuse 웹·worker·PostgreSQL·ClickHouse·Redis·MinIO는 유지했으며,
  후속 Langfuse 전환을 마친 현재는 이 원본 여섯 서비스도 중지 상태다.

새 평가 데이터의 원본은 이제 Kubernetes PVC다. 전환 전 Compose 데이터로 단순 재기동하거나
URL만 되돌리면 이후 데이터가 빠진다. 기존 `ops-bridge.json`과 Compose를 전제로 하는
`ops_runtime.py --check`는 이 새 구성을 아직 지원하지 않으므로, 과거 연결 파일을 현재 배포
상태로 간주하지 않는다. 백업은 아래의 Kubernetes PVC 경로를 사용한다. 이번 이전은 개인 kind 환경의 결과이며 외부 배포·고가용성의
완료 증거가 아니다.

전환을 막던 코드도 기존 도구 안에서 수정했다. Ops 원본 관측이 별도 평가 AppProject의 세
Application을 정확한 namespace·소유 경계로 구분하도록 했고, 발행 run 두 개를 명시해 검증된
main 조상 SHA를 선택할 수 있게 했다. upstream 조상 확인은 upstream 저장소에서 직접 수행한다.
로컬에서는 원본 관측·중지 계획 31개, 발행·저장 기동 관련 123개, 마지막 upstream 수정 후
release gate·평가 발행 43개 테스트가 통과했다(일부 중복 실행 포함). 변경 production 코드의
Ruff와 `git diff --check`도 통과했다. 테스트 파일의 기존 B023 경고와
`sync_images.py`의 기존 포맷 불일치는 원래 커밋과 비교해 확인했고 이번 범위에서 일괄 수정하지 않았다.
이 도구 변경의 전체 CI는 커밋·푸시 후 확인할 범위다. 배포 이미지 SHA의 기존 CI 성공과 구분한다.

아래 전환 전 기록은 각 시점의 상태이며, 현재 완료 범위는 이 절을 기준으로 한다.

## 전환 후 Kubernetes 데이터 백업·복원 — 2026-10-10

기존 `ops_db_snapshot.py backup`에 `--kubernetes-evaluation`을 연결했다.
Ops의 Kubernetes 내부 연결을 확인하고, 중지된 `govbiz-evaluation`의 세 Deployment와
Prefect·results PVC를 원본으로 사용한다. 후속 `ops_state_snapshot.py backup`은 DB 백업의
원본 종류를 따라가며 암호화·파일 수집·DB 복원·평가 연결 검사는 기존 구현을 공유한다.
전환된 Ops에 옵션 없이 Compose 백업을 시도하면 과거 볼륨을 읽기 전에 거절한다.
[실행 순서와 백업 범위](../../../docs/ops-upgrade-runbook.md#kubernetes로-이전한-평가-pvc-백업)를 참고한다.

개인 환경에서 접수를 버전 13으로 닫고 Ops API·sync와 Kubernetes 평가 서비스 세 개를
잠시 중지해 **새 PVC의 실제 데이터**를 백업했다. 백업 뒤 원래 replica·명세로 모두 재개했고
접수는 버전 14로 열었다. 복원은 재개 후 별도 임시 DB·PVC에서 수행했다.

| 실제 수행 범위 | 결과 |
| --- | --- |
| Ops MySQL | 32개 테이블·240개 행, 덤프·행 수 일치, 원래 인증 해시의 로그인 및 잘못된 비밀번호 거절 |
| 결과 PVC | 74개 파일·44,623,271바이트, 권한·내용 복원 |
| Prefect PVC | 2개 파일·2,400,349바이트, SQLite 무결성과 완료 실행 7건 보존 |
| 평가 연결 | 완료 평가 9건: 로컬 실행 7건 + 공유 검토 사본 2건 |
| Ops 실행 키 | 기존 5개 키의 암호화 보관·서명·artifact 인증 검사. Core 인증·Langfuse 키는 별도 |
| 임시 Kubernetes 복원 | 새 PVC 두 개에 복원, UID/GID 10001 읽기·쓰기, Pod 교체 후 보존, 임시 자원 정리 완료 |
| 운영 복구 | 원본 PVC UID·Deployment 명세 유지, Argo 7개 Synced/Healthy, Ops·평가 Deployment 4개 Ready, 접수 재개 |
| HTTP 확인 | 웹·Ops health 200, Ops → Prefect 200, 전환 후 완료 보고서 200 및 백업 해시 일치 |

백업 SHA-256은 `f3f63215f50fed982a2a405b29c51085dc8ddc10b49be3a744dd8165f63ae803`다.
파일·키·상세 보고서는 저장소 밖 비공개 디렉터리에 보관한다. 원본 Compose 평가 서비스 세 개는
중지 상태를 유지하고 기존 볼륨·Langfuse 실행 상태는 변경하지 않았다. 모델 호출은 0회다.

이 결과는 **전환 후 평가 데이터의 백업과 격리 복원**이다. 전체 장애 복구나 Langfuse 이전,
Core 인증 복구, 원격 백업 보관·주기 실행까지 완료했다는 뜻은 아니다. `full_backup_verified=false`,
`production_storage_restored=false`, `application_started=false`를 유지한다.

관련 선택 테스트 106개는 실패 없이 끝났고 Docker opt-in 테스트 3개는 건너뛰었다.
그와 별도로 위 실제 백업·MySQL/파일 복원·임시 Kubernetes PVC 복원을 수행했다.
새 테스트는 Infra CI의 기존 `test_*.py` 탐색에 포함된다. 이번 미커밋 변경의 전체 CI는
커밋·푸시 후 확인해야 하며 기존 배포 이미지의 CI 성공으로 대체하지 않는다.

## 전환 전 준비 기록 — 2026-10-09

공개 이미지 준비는 `2cab4881fa8b128687a35d0da409ac2c4ee08002` 기준으로 완료했다.
이후 개인 환경의 최신 암호화 백업과 **임시 Kubernetes PVC 복원·Pod 교체 검증**을 진행했다.
보존 PVC 인계·Secret 준비·Argo 등록·평가 서비스 활성화는 아직 완료하지 않았다.

이번 실제 복원에서 완료 평가 6건 중 2건이
[Git 공유 검토 사본](../../../docs/ops-local-review-copy.md#git에-공유하는-범위)임을 확인했다.
이 사본에는 원래 Prefect 이력이 포함되지 않는데 기존 검증기가 로컬 실행처럼 요구해 이전이
차단됐다. 비활성 공유 기록 계정·seed의 실행 식별자·명세·요약·모든 등록 파일의 해시가 일치하는
사본만 별도로 검증하도록 수정했다. 누락된 Prefect 실행을 사본으로 추정하거나 이력을 새로 만들지 않는다.

- 암호화 백업의 격리 MySQL 복원: 32개 테이블·232개 행, 원래 인증 해시를 사용한 DB 로그인과
  잘못된 비밀번호 거절 확인.
- 결과 파일·Ops 연결 6건 보존: **로컬 Prefect 완료 이력 4건 + 공유 검토 사본 2건**.
  공유 사본도 보고서뿐 아니라 seed에 등록된 추가 결과·답변 파일까지 검증한다.
- 새 임시 namespace·PVC에 실제 백업 복원, UID/GID 10001 읽기·쓰기, SQLite 무결성과
  Pod 교체 후 데이터 보존 확인. 임시 리소스 정리 완료, 모델 호출 0회.
- 기존 결과 서버를 현재 Kubernetes Ops와 같은 불변 이미지로 맞추고 토큰·읽기 전용 원본 볼륨을
  유지했다. 중지했던 Ops·Prefect와 bridge 연결을 복구했으며 평가 접수는 버전 10으로 재개했다.
- 기존 서비스가 재개됐으므로 이 백업은 **복원 검증 증거**다. 보존 PVC 인계 전에 다시 접수를
  닫고 writer를 중지한 상태에서 최신 백업과 원본 일치 검사를 수행해야 한다.

백업 SHA-256은 `fff811580ab425fede168ece7bd08bb266ce1be67a3a5dca1db2c864c5e27119`다.
백업과 복구 키는 저장소 밖에 보관한다. `full_backup_verified=false`,
`production_storage_restored=false`, `application_started=false` 범위는 유지한다.
Langfuse 이전·Core 로그인 복원·NetworkPolicy 집행·새 평가 실행까지 완료했다는 뜻은 아니다.

| 확인 대상 | 결과 | 남은 조건 |
| --- | --- | --- |
| 동일 SHA 필수 CI | GovBiz·Catalog·Ops·Infra·LLMOps 5개 workflow와 필수 작업 모두 성공 | 다른 SHA나 재실행 결과로 자동 승계하지 않음 |
| 기존 업무 이미지 4개 | 같은 SHA의 v2 receipt·Git 입력·공개 GHCR manifest 대조 완료 | 이번 발행 이미지를 개인 클러스터에 적용하지 않음 |
| 공개 평가 실행기 이미지 | 새 업로드·v3 receipt 생성과 공개 GHCR manifest 검증 완료 | 레이어 다운로드·실제 서비스 활성화는 별도 |
| 실행기 패키지 권한 | Public·정확한 개인 포크 연결·권한 상속 해제·해당 포크 Actions Write 확인 | PAT 발급·입력·Secret 등록 없음 |
| 개인 평가 namespace와 PVC 인계 | 최신 백업으로 임시 PVC 복원·Pod 교체 검증 성공, `govbiz-evaluation` 보존 인계는 미진행 | 검증 수정의 CI 확인·다시 중지한 원본의 최신 백업·보존 복원·Secret 준비·Argo 등록·동기화·활성화 필요 |

발행 증거는 다음 실행에서 확인했다. 모든 실행의 대상은 위 전체 SHA이며, 최종 대조 시에도
현재 main·필수 CI·발행 run/attempt·artifact가 유지되는지 확인했다.

- 필수 CI: [GovBiz](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37917810855),
  [Catalog](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37917810859),
  [Ops](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37917810857),
  [Infra](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37917810906),
  [LLMOps](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37917810965).
- [PAT 없는 빈 패키지 준비](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37939540259):
  `PUBLIC_METADATA_VERIFIED`, `upload=completed`. 생성 직후 실제 공개 범위가 Public이었으며,
  사용자 승인 후 권한 상속을 끄고 Actions Admin을 Write로 낮췄다.
- [실제 실행기 발행](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37939919551):
  `state=published`, `upload=confirmed`, `receiptWritten=true`, `imagesVerified=true`.
- [같은 SHA의 업무 이미지 발행](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37924582504):
  네 receipt와 `imagesVerified=true` 확인.

실행기 이미지는
`ghcr.io/ilil1/skn34-4th-1team-evaluation-runner@sha256:a6d69225b1bb8dfa203b78e922386b7194b68d5d1fb5305bc309ad33a08490c1`이다.
v3 receipt의 13개 Git 입력·publisher tree·input key를 실제 커밋과 대조했으며, 실행 명세 SHA-256은
`3a194a7e2a34e0530ebe08fe3da1686f552065b07cd6c4886f4a781b8e6fd7ff`다.
artifact ZIP의 출처·크기·SHA-256과 익명 GHCR manifest의 digest도 검증했다.
초기화·발행 보고서와 별개로 `clusterChanged=false`, `layersDownloaded=false` 범위는 유지한다.

다음 실제 작업은 **최신 소스·CI·발행 증거 재확인 → 기존 writer 중지와 최신 암호화 백업 →
보존 PVC 복원·Secret 준비 → 같은 SHA의 수동 Argo 계획·등록·동기화 → 활성화·무료 평가 검증**이다.
현재 main이 바뀌면 위 발행 기록만으로 새 SHA의 배포를 허용하지 않는다. 기존 Compose 데이터는
보존한다. 별도 범위인 Langfuse와 관련 DB·저장소의 실제 전환 결과는
[Langfuse 이전 기록](langfuse-kubernetes.md)에서 관리한다.

## 병합을 계속하면서 검증된 배포 대상을 고정하기

평가 이전 중 main의 문서 변경이 새 CI를 시작하고 이전 CI를 취소하면, 최신 main만 추적하는
계획은 실제 이전을 계속 미루게 된다. 이미 검증·발행된 동일 SHA를 선택하려면
`evaluation_release.py`, `evaluation_dormant_status.py`, `evaluation_storage_start.py`에
같은 `--publication <MSA 발행 run ID> <실행기 발행 run ID>`를 전달한다.

두 발행의 SHA가 같고 현재 개인 main의 조상이며 upstream에 병합됐는지 확인한다. upstream
조상 관계는 upstream 저장소에서 직접 조회하므로, 새 upstream HEAD가 개인 저장소에 아직
없는 경우에도 이미 병합된 배포 SHA를 확인할 수 있다. 선택한
SHA의 최신 필수 CI 실행·작업이 모두 성공해야 하고, 발행 run/attempt·receipt 출처·Git 입력·
공개 이미지 digest 검사도 유지한다. 실패한 최신 발행에서 자동으로 과거 성공으로 돌아가지
않으며, 두 run ID를 명시한 경우에만 과거 발행을 선택한다. 옵션을 생략하면 기존 최신 main
검사가 적용된다. 새 옵션은 이미지 발행 정책이나 원격 브랜치를 변경하지 않는다.

## Langfuse 복구와 이전 준비 점검 — 2026-10-10

기존 Compose의 PostgreSQL·Redis·MinIO와 Langfuse 웹·worker를 원래 컨테이너로 재개했다.
이미 실행 중인 ClickHouse는 유지했고 이미지·볼륨·자격 증명을 교체하지 않았다. 확인 시 여섯
컨테이너는 모두 실행 중이며 재시작 횟수는 0이었다. 네 저장소 컨테이너의 healthcheck도 통과했다.
기존 실행기의 키로 원래 Langfuse 프로젝트를 조회하고 인증 없는 요청의 거절을 확인했다.

이후 새 임시 namespace에 `deny-all`과 **실제 Kustomize 구성에서 렌더링한 runner NetworkPolicy**를
적용하고, UID/GID 10001의 작은 조회 Pod에서 같은 검사를 수행했다. 현재 Compose Langfuse의
단일 사설 IPv4 `/32:3000` 경로로 인증된 프로젝트 조회와 익명 요청 거절을 확인했다.
기존 Ops 불변 이미지를 재사용했으며 runner 프로세스·평가·모델 API·점수 기록은 실행하지 않았다.
조회 전후 Langfuse 컨테이너·이미지·주소·재시작 상태도 일치했고, 임시 namespace는 UID를
대조한 뒤 삭제와 삭제 완료를 확인했다. 정책 명세 SHA-256은
`58a7c4c2fc5e802a9675118084cf6a27ebad94ecb7d0da9c372ca1d50a4f8340`이다.
이 결과는 현재 주소에 대한 임시 Pod의 실제 연결 증거이며 평가 서비스 활성화·전체 CNI 재검증·
Langfuse의 Kubernetes 이전 완료를 뜻하지 않는다. 주소나 정책이 바뀌면 다시 확인해야 한다.

지난 백업에서 중지 후에야 발견했던 이미지 준비 문제도
[`ops_maintenance_plan.py --runtime-keys`](../../../docs/ops-upgrade-runbook.md#실제-중지-전에-대상과-복구-순서-확인하기)로
미리 확인할 수 있도록 보완했다. 호스트 Docker의 Ops API/sync 이미지와 원래 결과 서버의
image ID를 대조하고, 누락·불일치·조회 중 교체를 차단한다. 기본 계획에서는 이 추가 검사를
`NOT_CHECKED`로 명시한다. Secret 값·DB 인증·실제 암호화 백업 검증을 대신하지 않는다.

- 실제 환경에서도 API/sync·결과 서버의 image ID 일치를 확인했다.
- 업무 Deployment 네 개는 모두 1/1이고 기존 수동 Argo 상태는 `Synced/Healthy`다.
  접수는 버전 10으로 열려 있으며 미완료 평가·예약·스케줄은 0이다.
  접수가 열린 상태에서 이미지 검사만 수행했으므로 중지 계획 `PLANNED`를 보고하지 않는다.
- 변경한 계획 도구의 무료 단위 테스트 29개와 Ruff 검사·포맷 검사를 통과했다.
  이 로컬 변경의 전체 CI는 커밋·푸시 후 확인할 범위다.
- 관찰한 main `736fea0ee4419d865eeabb0174774f805469c37c`의
  [LLMOps 통합 CI](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37948866519)는 점검 당시 진행 중이었다.
  이미지 workflow의 성공 표시만으로 실제 업로드·receipt 검증을 완료했다고 판단하지 않는다.

`govbiz-evaluation`의 보존 PVC 인계·Secret 준비·Argo 등록·활성화는 여전히 남아 있다.
먼저 같은 SHA의 필수 CI와 실제 발행 증거, 현재 Ops와 새 실행기의 스키마·실행 명세·예산 토큰
연결을 확인한다. 이후 기존 writer 중지부터 최신 백업·보존 복원·수동 동기화·Ops 연결 전환과
실패 시 원상 복귀까지 한 작업 창에서 이어가야 한다. 중간에 기존 writer를 재개한 백업으로
보존 인계를 완료했다고 표시하지 않는다.

## 기존 평가 실행기 복구와 GitOps 연결 진단 — 2026-10-10

이전 준비를 계속하면서 기존 Compose 평가 실행기가 중지된 상태임을 확인했다. Ops의 자료·결과
저장소·Prefect 등록 진단은 통과해도 실행기 생존까지 확인하지 않는다는 차이가 실제로 드러났다.
`ops_runtime.py --check`가 GitOps 모드도 지원하도록 보완해, Argo 선언·실제 Ops Pod와 실행 중인
Compose 실행기를 함께 확인한다. [진단 범위와 실행 명령](ops-runtime.md#기존-실행-환경의-읽기-전용-점검)에
세부 조건을 설명한다. 활성화 도구의 `dev` 제한은 유지한다.

- 기존 실행기의 프로젝트·컨테이너·이미지·실행 명세, 유료 호출·스케줄 비활성화와 모델 키 부재를
  확인했다. 새 평가 namespace가 없고 미완료 평가·예약·스케줄도 0인 상태에서 원래 실행기만 재개했다.
  이미지·볼륨·인증값과 배포 설정은 변경하지 않았다.
- 재개 후 GitOps 연결 진단이 `PASS`다. Ops API·sync·실행기·결과 서버의 실행 명세는
  `3a194a7e2a34e0530ebe08fe3da1686f552065b07cd6c4886f4a781b8e6fd7ff`로 일치한다.
  실제 Ops DB 스키마, 평가 자료·결과 HTTP·Prefect 등록 검사를 통과했다. 새 평가 실행과
  Core 관리자 인증은 이번 읽기 전용 진단에 포함하지 않았다.
- Ops의 적용 migration은 `0028_daily_evaluation_schedules`까지 28개이며 현재 소스와 일치한다.
  추가 migration을 적용하거나 유료 평가·예산 설정을 활성화하지 않았다.
- 앞서 발행 증거를 검증한 `2cab488`의 공개 runner·Ops 이미지를 실제 다운로드했다.
  네트워크 차단·읽기 전용·UID/GID 10001의 임시 컨테이너에서 실행 명세를 확인하고,
  runner 실행 입력과 Ops 소스의 현재 checkout 일치를 검증했다. `layersDownloaded=true`는
  이 추가 검사 결과다. 이미지를 개인 Kubernetes 서비스에 적용한 결과는 아니다.
- 관련 무료 테스트 86개와 production 스크립트 Ruff 검사를 통과했다. Infra CI의 기존
  `test_ops_runtime` 실행 경로가 새 테스트도 포함하며 이번 변경의 전체 CI는 검증 대기다.

점검한 main은 `c506177b2fcfb22dae4d591021291ed5f2131607`이다. Catalog·Ops·Infra와
[GovBiz CI](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37951271961)는 성공했고,
[LLMOps CI](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37951272001)는 점검 당시 진행 중이었다.
기존 이미지의 실행 명세 일치를 새 main의 공개 발행 검증으로 간주하지 않는다.
보존 PVC·Secret·Argo 등록과 실제 평가 환경 전환은 여전히 위의 완료 조건을 충족한 뒤 수행해야 한다.

## 기존 연결의 실제 무료 평가 검증 — 2026-10-10

중지돼 있던 로컬 웹 서버와 Core·Ops loopback port-forward를 재개하고 기존 관리자 계정으로
무료 재생 평가를 실행했다. `Kubernetes Ops → Compose Prefect·실행기·결과 서버 → Ops sync →
인증된 보고서 조회` 경로를 검증했으며 Kubernetes 평가 환경으로 이전한 결과는 아니다.

- 복구 확인 실행 `bce92015-fba3-4ea3-ad4d-b135b0efa44d`가 완료됐고 DB의 실제 호출 횟수도 0이었다.
- 검증 도구의 일반 재생 경로가 호출 횟수를 0으로 고정 기록하던 부분을 수정했다. 모든 smoke 실행은
  완료 API 응답의 실제 정수 0을 확인해야 성공 보고서를 생성한다. 누락·불확실한 값은 실패한다.
- 수정 후 실행 `b0c21247-39bf-43dd-8d8e-4f1be973228b`도 사례 6개·모델 호출 0회로 완료됐다.
  관리자 로그인·CSRF, 중복 요청의 동일 Prefect flow, 상세 조회 없이 자동 상태 반영,
  보고서 HTTP 200과 Core 로그아웃 후 Ops 접근 거절을 확인했다.
- 무료 테스트 129개와 Ruff 검사를 통과했다. 첫 실행의 121개 성공 후, Windows 샌드박스의
  소켓 제한으로 실패한 loopback 테스트 8개만 통신 가능한 환경에서 재검증해 통과했다.
  기존 LLMOps CI가 이 테스트 파일과 실제 평가 smoke를 실행한다. 수정 코드의 최신 SHA 전체 CI는 별도다.

병합 후 main은 `efaadb30a3812b4088318b5c736fec114ee1b69d`다. 이전 main의 LLMOps CI는 취소됐고
새 main의 필수 CI가 진행 중이다. 실제 발행 가드 조회도 `ci_run_not_successful_or_untrusted:ci.yml`로
차단됐다. 이 상태에서 원본 writer를 중지하거나 보존 PVC·Argo 전환을 시작하지 않았다.
검증 보고서는 저장소 밖에 보관하며 위 두 실행으로 원본 데이터가 추가됐으므로 이전 백업을
최신 인계 백업으로 재사용하지 않는다.

## 실행기와 Prefect 서버의 배포 단위

자동 배포에서는 [평가 실행기](../applications/base/evaluation-runner/)를 업무 서비스와 함께 Kustomize로 관리합니다.
[Prefect 서버](platform-argo.md)는 전용 Helm Application에서 관리합니다. 두 PVC의 소유권은 기존 환경에 남습니다.
복원과 격리 검증에서는 기존 볼륨의 이름을 지정하고 실행 전 SQLite 이력을 확인합니다.

### 초기 설치와 저장소 계약

신규 EKS 설치는 공식 Prefect Helm 차트를 사용한다. 복원 시에는 기존 SQLite PVC를 지정해야 하므로
[기존 PVC용 Helm 설정](../official-charts/prefect/local/existing-pvc.yaml)과 [평가 실행기 Overlay](../applications/overlays/local/evaluation-runner/)를 사용한다.
공식 Prefect 차트의 자동 볼륨 생성을 끄고 `extraVolumes`로 지정한 PVC를 마운트한다.
`sqlite.enabled: false`는 차트가 SQLite 볼륨을 만들지 않도록 한다. 실제 DB는 `externalDatabase.connectionString`에 지정한 `/data/prefect.db`다.
배포 계획에서 확인한 PVC 이름이 예시 이름 `restored-prefect`보다 우선한다. 이름이 비슷한 PVC가 여러 개라면 기존 Pod의 볼륨 연결과 PVC UID를 확인한다.
[초기화 컨테이너](../official-charts/prefect/local/existing-pvc.yaml)는 파일이 없거나 무결성 검증에 실패하면 서버를 시작하지 않는다.

[Argo CD Multiple Sources](https://argo-cd.readthedocs.io/en/stable/user-guide/multiple_sources/)로 Prefect Application 하나에 두 소스를 등록한다.

1. 공식 Helm 저장소에서 [잠금 파일](../official-charts/prefect/chart.lock.yaml)에 지정한 `prefect-server` 차트 버전을 읽는다. Helm의 `valueFiles`에 [local/values.yaml](../official-charts/prefect/local/values.yaml), [local/existing-pvc.yaml](../official-charts/prefect/local/existing-pvc.yaml) 순서로 지정한다. 기존 PVC 연결은 두 번째 파일이 담당한다. 새 환경에 `prefect-sqlite` PVC를 생성하는 신규 설치는 첫 번째 파일만 사용한다.
2. 배포 대상 Git 커밋에 `ref: values`를 부여하고 `path`를 `infrastructure/gitops/official-charts/prefect/local`로 설정한다. `directory.include: networkpolicy.yaml`로 [통신 정책](../official-charts/prefect/local/networkpolicy.yaml)만 적용한다. Argo CD가 생성한 Deployment와 Service는 Git에 저장하지 않는다.

[로컬 검증 도구](../scripts/local/prefect_chart.py)는 동일한 차트와 설정을 오프라인으로 렌더링한다. 기존 SQLite 연결과 초기화 검사는 유지된다. 신규 Pod의 컨테이너 이름은 `prefect-server`이고 Service는 TCP 4200을 사용한다.

기존 수동 Deployment와 공식 차트는 변경할 수 없는 Pod 선택자가 다르다. 기존 리소스가 있으면 동기화를 중단한다. 기존 Application을 자동 채택하거나 Deployment와 PVC를 삭제하지 않는다. 이미 설치된 환경은 기존 Git 커밋에 유지되며 별도 전환이 필요하다. 동일한 PVC에 두 서버를 동시에 실행하지 않는다.

각 Application은 같은 소스 SHA에서 두 구성을 읽고 환경별 패치와 복제 수를 적용한다.
두 구성 요소를 함께 복구할 때는 기존 PVC가 서로 다른지, 스케줄링과 유료 평가 설정이 일치하는지 검증한다.
별도 평가 계획은 두 Deployment를 모두 0개로 준비한다. [로컬 통합 배포](../applications/overlays/local/kustomization.yaml)는 동일한 실행기 Overlay의 복제 수만 1개로 변경하며 Prefect 서버와 SQLite 저장소는 포함하지 않는다. 두 배포 방식으로 같은 실행기를 동시에 관리하지 않는다.
검증용 namespace는 `govbiz-evaluation-<이름>`으로 구분한다. 기존 업무 namespace에 설치하지 않는다.

| 릴리스 | 배포 리소스 | 저장소 | 역할 |
| --- | --- | --- | --- |
| `prefect` | Deployment·ClusterIP Service·NetworkPolicy | 별도 복원한 Prefect PVC | 기존 SQLite 이력과 수동 평가 API |
| `evaluation-runner` | Deployment·NetworkPolicy | 복원한 결과 PVC, 읽기/쓰기 | 기존 `llm-evaluation-pipelines/serve.py`의 단일 실행기 |

Base는 PVC·PV·Secret·namespace·migration Job을 생성하거나 삭제하지 않는다. 기존 Compose named
volume을 Pod에 직접 연결하지 않으며 hostPath도 사용하지 않는다. 별도 PVC를 준비하고 복원·검증한
뒤 claim 이름을 지정한다. Application 삭제가 원본 데이터 삭제로 이어지지 않도록 소유권을 분리한 것이다.
실제 PV의 reclaim policy와 StorageClass도 별도로 확인해야 한다.

초기 전환은 SQLite와 결과 파일 형식을 유지한다. DB 엔진 변경과 서비스 버전 업그레이드는 이번
이전과 함께 수행하지 않는다. `prefect`는 현재 Compose와 같은 3.8.6 이미지 digest를 사용하며,
시작 전 SQLite 무결성·참조·migration 이력과 필수 테이블을 확인한다. 미완료 실행·활성 스케줄의
정리는 이전 직전 별도로 검사한다. 정상 운영 중 실행 중인 평가가 있다는 이유로 서버 재시작을
막지 않는다.
초기 이전 당시에는 기존 이력 조회와 무료 수동 평가를 위해 백그라운드 서비스와 자동 예약을 껐다.
현재는 웹훅 자동화를 실행하며 [검증 도구](../scripts/validation/check_evaluation.py)의 `--in-cluster` 옵션으로
Prefect 자동 스케줄러와 유료 평가를 함께 켠다. 자동 migration·기본 block 일괄 등록·UI는 계속 끈다.

`evaluation-runner`가 작업 파일용 PVC를 사용한다. Prefect의 SQLite PVC와 분리한다.
최종 결과와 실행 기록은 Ops MySQL에서 조회한다. 이전 파일만 있는 실행은
[결과 이관 절차](../../../backend/ops-service/README.md#기존-평가-결과-db-이관)를 먼저 확인한다.

모든 릴리스는 `replicas: 0`으로 준비하고 활성화 시에도 최대 1개·`Recreate`만 허용한다.
이는 각 Deployment의 중복 기동을 줄일 뿐 Compose 실행기와의 동시 실행을 막아주지는 않는다.
실제 전환 전에 기존 실행기를 중지하고 미완료 평가·예산 예약·스케줄을 비워야 한다.
강제 삭제 뒤 예전 프로세스가 남지 않았는지도 확인한다.

컨테이너는 UID/GID 10001, 읽기 전용 rootfs, API token 미마운트, 최소 권한으로 실행한다.
`fsGroup`은 복원한 PVC에만 적용한다. 원본 볼륨의 소유권을 직접 바꾸지 않는다.
Prefect용과 실행기용 writable 임시 경로는 용량을 제한한 emptyDir로 분리한다.

## 이미지·연결·비밀

실제 후보의 이미지는 `image@sha256:...`로 고정한다. Prefect가 실행을 예약하고
평가 실행기는 Ops가 고정한 자료 버전으로 평가한다.
Ops·runner의 실행 명세 일치와 각 이미지의 CI·발행 증거는 실제 전환 전에 별도로 검증해야 한다.
digest 문법 검사만으로 이미지를 신뢰하지 않는다. 실행기는 별도 `evaluation-images.yml`에서 발행하고,
아래의 계획 도구가 기존 네 서비스 발행과 같은 SHA인지 확인한다. 실제 원격 발행 성공은 별도 확인한다.
실행기 패키지가 아직 없으면 [PAT 없는 수동 초기화](../../../docs/public-ghcr-transition.md#pat-없이-평가-실행기-패키지-최초-준비)로
빈 패키지만 준비한다. 초기화 결과는 실제 실행기 발행·receipt·배포 증거가 아니다.

| 위치 | 주입 항목 |
| --- | --- |
| `govbiz-evaluation/llmops-runner` Secret | `LLMOPS_BUDGET_TOKEN`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` |
| Kubernetes Ops의 기존 Secret | 기존 예산 토큰 유지 |

무료 검증·복원 프로필에는 OpenAI 키를 주입하지 않는다. 운영 프로필의 실행기는 별도
`govbiz-evaluation/llmops-openai` Secret의 `OPENAI_API_KEY`를 사용한다. Langfuse 연결·점수
기록은 유지하므로 접근 가능한 Langfuse URL과 기존 키가 필요하다. Langfuse 자체의 Kubernetes
이전은 별도 단계다. namespace나 ClusterIP만으로 네트워크 접근이 격리됐다고 간주하지 않는다.
실제 배포 전 CNI의 NetworkPolicy 집행·Prefect API 접근 제한을 검증한다.

두 릴리스는 component별 ingress·egress NetworkPolicy를 함께 렌더링한다. Prefect의 TCP 4200은 같은
평가 namespace의 `evaluation-runner`와 `govbiz-msa`의 `ops-service` Pod만 허용한다. 실행기로 들어오는 Pod 트래픽은 모두 차단한다.
Ops API와 sync는 같은 Pod이므로 같은 허용 규칙을 사용한다. namespaceSelector와 podSelector는
하나의 peer에서 동시에 만족해야 하며, 다른 namespace에서 같은 Pod label을 붙여도 허용하지 않는다.
정책은 Argo sync wave -1로 Deployment보다 먼저 생성한다. 이미지·소스 계획 검증에서도 정책 누락,
포트·peer 확대, 잘못된 selector와 적용 순서를 거부한다.

Prefect는 상태 변경 알림을 전달하기 위해 CoreDNS와 `govbiz-msa/ops-service`의 TCP 8000만 호출할 수 있다.
Prefect의 이벤트 처리와 자동화 서비스는 두 프로필에서 모두 실행한다. 자동 예약은 운영 프로필에서 켜며 지연 실행 검사는 계속 끈다.
실행기와 in-cluster Ops에서 `LLMOPS_EXECUTION_WEBHOOK_ENABLED=true`를 사용한다. 업데이트 후
`govbiz-evaluation-status` 자동화와 Ops의 실행 이력을 확인한다.
실행기는 아래 목적지와 포트만 허용한다.
허용된 inbound 연결에 대한 응답은 별도의 outbound 허용 규칙을 추가하지 않는다.

| 실행기 egress 목적지 | 허용 포트 | 대상 제한 |
| --- | --- | --- |
| CoreDNS | UDP·TCP 53 | `kube-system` namespace의 `k8s-app=kube-dns` Pod |
| Prefect | TCP 4200 | 같은 평가 namespace의 `app.kubernetes.io/name=prefect` Pod |
| Ops API | TCP 8000 | `govbiz-msa` namespace의 `app.kubernetes.io/name=ops-service` Pod |
| Langfuse | TCP 3000 | 아래 URL에서 결정한 단일 목적지 |
| OpenAI API | TCP 443 | 운영 프로필에서 배포 시 확인한 `api.openai.com`의 공인 IPv4 주소별 `/32` |

Ops URL은 `http://ops-service.govbiz-msa.svc.cluster.local:8000`으로 고정한다. Langfuse URL은
`http://<RFC1918 사설 IPv4>:3000` 또는
`http://langfuse-web.govbiz-observability.svc.cluster.local:3000`만 허용한다. Compose 주소는 정확한
`/32` 한 개만 허용하고, Kubernetes 주소는 `govbiz-observability` namespace와
`app.kubernetes.io/name=langfuse-web` Pod selector를 함께 사용한다. 공개 IP·loopback·link-local·
임의 DNS 이름·다른 포트·인증정보·경로·IPv6는 Kustomize 렌더링 전 Python 검사에서 거절한다.
Kubernetes URL 허용은 Langfuse의 실제 이전 완료를 의미하지 않는다. Compose 컨테이너 주소가
바뀌면 현재 주소·인증을 다시 검증해 계획을 갱신하며, 이를 피하려고 서브넷 전체를 허용하지 않는다.

복원 때 만든 namespace 전체의 `deny-all`은 유지한다. NetworkPolicy의 허용은 합산되므로
Base의 명시적인 ingress·egress 규칙만 추가하면 필요한 통신을 열 수 있다
([NetworkPolicy의 격리와 허용 규칙](https://kubernetes.io/docs/concepts/services-networking/network-policies/#the-two-sorts-of-pod-isolation)).
다른 정책이 추가한 허용·hostNetwork·노드 접근까지 통제했다고 보고하지 않는다. DNS 이름별 필터나
HTTP 경로별 제한도 아니다. 기존 개인 환경에 바로 적용하지 않고 검증된 SHA의 수동 Argo 동기화에 포함한다.

Ops는 `http://prefect.govbiz-evaluation.svc.cluster.local:4200/api`로 평가를 요청한다.
평가 실행기는 Prefect에서 실행 요청을 확인하고 Ops에 예산 승인과 중간 기록·최종 결과 저장을 요청한다.
Ops가 MySQL에 결과를 저장한다. 실행기는 문항별 점수를 Langfuse에 등록한다.

## 로컬 평가 설정과 실행 전 확인

로컬 검증 도구는 두 YAML 파일에서 이미지·노드·PVC와 실행 조건을 읽어 Prefect 차트 렌더링 결과와 실행기 Overlay에 적용한다. 이 디렉터리는 배포 도구의 입력이며 직접 `kubectl apply`하지 않는다. EKS는 [실행기 Overlay](../applications/overlays/eks/)와 [공식 Prefect 차트의 values](../official-charts/prefect/eks/)를 사용한다.

유료 평가와 정기 실행을 준비할 때는 확인된 설정을 별도 디렉터리로 출력한다. 실행기만 `llmops-openai` Secret을 사용한다. 아래 명령은 클러스터나 원본 파일을 변경하지 않으며 모델을 호출하지 않는다. DNS 조회가 필요하다.

```bash
python3 infrastructure/gitops/scripts/validation/check_evaluation.py \
  --values-dir "${GOVBIZ_EVALUATION_VALUES:?평가 설정 디렉터리}" \
  --in-cluster "${GOVBIZ_LIVE_VALUES:?새 출력 디렉터리}"
```

도구는 기존 이미지·PVC·노드·복제 수를 유지하고 내부 서비스 주소와 평가 설정을 적용한다. 실행기 외부 통신 정책에 `api.openai.com`의 공인 IPv4 주소별 TCP 443을 추가한다. DNS 결과가 바뀌면 설정을 다시 생성한다.

## 오프라인 준비와 검증

처음 한 번 Prefect 차트 렌더링 결과와 실행기 Overlay에서 개인용 입력 파일을 생성한다. 기존 디렉터리는 덮어쓰지 않는다.

```bash
python3 -B infrastructure/gitops/scripts/validation/check_evaluation.py \
  --init-values --values-dir infrastructure/gitops/.local/evaluation
```

생성한 `prefect.yaml`과 `evaluation-runner.yaml`에 배치 노드와 기존 PVC 이름을 확인해 입력한다. 실행기에는 검증된 이미지 digest를 포함한 경로와 Langfuse 주소를 지정한다. Secret 값은 넣지 않는다. 별도 배포 계획은 개인 파일을 읽지 않고 지정한 커밋의 공식 차트와 Overlay, 검증한 실행 인자를 사용한다.

```bash
# kubectl 1.36, 기존 GitOps Python 환경. 클러스터 조회·파일 복원·배포 없음.
python3 -B infrastructure/gitops/scripts/validation/check_evaluation.py \
  --values-dir infrastructure/gitops/.local/evaluation

# 실제 Kustomize 렌더링과 임시 SQLite 대역 검증. 유료 API·Docker 사용 없음.
cd infrastructure/gitops
PYTHONPATH=../..:tests python3 -B -m unittest test_evaluation_chart
```

검사기는 두 릴리스의 PVC가 분리됐는지, 실행기만 단독으로 활성화되지 않았는지 검사한 뒤 kubectl kustomize으로 렌더링한다. 성공은 `RENDERED_NOT_APPLIED`이며
PVC 존재·복원 성공·실행기 생존·DNS·이미지 실행 명세·클러스터 자원 여유를 증명하지 않는다.
`allowLocalImages: true`에서는 격리 CI 클러스터의 실행기에
미리 적재한 `govbiz/name:tag`를 사용한다. Prefect는 복원 helper가 사용한 원본 `image@sha256`
참조를 유지하며 로컬 별칭을 허용하지 않는다. 모든 컨테이너의 pull policy는 `Never`다.
실제 공개 이미지 검증의 대체 경로가 아니다.

Infra CI의 기존 `test_*.py` 검색에 Base·PVC 복원 단위 테스트가 포함된다. 이 검사는 오프라인 검증이다.
LLMOps CI에는 아래의 실제 PVC 복원 smoke와 별도 평가 런타임 통합 검증이 연결됐다.
두 평가 구성 요소의 기동·평가 성공은 최신 SHA의 해당 CI 결과로 확인한다.

## 공개 발행 검증과 수동 Argo 계획

[`evaluation_release.py`](../scripts/release/evaluation_release.py)는 개인 포크 기본 브랜치의 검증된 발행을
읽어 **평가 namespace 전용** AppProject와 두 Application을 JSON 보고서에 만든다.
기존 네 업무 Application·프로젝트는 변경하지 않는다. 수동 노드·PVC 입력의 계획 모드는 원격 Git
읽기와 익명 GHCR manifest 조회만 수행하며 Docker·kubectl은 호출하지 않는다. 복원 보고서 모드는
클러스터 상태도 조회한다. 소스 커밋이 로컬에 없으면 `git fetch`로 객체만 가져온다.

```bash
# 저장소 루트, 기존 GitOps Python 환경 + 인증된 gh + kubectl 1.36.
# 실제 계획에 사용할 노드·복원 PVC 이름과 접근 가능한 Langfuse origin으로 바꾼다.
# namespace/PVC/Secret은 별도 인계 대상이며 이 명령이 만들거나 검사하지 않는다.
python3 -B infrastructure/gitops/scripts/release/evaluation_release.py \
  --node <대상-노드> \
  --prefect-claim <복원된-Prefect-PVC> \
  --results-claim <복원된-결과-PVC> \
  --langfuse-url http://<검증한-Langfuse-사설-IPv4>:3000
```

`--ops-api-url`의 기본값은 `http://ops-service.govbiz-msa.svc.cluster.local:8000`이다.
두 URL은 비밀번호·토큰·경로 없는 HTTP(S) origin이어야 한다. Secret 값은 인자로 받지 않는다.
업무 API 주소나 기존 Ops의 Prefect 연결을 변경하지 않는다.

검증 흐름은 `현재 소스·필수 CI → 네 업무 이미지 receipt → 실행기 v3 receipt → Git 입력·실행 명세
대조 → 공개 GHCR manifest 확인 → 같은 소스 Base 렌더링 → 두 발행 기록·CI 재확인`이다.

- 실행기 artifact의 workflow·저장소·브랜치·run·만료·ZIP 크기·SHA-256을 확인한다. 미지 artifact,
  중복 receipt, 잘린 목록, 경로가 다른 ZIP 멤버를 거절한다. 최신 발행이 실패·진행 중이면 과거 성공으로
  대체하지 않으며, 성공한 gate-only 실행의 진단 보고서를 이미지 receipt로 사용하지 않는다.
- v3의 13개 입력 Git 객체, publisher tree, input key, 실행 명세의 원본 바이트 SHA-256을 실제 커밋과
  대조한다. Ops와 runner는 같은 소스 SHA여야 하며 public receipt만 허용한다.
- Base·기본 values는 검증한 커밋에서 임시 디렉터리로 읽는다. 로컬 작업 파일이나 임의 이미지 입력을
  사용하지 않는다. Prefect는 해당 소스의 고정 digest를 유지한다.
- `govbiz-evaluation` AppProject는 해당 포크와 namespace, Deployment·Service·NetworkPolicy만 허용한다.
  PV·PVC·Secret·namespace·Job을 소유하지 않는다. 두 Application은 전체 SHA·digest로 고정하며,
  자동 sync·prune·selfHeal은 false, retry는 0이다. 자동 namespace 생성과 삭제 finalizer도 넣지 않는다.
- 모든 replica는 0이고 유료 호출·스케줄은 비활성화한다. 별도의 배포 브랜치·PR·자동 적용은 없다.

성공은 `schema=evaluation-gitops-plan-v1`, `status=PLANNED`다. `resources`에 Argo 리소스,
`renderedSha256`에 각 렌더 결과의 해시, 발행 run·attempt와 artifact 해시·실행 명세 해시를 남긴다.
이는 서명된 승인이나 운영 인계 증거가 아니다. 조회 중 발행·CI·소스가 바뀌면 계획을 반환하지 않는다.
실패 시 `status=BLOCKED`, 고정 `reason`과 오류 종류만 출력하며 URL·registry 오류 원문은 노출하지 않는다.

`publicGHCRManifestsVerified=true`는 GHCR의 immutable manifest 조회 성공만 뜻한다. 레이어 다운로드,
외부 Prefect registry 검증, PVC 복원·존재, Secret 설치, 네트워크 접근, 실제 실행은 기본 계획에서 검사하지 않는다.
`layersDownloaded`, `prefectRegistryVerified`, `storageRestored`, `runtimeVerified`,
`deploymentAuthorized`는 모두 false다. 실행기가 아직 발행되지 않았거나 현재 소스 CI가 미완료이면
이 계획도 차단된다. 실제 전환 전에 보존할 PVC·비밀·네트워크와 기존 writer 중지·인계 절차를 완료한다.

로컬 무료 검증은 `infrastructure/gitops/scripts`에서
`python3 -B -m unittest test_evaluation_release test_evaluation_chart`로 실행한다.
실제 임시 Git 저장소와 Kustomize를 사용하며 GitHub·registry 응답만 대역 처리한다.
Infra CI의 기존 `test_*.py` 검색이 새 검증을 포함한다. 실제 클러스터 이전 성공의 대체 증거는 아니다.

## 평가 Argo Application 상태 조회

기존 `fork_cluster.py status --json --state-dir <개인-state>`의 `argocd.evaluation`에서
평가용 두 Application을 별도로 확인한다. 기존 업무 서비스의 `argocd.applications` 범위와
상태 명령의 종료 코드 기준은 유지한다. 클러스터 소유권 확인 후 기존 Application 목록 조회를
재사용하며 추가 배포·Secret 조회·워크로드 변경을 수행하지 않는다.

- `NOT_INSTALLED`: 예상한 두 Application이 모두 없다. 각 항목에 `APPLICATION_MISSING`을 표시한다.
- `ATTENTION`: 일부 누락, 저장소·프로젝트·목적지·Base·릴리스 불일치, 자동 동기화 설정,
  고정되지 않은 SHA, 소스와 동기화 SHA의 차이, 구성요소 간 SHA 불일치, 비정상 상태·진행 중 작업 등이 있다.
- `OBSERVED`: 두 Application의 선언과 Argo의 보고 상태에서 위 문제가 관찰되지 않았다.
  replica 0인 준비 단계도 이 상태가 될 수 있으므로 실행 성공이나 이전 완료를 뜻하지 않는다.

예상한 Application 이름이 다른 namespace나 클러스터를 가리켜도 누락시키지 않고 불일치로 표시한다.
복원 설정·환경변수·상태 오류 메시지 원문은 출력하지 않는다. `runtime_verified`,
`storage_verified`, `publication_verified`, `deployment_authorized`는 모두 false다.
실제 Pod·PVC·통신·평가 성공, 현재 CI·이미지 발행 및 AppProject 권한은 별도 검증 대상이다.
기존 배포·개발 모드 전환의 Application 소유권 제한을 이 조회 결과로 해제하지 않는다.

## 새 PVC에서 복원·Pod 교체 검증

[`evaluation_pvc_restore.py`](../../backup/scripts/evaluation_pvc_restore.py)는 기존 암호화 통합 백업을
메모리에서 인증·복호화하고, 격리 MySQL에서 완료된 Ops 실행과 보고서의 연결을 확인한다.
공유 검토 사본은 저장소 seed와 비활성 기록 계정·실행 정보·모든 등록 파일을 대조하며 Prefect
이력 보존 건수에 포함하지 않는다. `matched_completed_evaluations`는 전체 결과 연결,
`matched_prefect_executions`는 로컬 실행 이력, `shared_review_copies_verified`는 확인한 사본 수다.
인증할 수 없는 사본·변조·로컬 실행 이력 누락은 계속 실패한다. 복원 검증은 사람의 검토를
새로 승인하거나 사본을 현 환경에서 실행한 것으로 바꾸지 않는다.
그 MySQL을 제거한 뒤 **새 임시 namespace와 두 PVC**에 Prefect·결과 파일만 전달한다.
SQL dump·복구 키를 Kubernetes Secret, ConfigMap, Pod 명세 또는 명령행 인자로 전달하지 않는다.
복원 파일과 검사 입력은 `kubectl exec`의 표준 입력을 사용한다.

실행은 WSL/Linux와 초기화된 개인 kind 상태를 요구한다. 기존 `dev`·`gitops` 상태 모두 소유권을
검사하며 업무 Deployment·Argo Application·접수 상태·원본 볼륨은 변경하지 않는다.
대상은 현재 저장소의 단일 노드 kind 환경으로 한정한다. 기준 `standard` StorageClass의 provisioner가
`rancher.io/local-path`, binding이 `WaitForFirstConsumer`, 회수 정책이 `Delete`여야 한다.
같은 provisioner·binding·회수 정책의 **전용 임시 StorageClass**를 새로 만들어 사용한다. 공유 class에
남아 있는 기존 Available PV가 새 PVC에 연결되어 삭제되는 일을 피하기 위한 제한이다.
이 `Delete` 정책은 **검사 후 버릴 복사본 전용**이며 운영 이전 PVC의 보존 정책이 아니다.
[StorageClass 동작](https://kubernetes.io/docs/concepts/storage/storage-classes/)에 맞춰
`nodeName` 대신 `nodeSelector`로 배치한다.

```bash
# 실제 임시 PVC를 생성·복원·삭제한다. 기존 서비스를 중지하거나 재개하지 않는다.
# 입력은 기존 ops_state_snapshot.py backup으로 만든 private 통합 백업과 키다.
python3 -B infrastructure/backup/scripts/evaluation_pvc_restore.py \
  --state-dir infrastructure/gitops/.local/fork \
  --archive /private-backups/ops-state.enc \
  --key-file /private-backups/ops-state.key
```

`--state-dir`은 실제 초기화된 상태 디렉터리로 지정한다. 키·백업 파일은 기존 private 권한 검사와
크기 제한을 그대로 따른다. 기존 백업을 읽을 뿐 새 백업을 만들거나 최신성·전체 복구를 증명하지 않는다.
Docker의 격리 MySQL과 Kubernetes의 복원 helper가 순차 실행되므로 실행 전 자원 여유도 확인한다.

검증 순서는 다음과 같다.

1. 새 namespace·전용 StorageClass를 `create`하고 UID·소유 라벨을 기록한다. 기존 자원은 채택하지 않는다.
2. 새 PVC 두 개의 Bound 상태와 각 PV의 claim UID·provisioner·회수 정책을 확인한다.
3. 빈 PVC에만 복원하고 원본 파일 바이트·권한·소유자·시각을 대조한다. Prefect WAL·무결성·완료 이력과
   보고서 해시도 확인하며 활성 스케줄·미완료 실행이 남으면 실패한다.
4. **복사본만** UID/GID `10001`, 디렉터리 `0750`, 파일 `0640`으로 바꾼다. 원본 권한 보존 검증과
   새 런타임에 맞춘 권한 변경을 구분한다. 이 작업의 root helper에만 CHOWN·DAC_OVERRIDE·FOWNER를 주며
   일반 런타임 Base의 권한은 확대하지 않는다. SQLite 검사 연결은 권한 변경 전에 명시적으로 닫는다.
5. 복원 Pod가 종료·삭제된 뒤 새 비루트 Pod에서 전체 파일·메타데이터, SQLite 논리 내용, 완료 실행,
   보고서 해시와 쓰기 권한을 확인한다. API·실행기·스케줄러는 시작하지 않는다.
6. 소유 namespace와 새 PVC를 정리하고 연결됐던 PV의 삭제와 임시 StorageClass 삭제까지 확인한다.
   정리 실패도 성공으로 처리하지 않는다. 중단·응답 유실 시
   `kubectl get ns,storageclass -l ai.govbiz.evaluation-restore`로 남은 검사 자원을 확인한다.
   UID나 소유 라벨이 달라지면 자동 삭제하지 않는다.

성공 보고서는 `scope=disposable_kubernetes_evaluation_pvc`, `production_storage_restored=false`,
`application_started=false`를 명시한다. 이 명령은 **복원 연습**이며 운영에 연결할 PVC를 남기지 않는다.
NetworkPolicy는 추가하지만 기본 kind CNI에서 실제 집행됐다고 보고하지 않는다.

### 개인 암호화 백업의 실제 PVC 복원 검증 — 2026-10-09

`skn-375`의 `7a41bfd`에서 기존 개인 클러스터에 위 복원 연습을 실행해 `VERIFIED`를 확인했다.
입력은 2026-10-07 Argo 인계 직전에 생성한 Ops 통합 암호화 백업이며, 이번 이전을 위한 최신
백업으로 취급하지 않는다. 백업 SHA-256은
`5c900f91647ee40693af78d0c11976b429ea96bcb2f4b3d4de43a53ffe9b545b`다.
백업·복호화 키·복원 데이터는 Git에 추가하지 않았다.

| 확인 대상 | 결과 |
| --- | --- |
| 격리 MySQL에서 복원한 Ops DB와 결과·Prefect 연결 | 완료 평가 3건 대조, `cross_store_business_links_verified=true` |
| 새 PVC의 SQLite 무결성 | `sqlite_integrity=true` |
| 복원 Pod 삭제 후 새 비루트 Pod에서 데이터 확인 | `pod_replacement_preserved_data=true` |
| 실행 사용자 권한 | UID/GID 10001, `runtime_writable=true` |
| 임시 자원 정리 | `cleanup_complete=true`, namespace·StorageClass 잔여 0개 확인 |
| 기존 업무 서비스 | Deployment 4개 모두 1/1, Argo Application 4개 모두 `Synced/Healthy` |
| 유료 모델 호출·API/실행기 기동·기존 서비스 변경 | 모두 수행하지 않음 |

로컬 검증 보고서는 Git 제외 경로의
`work/evaluation-cutover-preflight-20261009/pvc-rehearsal.json`과
`pvc-rehearsal-postcheck.json`에 보관했다. `govbiz-evaluation` namespace는 아직 없으며,
이 검증은 이전용 PVC 보존·백업 최신성·Secret 준비·실제 평가 실행 완료를 의미하지 않는다.
실제 인계는 같은 SHA의 필수 CI와 공개 이미지 발행을 확인한 뒤 원본 writer를 중지하고 새 백업으로
`--retain-for-migration`을 실행해야 한다.

## 이전용 복원 데이터 보존

같은 명령에 `--retain-for-migration`을 명시하면 새 `govbiz-evaluation` namespace에
`prefect`·`results` PVC를 복원하고 검증 후 보존한다. 기존 namespace가 있으면 재사용·덮어쓰기 없이
실패하므로, 실행 전 이전 대상과 백업을 확정한다. 기존 서비스를 중지하거나 Ops 주소를 바꾸지 않는다.

```bash
python3 -B infrastructure/backup/scripts/evaluation_pvc_restore.py \
  --state-dir infrastructure/gitops/.local/fork \
  --archive /private-backups/ops-state.enc \
  --key-file /private-backups/ops-state.key \
  --retain-for-migration > /private-backups/evaluation-retained.json
```

- 전용 임의 이름의 StorageClass를 만들고 처음부터 `Retain`을 사용한다. 다른 Available PV를
  채택하지 않으며 각 PVC UID·PV UID·claimRef·provisioner·보존 정책을 복원 전후에 확인한다.
- 보존 복원 전후에 암호화 백업과 **현재 중지된 원본**을 대조한다. 기존 DB 백업과 같은 유지보수
  상태·Ops/Argo 소유권·Compose writer 식별자가 유지되어야 한다. MySQL 전체 dump와 테이블 건수,
  미완료 평가·열린 예산 예약·활성 스케줄 부재, 두 원본 볼륨의 파일 내용·메타데이터를 확인한다.
  백업에 runtime key가 포함됐으면 현재 키·Secret 식별도 다시 대조한다. 이전에 서비스를 재개한
  백업이나 데이터가 바뀐 백업은 보존 복원에 사용하지 않는다. 옵션 없는 격리 복원 연습은 과거 백업도 허용한다.
- 기본 복원 연습과 같은 DB 연결 증거·WAL·보고서·파일 권한·비루트 Pod 교체 검증을 수행한다.
  검증 후 helper Pod만 제거하고 namespace·PVC·PV·StorageClass·격리 정책을 남긴다.
- 실패해도 데이터 자원을 자동 삭제하지 않는다. 소유권을 확인할 수 있는 helper만 정리하며,
  정리 실패도 오류다. CLI 오류 원문에 백업 내용·SQL·개인 파일 경로를 출력하지 않는다.
- 성공은 `RESTORED_NOT_ACTIVATED`다. 백업 해시와 namespace·StorageClass·PVC·PV의 식별 정보를
  반환하며 CLI 보존 모드의 `archive_freshness_verified=true`, `source_quiescence_verified=true`는
  `source_verification_scope=before_and_after_retained_restore` 관찰 범위에만 해당한다. 마지막 원본
  대조 후에도 대상 클러스터·보존 PVC·helper 제거 상태를 확인한다. 검사 실패 시 성공 보고서를
  출력하지 않으며, 이미 만들어진 PVC는 조사·복구를 위해 보존한다. 원본을 자동 중지·재개하지 않는다.
  반환 후 다른 프로세스가 데이터를 바꾸지 못하도록 잠그는 기능이나 실제 서비스 전환 검증은 아니다.
  이 결과만으로 Argo를 활성화하거나 접수를 재개하지 않는다.

실제 전환에는 접수·스케줄·writer 중지 후 최신 백업 확보, 검증된 같은 소스 이미지와 Secret 준비,
네트워크 접근 정책 구성, Ops 연결 변경·업무 검증이 별도로 필요하다. 실패하거나 오래된 복원본이
남아 있으면 UID·백업 해시와 보존할 데이터를 확인해 수동 정리한 뒤 새로 실행한다. 자동 삭제나
`Delete` 정책 전환을 복구 절차로 사용하지 않는다.
[`Retain` 정책](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#retain)은 PVC 삭제 시
볼륨을 수동 회수 대상으로 남기는 정책이며 백업이나 kind 노드 삭제에 대한 보호가 아니다.

LLMOps CI는 별도 kind 클러스터에서 [`smoke_evaluation_pvc.py`](../scripts/smoke/smoke_evaluation_pvc.py)를
필수 실행한다. 합성 완료 이력·보고서·checkpoint 전 WAL을 사용하며 실제 UID/GID `10001`의 Pod 교체를
확인한다. 보존 모드 반환 후 PVC·PV 식별과 `Retain` 유지, helper 제거, 재실행 거절도 검사한 뒤
합성 데이터 전용 클러스터 전체를 정리한다. 결과는 `evaluation-pvc.json` artifact로 남긴다. 이것은 실제 개인 백업의
복원 성공이나 무료 평가 실행 완료를 대신하지 않으며, 최신 커밋 CI가 통과하기 전에는 미검증 상태다.
이 합성 검사는 원본 운영 백업이 없는 `retain_for_migration` 내부 경로를 사용하므로 최신성·writer 중지
플래그를 true로 바꾸지 않는다. CLI의 원본 대조·실패 순서 테스트는 Infra CI에서 실행하며, 개인 환경의
실제 최신성 검증은 중지·백업·보존 복원 과정에서 따로 확인한다.

## 보존된 PVC와 배포 계획 연결

복원 CLI의 성공 JSON을 private 경로에 저장한 뒤 `evaluation_release.py`에
`--restore-report`와 `--state-dir`을 함께 전달한다. 이 모드는 수동 `--node`·`--prefect-claim`·
`--results-claim`과 함께 사용할 수 없다. 노드는 소유권을 확인한 개인 클러스터에서 가져오고,
PVC 이름은 복원 도구의 `prefect`·`results`로 고정한다. 실행 전 `LANGFUSE_URL` 환경변수에
실제로 접근 가능한 기존 Langfuse 주소를 설정한다.

```bash
python3 -B infrastructure/gitops/scripts/release/evaluation_release.py \
  --state-dir infrastructure/gitops/.local/fork \
  --restore-report /private-backups/evaluation-retained.json \
  --langfuse-url "$LANGFUSE_URL"
```

Langfuse 주소는 위 egress 계약에 맞는 실제 사용 중인 주소로 지정한다. 기존 수동 입력 방식의 계획 생성도
유지하지만 그 모드에서는 `retainedStorageIdentityVerified=false`다.

연결 모드는 **읽기 전용**이며 다음 순서로 동작한다.

1. 보고서 크기·복원 종류와 개인 클러스터의 저장소·브랜치·소유권을 확인한다.
2. 현재 namespace·StorageClass·PVC·PV의 UID와 소유 라벨, 바인딩 관계, `Retain` 정책,
   볼륨의 노드 고정 및 노드 Ready 상태를 대조한다. 삭제 중인 리소스는 거절한다.
3. helper를 포함한 Pod나 Deployment·Job·CronJob 등 워크로드가 하나라도 남아 있으면 차단한다.
   최초 인계를 위한 검사이므로 이미 설치한 replica 0 Deployment도 재사용하지 않는다.
4. 기존과 같은 SHA의 필수 CI·이미지 발행·공개 receipt·Kustomize 정책을 검증해 replica 0 계획을 만든다.
5. 클러스터 소유권과 저장소 상태를 다시 조회한다. 조회 실패나 식별 정보 변경 시 계획을 반환하지 않는다.

결과의 `retainedStorageIdentityVerified=true`와 `retainedStorage`는 조회 당시 리소스 식별을
확인했다는 뜻이다. 보고서 파일 해시는 `restoreReportSha256`, 보고서에 적힌 백업 해시는
`reportedArchiveSha256`로 구분한다. JSON 보고서는 서명된 증거가 아니며
`restoreReportAuthenticated=false`다. 파일 내용·백업 최신성·원본 writer 중지를 다시 확인한
것이 아니므로 `storageRestored`, `data_reverified`, `runtimeVerified`, `deploymentAuthorized`는
계속 false다. Secret 내용 조회, Pod 실행, Argo 적용·동기화, Ops 주소 변경은 수행하지 않는다.
두 번의 조회도 클러스터 변경을 잠그지 않으므로 실제 적용 직전에 다시 검증해야 한다.

로컬에서는 `test_evaluation_release`, `test_evaluation_pvc_restore`의 관련 테스트를 실행한다.
Infra CI의 기존 테스트 검색과 LLMOps CI의 합성 PVC 복원 단계에도 포함되며, 실제 PVC의 노드
고정·보존 상태 검사 성공 여부는 최신 커밋의 해당 CI 결과로 확인한다.

## 평가 Secret 준비

[`evaluation_secrets.py`](../scripts/local/evaluation_secrets.py)는 보존 PVC를 만든 **같은 암호화 백업**과
현재 인증값을 대조해 `govbiz-evaluation`의 실행기 Secret 한 개를 준비한다. WSL/Linux에서 실행하며
기본 동작은 조회·검증이다. `--create`를 명시해야 누락된 Secret을 생성한다.

```bash
# 먼저 검증: 클러스터 쓰기 없음. 백업은 --runtime-keys를 포함해 생성한 것이어야 한다.
python3 -B infrastructure/gitops/scripts/local/evaluation_secrets.py \
  --state-dir infrastructure/gitops/.local/fork \
  --archive /private-backups/ops-state.enc \
  --key-file /private-backups/ops-state.key \
  --restore-report /private-backups/evaluation-retained.json

# 위 명령에 --create를 추가하면 없는 Secret만 생성한다.
```

검증 흐름은 `백업 인증·복원 보고서의 백업 해시 대조 → 원본 저장소·state·Compose 프로젝트 대조 →
현재 보존 PVC와 workload 부재 확인 → Ops 토큰·참조와 기존 runner 대조 → 원본 Langfuse 프로젝트
인증 → Secret 생성·재조회`다.
백업에 기록된 실행기 컨테이너가 교체됐거나 인증값이 달라지면 새 백업·복원 기준을 확정해야 한다.
기존 컨테이너를 중지하거나 새로 시작하는 기능은 없다.

- `llmops-runner`: 백업의 `LLMOPS_BUDGET_TOKEN`과 원본 실행기의 `LANGFUSE_PUBLIC_KEY`,
  `LANGFUSE_SECRET_KEY`. Langfuse 키는 기존 백업에 포함되지 않으므로 기록된 원본 실행기의
  ID·이미지·Compose 소유권을 확인한 뒤 읽는다. 원본 실행기의 budget 토큰도 백업과 대조한다.
- Ops에서 budget 토큰을 사용하지 않던 환경은 그 상태를 확인하고 유지한다. 이 명령이 Ops의
  budget 인증을 새로 활성화하거나 다른 토큰을 발급하지 않는다.
- 같은 Compose 프로젝트의 실행 중인 `langfuse-web` 한 개를 찾아 컨테이너 ID·이미지·프로젝트
  label·초기화 프로젝트 ID·기본 네트워크의 사설 IPv4를 확인한다. 기존 Node 런타임에서 해당 IP가
  자신의 네트워크 인터페이스 주소인지 다시 확인한 뒤 `/api/public/projects`에 GET만 보낸다.
  무인증 요청이 401/403이고 기존 runner 키의 응답이 200·정확한 프로젝트 한 개여야 통과한다.
  [Langfuse 프로젝트 API 인증](https://langfuse.com/docs/api-and-data-platform/features/public-api)을 따른다.
  `LANGFUSE_INIT_PROJECT_ID`가 없는 수동 초기화·외부 Langfuse 구성은 이 이전 도구의 지원 범위가 아니다.
- 인증키는 `docker exec -i`의 stdin으로만 전달한다. 리다이렉트·프록시·임의 URL을 사용하지 않고
  응답은 16KiB, 요청당 총 5초로 제한한다. 원문 응답과 오류를 기록하지 않으며 인증 전후 컨테이너
  교체·재시작·IP·프로젝트 변경도 거부한다. 인증 실패 시 실행기 Secret을 생성하지 않는다.
- DB 비밀번호·Django 키·OpenAI 키는 복사하지 않는다. 비밀값은 메모리와 kubectl stdin으로만
  전달하며 평문 manifest·명령 인자·도구 로그·보고서로 내보내지 않는다.
- 새 Secret은 `Opaque`, `immutable: true`이며 복원 namespace UID·백업 해시·개인 state에 연결한다.
  기존 이름을 검사한 뒤 생성하고 정확히 같은 값·소유 정보만 재사용한다. 값 회전·삭제·
  덮어쓰기는 제공하지 않는다. 변경이 필요하면 별도 중지·교체 절차가 필요하다
  ([Kubernetes immutable Secret](https://kubernetes.io/docs/concepts/configuration/secret/#immutable-secrets)).
- 각 생성 전후에 현재 인증값과 저장소를 다시 확인한다. 부분 실패와 응답 유실은 생성 시도·확인
  내역을 남기며 자동 삭제하지 않는다. 같은 조건의 재실행으로 누락된 Secret만 준비할 수 있다.
  로컬 상태 잠금을 사용하지만 다른 운영자의 클러스터 변경을 잠그지는 않는다.

조회 성공은 `VERIFIED_NOT_CREATED`와 `missingSecrets`, 생성 성공은 `PREPARED_NOT_ACTIVATED`다.
인증 성공은 `langfuseAuthenticationVerified=true`와 `langfuseAuthentication`에 기록한다.
범위는 `compose_langfuse_container_authentication`이며 `kubernetesRouteVerified=false`다.
이 결과는 백업 최신성·원본 writer 중지·브라우저 로그인·Kubernetes에서 Langfuse로의 연결·점수 쓰기·
네트워크 통제·평가 성공을 증명하지 않는다.
현재 실제 개인 백업을 대상으로 한 생성은 별도로 수행해야 하며, Argo 동기화나 서비스 기동은 하지 않는다.

2026-10-08 개인 Compose의 기존 runner 키로 무인증 거부와 `govbiz-evidence-development` 프로젝트
인증을 확인했다. 이 환경의 Langfuse는 loopback에서 수신하지 않아 컨테이너의 자체 사설 IP를 사용했다.
서비스·키·데이터를 변경하지 않았다. Infra CI는 Node 24에서 인증 HTTP 응답·리다이렉트·실패 경계를
오프라인 검사하고, LLMOps CI는 격리된 기존 Langfuse에 실제 인증한 뒤 평가 런타임 검증을 진행한다.

## 전환 전 NetworkPolicy 실제 통신 검증

평가 API를 활성화하기 전에 개인 클러스터에서 다음 명령으로 네트워크 정책의 집행 여부를
확인한다. 이 명령은 **임시 namespace 두 개·Pod 네 개·NetworkPolicy 두 개를 생성하고 제거**한다.
기존 평가·업무 namespace, CNI, Secret, PVC와 Compose 서비스는 수정하지 않는다.

```bash
python3 -B infrastructure/gitops/scripts/validation/evaluation_network_probe.py \
  --state-dir infrastructure/gitops/.local/fork > /private-backups/evaluation-network.json
```

CLI는 기존 개인 state와 클러스터 소유권을 검증하고 같은 state의 작업 잠금을 사용한다.
검증 Pod는 이미 평가 구성에 고정한 Prefect Python 이미지를 사용하지만 합성 HTTP 서버만 실행한다.
Pod마다 메모리 요청 32Mi·한도 64Mi, CPU 요청 10m·한도 100m을 지정한다. 비루트 사용자와
읽기 전용 파일시스템을 사용하며 ServiceAccount 토큰·Secret·볼륨은 마운트하지 않는다.
현재 개발 환경을 멈추지 않고 실행할 메모리 여유를 먼저 확인한다.

| 경로 | 정책 적용 전 | 정책 적용 중 | 정책 제거 후 |
| --- | --- | --- | --- |
| 같은 namespace의 허용 client → server | 허용 | 허용 | 허용 |
| 같은 namespace의 다른 client → server | 허용 | 차단 | 허용 |
| 다른 namespace의 동일 label client → server | 허용 | 차단 | 허용 |
| 허용 client → 다른 namespace의 server | 허용 | 차단 | 허용 |

- 모든 경로의 기준 연결을 확인한 뒤 ingress·egress 정책을 생성한다. 새 TCP 연결을 매번 사용하고,
  정책 전파를 기다리며 세 번 연속 기대 결과와 일치해야 집행 검증에 성공한다.
- 예기치 않은 HTTP 본문과 kubectl 오류는 차단 성공이 아니다. 두 서버의 loopback 응답과 정책 제거
  후 모든 경로의 연결 복구도 확인한다. 서버 장애·전체 통신 장애를 정상적인 접근 통제로 표시하지 않는다.
- 정리 시 생성한 namespace의 label·UID를 다시 확인하고 Kubernetes API 삭제 요청에 UID 조건을
  전달한다. 생성 응답이 유실돼도 이번 실행의 임의 식별자가 일치하는 리소스만 정리한다.
  하나의 정리가 실패해도 다른 namespace 정리를 시도하며 `cleanupErrors`에 이름과 오류 종류를 남긴다.
  정리가 실패한 실행은 성공으로 반환하지 않는다. 보고서의 namespace를 확인하되 기존 데이터는 삭제하지 않는다.

성공은 `ENFORCED`이며 종료 코드 0이다. `NOT_ENFORCED`는 허용 경로가 연결되는 동안 필요한 차단을
확인하지 못했다는 뜻이다. `INCONCLUSIVE`는 허용 경로도 차단되어 판정할 수 없는 경우이며,
실행·복구·정리 실패는 `ERROR`다. 이 세 상태는 종료 코드 1과
`networkPolicyEnforcementVerified=false`를 반환한다.

검증 범위는 **동일 노드 IPv4 Pod IP의 TCP 8090**이다. 다중 노드·IPv6·Service/DNS·외부 통신·
실제 Prefect/Ops 정책·인증·Argo 동기화 성공까지 입증하지 않는다. Infra CI의 `test_*.py` 탐색은
이 도구의 판정·소유권·정리 단위 테스트를 수행하며 실제 CNI 통신은 대상 클러스터에서 별도 실행한다.

NetworkPolicy 객체 생성만으로 차단이 보장되지 않는다. 정책을 집행하는 네트워크 플러그인이 필요하다
([Kubernetes NetworkPolicy 전제 조건](https://kubernetes.io/docs/concepts/services-networking/network-policies/#prerequisites)).
실제 차단이 확인되지 않으면 Prefect 전환 완료로 처리하지 않는다. CNI 변경은 별도의 인프라 작업으로
계획하고, 현재 실행 중인 클러스터에 다른 CNI를 바로 겹쳐 설치하지 않는다.

2026-10-08 개인 클러스터 `govbiz-f218b0ac1c`에서 합성 통신 검증을 실행해 `ENFORCED`를 확인했다.
정책 적용 전·제거 후 네 경로는 모두 연결됐고, 정책 적용 중 허용 경로 한 개와 차단 경로 세 개가
세 번 연속 기대 결과와 일치했다. 임시 namespace 두 개와 하위 리소스도 정리됐다.
관측된 네트워크 DaemonSet은 `kindnet`·`kube-proxy`, kindnet 이미지는
`docker.io/kindest/kindnetd:v20260820-69b56db7`였다. 이 결과를 다른 kind 버전이나 노드에 일반화하지 않는다.
새 Base의 실제 Prefect·Ops 통신 검증은 최신 SHA CI와 실제 배포에서 별도로 확인한다.

### 실제 Kustomize 구성 정책의 합성 통신 검증

기본 검사는 CNI의 일반적인 ingress·egress 집행을 확인한다. `--evaluation-chart`를 지정하면
같은 Kustomize Base에서 렌더링한 평가용 NetworkPolicy 두 개를 새 임시 환경에서 검사한다.

```bash
python3 -B infrastructure/gitops/scripts/validation/evaluation_network_probe.py \
  --state-dir infrastructure/gitops/.local/fork \
  --evaluation-chart --helm helm > /private-backups/evaluation-chart-network.json
```

이 모드는 임시 namespace 세 개, 합성 HTTP Pod 아홉 개, Base의 ClusterIP Service 한 개와
Langfuse 대역 Service 한 개를 사용한다. 실제 Prefect·실행기·Langfuse 프로세스,
Secret, PVC는 생성하지 않는다. 평가 namespace와 `govbiz-msa`·`govbiz-observability`를 임시
namespace로 바꾸며 Pod selector·허용 포트·ingress·egress 규칙은 렌더링 결과를 사용한다.
DNS egress의 `kube-system/kube-dns` selector는 유지한다. Langfuse는 Kubernetes URL로 렌더링하며
임시 관측 namespace의 HTTP 대역으로 통신한다. 잘못된 namespace·label·포트의 서버도 실제로
응답하게 만들어 차단 여부를 구분한다. 알 수 없는 namespace selector는 생성 전에 차단한다.
원본 정책 spec 해시와 namespace 치환 내역을
보고서의 `chartPolicySpecSha256`·`namespaceRebinding`에 기록한다.

| 출발 Pod | 대상 | 정책 적용 중 기대 결과 |
| --- | --- | --- |
| Ops namespace의 `ops-service` | Prefect / TCP 4200 | 허용 |
| 평가 namespace의 `evaluation-runner` | Prefect / TCP 4200 | 허용 |
| 평가 namespace의 가짜 `ops-service` | Prefect / TCP 4200 | 차단 |
| 다른 namespace의 `evaluation-runner` | Prefect / TCP 4200 | 차단 |
| Ops namespace의 `ops-service` | 실행기 대역 / TCP 8090 | 차단 |
| 평가 namespace의 `evaluation-runner` | Ops 대역 / TCP 8000 | 허용 |
| 평가 namespace의 `evaluation-runner` | 같은 namespace의 가짜 Ops / TCP 8000 | 차단 |
| 평가 namespace의 `evaluation-runner` | Ops namespace의 다른 label Pod / TCP 8000 | 차단 |
| Prefect 대역 | Ops namespace의 Ops 대역 / TCP 8000 | 허용 |
| Prefect 대역 | 같은 평가 namespace의 가짜 Ops / TCP 8000 | 차단 |
| 평가 namespace의 `evaluation-runner` | 관측 namespace의 `langfuse-web` 대역 / TCP 3000 | 허용 |
| 평가 namespace의 `evaluation-runner` | 같은 평가 namespace의 가짜 `langfuse-web` / TCP 3000 | 차단 |
| 평가 namespace의 `evaluation-runner` | 관측 namespace의 다른 label Pod / TCP 3000 | 차단 |
| 평가 namespace의 `evaluation-runner` | 관측 namespace의 `langfuse-web` label 대역 / TCP 3001 | 차단 |

실행기 대역은 TCP 8090에서 의도적으로 응답하므로 차단 결과를 실제 실행기의 열린 포트 부재로
혼동하지 않는다. 모든 경로는 정책 적용 전·제거 후에 연결되어야 하며, 아홉 개 대상 서버의 loopback
응답도 확인한다.

Prefect를 향하는 네 경로와 정상 Langfuse 대역 경로는
**Pod IP·Service ClusterIP·Service DNS**를 각각 확인한다. 나머지 아홉 경로는 Pod IP로 검사한다.
총 24개 검사에서 허용 11개·차단 13개가 기대 결과이며, 기존 Pod IP 키에
`__cluster_ip`·`__service_dns` 접미사로 결과를 구분한다.
Prefect Service는 같은 Base의 selector·포트·이름 있는 `targetPort: http`를 그대로 사용한다.
Langfuse 대역 Service는 TCP 3000의 정상 대역만 선택한다. 잘못된 Base selector,
외부 IP, 추가 Service, 예상하지 않은 포트·namespace는 리소스 생성 전에 거부한다.

DNS 검사는 각 출발 Pod에서 매번 `서비스.임시-namespace.svc.cluster.local.`의 IPv4 주소를 조회하고,
그 결과가 생성 시 확인한 ClusterIP 하나와 정확히 같을 때만 해당 주소에 새 HTTP 연결을 시도한다.
DNS 조회 실패·다른 IP 응답은 접근 차단 성공이 아니라 오류다. `cluster.local`은 현재 kind의 도메인
계약이며 사용자 정의 클러스터 도메인·IPv6 검증으로 일반화하지 않는다.
[Kubernetes Service DNS 형식](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/#services)을 따른다.

정책 전파는 최대 240초의 관찰 구간에서 전체 24개 결과가 세 번 연속 일치해야 통과한다.
진행 중인 요청에는 별도의 제한 시간이 있다. 기존 기본 검사의 45초 관찰 구간은 유지한다.

LLMOps CI의 기존 `--evaluation-runtime` 단계에서도 이 모드를 필수 실행한다. Base 프로파일의
집행 검증, Service ClusterIP·DNS·실행기의 클러스터 및 Langfuse 대역 egress 확인과 임시 자원
정리가 모두 성공해야 평가 PVC 복원·런타임 기동 단계로 진행한다. 실패·
불명확·다른 프로파일 결과는 통과시키지 않는다. 보고서는
`evaluation_kubernetes_runtime.network_policy_probe`에 남긴다. 추가 클러스터를 만들거나 기존
실행 환경을 중지하지 않고, CI가 소유한 kind 클러스터를 사용한다.

성공 시 `serviceClusterIPVerified=true`, `serviceDnsVerified=true`, `runnerClusterEgressVerified=true`,
`langfuseClusterEgressVerified=true`와
`addressModes=[pod_ip, cluster_ip, service_dns]`를 기록한다. Pod IP 검사만 통과한 이전 보고서는 새 CI
단계의 통과 근거가 아니다. ingress 또는 Ops·Prefect egress만 검사한 이전 결과도 새 Langfuse
대역 확인을 대신하지 않는다. 이 결과는 단일 노드 IPv4 합성 Pod·Service·DNS에 대한 검사다.
다중 노드·IPv6·실제 Langfuse 인증 및 점수 저장·Compose IP egress 검증과 구분하며
`evaluationRuntimeVerified=false`, `langfuseEgressVerified=false`를 유지한다.

2026-10-08 기존 Pod IP 전용 Base 모드 실행은 `ENFORCED`였다. 허용 3개·차단 5개 경로가 세 번
연속 기대 결과와 일치했고, 정책 제거 후 8개 경로의 연결 복구와 임시 namespace 정리를 확인했다.
기존 업무·평가 서비스와 CNI는 변경하지 않았다. 필수 CI에 연결한 코드의 전체 검증은 이 변경을
포함한 커밋이 푸시된 뒤 확인해야 한다.

같은 날 Service·DNS 확장 모드도 개인 클러스터에서 `ENFORCED`를 확인했다. 22개 검사에서 허용
9개·차단 13개가 세 번 연속 일치했고, 정책 적용 전·제거 후에는 22개 모두 연결됐다.
`serviceClusterIPVerified`, `serviceDnsVerified`, `cleanupComplete`는 모두 true였으며 임시
namespace 두 개와 하위 Pod·Service·NetworkPolicy 정리를 확인했다. 이는 실제 평가 서비스의
인증·실행이나 원격 필수 CI 통과를 대신하지 않는다.

2026-10-09에는 `d778506`의 같은 명령으로 기존 개인 클러스터 재시작 후 다시 검증했다.
정책 적용 전 22개 연결, 적용 후 허용 9개·차단 13개의 세 번 연속 일치, 제거 후 22개 연결 복구를
확인했다. `ENFORCED`, `serviceClusterIPVerified=true`, `serviceDnsVerified=true`,
`cleanupComplete=true`였고, 별도 namespace 조회에서도 검사 자원이 남지 않았음을 확인했다.
로컬 결과는 Git에서 제외되는 `work/evaluation-chart-network-20261009.json`에 보관한다.
`evaluationRuntimeVerified=false`, `productionCutover=false`는 유지한다.

같은 날 egress를 추가한 작업본으로 27개 경로를 실제 개인 클러스터에서 검사했다. 정책 적용 전·
제거 후 27개 모두 연결됐고, 적용 중 허용 10개·차단 17개가 세 번 연속 일치했다.
`runnerClusterEgressVerified=true`, `serviceClusterIPVerified=true`, `serviceDnsVerified=true`,
`cleanupComplete=true`와 임시 namespace 부재를 확인했다. 로컬 결과는
`work/evaluation-egress-network-20261009.json`에 보관한다. 관련 오프라인 테스트 105개도 통과했다.
Langfuse에 실제 요청을 보낸 검사는 아니므로 `langfuseEgressVerified=false`를 유지하며,
이 변경을 포함한 SHA의 전체 CI·실제 평가 실행은 아직 검증 대기다.

2026-10-09 `skn-372` 후속 작업본에서는 Kubernetes Langfuse 대역을 포함한 33개 경로가 실제 개인
클러스터에서 `ENFORCED`로 통과했다. 적용 전·제거 후 33개 연결, 적용 중 허용 13개·차단 20개의
세 번 연속 일치와 `langfuseClusterEgressVerified=true`를 확인했다. 정상 Langfuse 대역의 Pod IP·
ClusterIP·DNS는 연결됐고, 다른 namespace·label·TCP 3001 대역은 차단됐다. 임시 namespace 세 개의
정리 완료를 별도 조회로 확인했으며, 기존 업무 Argo Application 네 개는 `Synced/Healthy`였다.
로컬 결과는 Git에서 제외되는 `work/evaluation-langfuse-cluster-network-20261009.json`에 보관한다.
Linux에서 `test_evaluation_network_probe`, `test_smoke_evaluation_runtime`, `test_evaluation_chart`
선택 테스트 61개도 통과했다. 실제 Langfuse 인증·점수 저장이나 Compose IP egress 검증은 아니므로
`langfuseEgressVerified=false`, `evaluationRuntimeVerified=false`, `productionCutover=false`는 유지한다.
이 후속 변경을 포함한 SHA의 전체 CI·실제 평가 이전은 별도 검증이 필요하다.

## 평가 Argo 선언 등록

복원 보고서 모드에 `--register-argo`를 추가하면 검증된 AppProject 한 개와 Application 두 개를
기존 개인 GitOps 클러스터의 `argocd` namespace에 등록한다. 저장한 계획 JSON을 그대로 적용하지
않고 같은 SHA의 필수 CI·공개 이미지 발행·Kustomize 정책·보존 PVC를 새로 검증한다.

```bash
python3 -B infrastructure/gitops/scripts/release/evaluation_release.py \
  --state-dir infrastructure/gitops/.local/fork \
  --restore-report /private-backups/evaluation-retained.json \
  --langfuse-url "$LANGFUSE_URL" \
  --register-argo > /private-backups/evaluation-registration.json
```

- 개인 클러스터의 소유권과 `gitops` 모드를 확인하고, 모든 이름 충돌과 다른 Application의 평가
  namespace 사용을 생성 전에 검사한다. 등록 요청은 서버 측 dry-run을 먼저 통과해야 한다.
- `kubectl create`만 사용한다. 같은 복원 namespace UID·보고서 해시·계획 해시와 정확히 같은
  선언은 재사용하지만, 기존 리소스를 덮어쓰거나 자동 채택하지 않는다. 다른 소스나 설정으로
  갱신하는 명령이 아니며, 이미 동기화한 Application은 재사용하지 않는다.
- Application은 정확한 소스 SHA·`replicas: 0`·`automated.enabled: false`·prune/selfHeal 비활성·
  재시도 0을 유지한다. sync 요청, cascade 삭제 finalizer, ownerReference는 추가하지 않는다.
  [자동 동기화 설정](https://argo-cd.readthedocs.io/en/stable/user-guide/auto_sync/)과
  [Application 삭제 정책](https://argo-cd.readthedocs.io/en/stable/user-guide/app_deletion/)을 따른다.
- 생성 전후에 계획과 저장소를 다시 검증하며 UID 교체·수동 sync·CI 변경을 성공으로 처리하지
  않는다. 이 검사는 클러스터 잠금이 아니므로 동시에 수동 sync나 전환을 실행하지 않는다.
- 중간 실패 시 이미 만든 선언을 자동 삭제하지 않는다. `registration.creationAttempts`와
  `created`를 남기며 응답 유실로 생성 여부를 모르면 `clusterChanged: null`을 반환한다.
  상태를 확인한 뒤 같은 명령으로 나머지만 등록할 수 있다. 보고서를 덮어쓰기 전에 이전 실행
  결과를 보존한다. 원시 오류나 비밀값은 보고서에 기록하지 않는다.

성공 상태는 `REGISTERED_NOT_SYNCED`다. Argo 화면에 등록됐다는 뜻이며 Deployment·Service·NetworkPolicy는
아직 생성하지 않는다. PVC·PV·StorageClass·namespace·Secret과 기존 업무 Application의 소유권은
변경하지 않는다. Secret 준비, 네트워크 접근 통제, 최신 백업과 원본 writer 중지, 수동 동기화·
활성화·Ops URL 전환·실제 평가 검증은 다음 단계다. 보고서는 `syncRequested=false`,
`runtimeStarted=false`, `runtimeVerified=false`, `deploymentAuthorized=false`로 이 범위를 구분한다.

## 최초 수동 동기화 요청

등록을 마친 뒤 WSL/Linux에서 `--request-dormant-sync`를 명시하면 두 평가 Application에
**replica 0의 최초 수동 동기화**를 요청한다. 기본 계획 조회와 `--register-argo`는 계속 동기화를
요청하지 않으며, 두 변경 옵션은 동시에 사용할 수 없다.

```bash
python3 -B infrastructure/gitops/scripts/release/evaluation_release.py \
  --state-dir infrastructure/gitops/.local/fork \
  --restore-report /private-backups/evaluation-retained.json \
  --langfuse-url "$LANGFUSE_URL" \
  --request-dormant-sync > /private-backups/evaluation-sync-request.json
```

호출 흐름은 `현재 CI·공개 이미지·보존 PVC 재검증 → 기존 Argo 선언 대조 → 서버 dry-run →
계획 재검증 → 각 Application의 operation 요청 → 발행 증거 재확인`이다.

- AppProject와 두 Application이 모두 먼저 등록되어 있어야 한다. 같은 복원 namespace UID·보고서
  해시·계획 해시와 전체 선언이 일치해야 하며, 다른 Application 소유권·이전 동기화 이력·진행 중
  작업·자동 동기화·replica 변경은 차단한다. 기존 대상 Deployment·Service·NetworkPolicy도 자동 채택하지 않는다.
- 서버 측 dry-run 두 개를 먼저 통과한 뒤에만 실제 요청을 보낸다. JSON Patch는 UID·resourceVersion·
  전체 spec을 원자적으로 검사하고 `operation`만 추가한다. 패치는 파일로 저장하거나 인자에 넣지 않고
  `/dev/stdin`으로 전달한다. 중간에 대상이나 설정이 바뀌면 덮어쓰기·재시도하지 않는다.
- [Argo CD 3.5.3 Operation 계약](https://github.com/argoproj/argo-cd/blob/v3.5.3/pkg/apis/application/v1alpha1/types.go)에
  따라 정확한 소스 SHA, apply 방식, force/prune 비활성, retry 0, `FailOnSharedResource=true`를 사용한다.
  source·로컬 manifest를 덮어쓰는 sync 옵션은 받지 않는다. replica·자동 동기화 설정과 Ops 주소도 바꾸지 않는다.
- 성공은 `DORMANT_SYNC_REQUESTED`다. 요청 확인 목록은 `synchronization.acknowledged`에 남기며
  `syncCompleted=null`, `runtimeStarted=null`, `runtimeVerified=false`, `activationRequested=false`를
  유지한다. Argo가 실제로 적용을 끝냈는지와 Pod가 없는지는 별도 조회로 확인해야 한다. 종료 코드 0이
  `Synced/Healthy`나 평가 실행 성공을 뜻하지 않는다.
- 요청 전 `attempted`를 기록하므로 응답 유실 시 `syncRequested`·`clusterChanged`가 null일 수 있다.
  중간 실패 시 나머지 요청을 멈추고 이미 요청한 작업을 취소·롤백·삭제하지 않는다. 두 Application에
  대한 요청은 하나의 트랜잭션이 아니다. 결과를 저장하고 Argo 상태를 확인한다.
- 이 명령은 최초 요청 전용이다. 일부 요청이 접수됐거나 workload가 생성됐으면 같은 명령을 반복해
  나머지를 자동 처리하지 않는다. 동기화 오류·완료 상태와 현재 선언을 확인한 뒤 복구 범위를 정한다.
  동시에 수동 sync·소스 변경·활성화를 진행하지 않는다.

오프라인 테스트는 CI·저장소 변경, 충돌, admission 변경, 응답 유실과 부분 요청을 검사하며 Infra CI의
`test_*.py` 검색에 포함된다. 실제 개인 환경의 최초 동기화·완료 확인은 검증된 공개 실행기 발행과
보존 PVC·Argo 등록이 끝난 뒤 수행한다. 이 단계에서 PVC·Secret 생성이나 실행기 기동을 대신하지 않는다.

## replica 0 동기화 완료 확인

요청 접수 이후에는 아래 읽기 전용 명령으로 Argo 적용 완료와 현재 리소스를 확인한다.
기본 조회는 클러스터 상태를 바꾸거나 refresh·sync·scale을 요청하지 않으며 Secret 값을 읽지 않는다.
아래 `--verify-storage` 옵션만 일회성 데이터 검사 Pod를 생성·정리한다.

```bash
python3 -B infrastructure/gitops/scripts/local/evaluation_dormant_status.py \
  --state-dir infrastructure/gitops/.local/fork \
  --restore-report /private-backups/evaluation-retained.json \
  --langfuse-url "$LANGFUSE_URL" \
  > /private-backups/evaluation-dormant-status.json
```

검사 흐름은 `현재 발행·필수 CI 재검증 → 발행 SHA의 Base 재렌더링 → 보존 PVC·Argo·실제 리소스 조회
→ 발행 증거 재확인 → 입력·클러스터·리소스 재조회`다.

- AppProject와 두 Application의 전체 선언·복원 결합 annotation·소유권을 대조한다.
  `Synced/Healthy`, 최신 작업 `Succeeded`, 비교 대상과 마지막 sync 결과의 같은 소스 SHA를 모두 요구한다.
  진행 중 operation, 오류·경고 condition, 누락·중복·정리 대상 리소스와 다른 Argo 소유권은 거부한다.
- 발행 SHA의 Base·values로 Deployment·Service·NetworkPolicy를 재현한다. Deployment 전체 spec을
  비교하되 [Kubernetes 1.36.4 기본값](https://github.com/kubernetes/kubernetes/blob/v1.36.4/pkg/apis/core/v1/defaults.go)과
  수량의 동등한 표현만 정규화한다. 알 수 없는 필드는 제거하지 않으므로 추가 컨테이너·환경변수·볼륨도 차단한다.
  Argo 상태 계약은 [3.5.3 타입 정의](https://github.com/argoproj/argo-cd/blob/v3.5.3/pkg/apis/application/v1alpha1/types.go)를 따른다.
- 실제 Deployment의 관측 generation과 모든 replica 수 0, Pod 부재를 확인한다.
  Deployment가 만든 ReplicaSet은 정확한 owner UID·관측 generation·replica 0일 때만 허용한다.
  추가 Job·CronJob·DaemonSet·StatefulSet·HPA 등은 거부한다.
- Service 설정과 할당 주소, 평가 NetworkPolicy, 복원 때 만든 `deny-all` 정책을 확인한다.
  이 검사는 정책 선언 비교이며 CNI 집행·DNS·실제 통신 검증을 대신하지 않는다.
- namespace·StorageClass·PVC·PV의 소유권과 UID·Retain 정책을 다시 확인한다.
  초기 복원·등록·동기화 요청 경로의 **빈 namespace 조건은 그대로 유지**한다.
- 두 관측 사이에 발행·설정·복원 보고서·리소스 UID 또는 spec이 바뀌면 실패한다.
  이는 두 시점의 확인이며 이후 변경을 막는 잠금이 아니다. 보고서에는 고정 상태, 식별 정보와 해시만 기록하고
  live spec·환경변수·오류 원문은 출력하지 않는다.

성공은 `DORMANT_SYNC_VERIFIED`, `syncCompleted=true`, `podsAbsent=true`다.
`runtimeVerified`, `activationAuthorized`, `storageDataReverified`, `sourceQuiescenceVerified`,
`networkPolicyEnforcementVerified`는 계속 false다. 서비스 기동 전에는 원본 writer 중지·백업 최신성,
Secret 인증, egress를 포함한 접근 통제와 Ops 전환을 별도로 검증해야 한다.
오류는 종료 코드 1과 `BLOCKED`로 반환하며 동기화를 재요청하거나 기존 자원을 정리하지 않는다.

### 동기화 후 원본 최신성과 준비된 인증값 재검증

같은 명령에 `--archive`와 `--key-file`을 함께 지정하면 WSL/Linux에서 보존 복원에 사용한
암호화 백업과 **현재 중지된 원본**, 이미 준비된 실행기 Secret을 다시 대조한다. 먼저 replica 0·Pod 부재와
Argo·PVC 소유권 검사를 통과해야 하며, 이 경로도 서비스를 중지·기동하거나 Secret을 생성하지 않는다.

```bash
python3 -B infrastructure/gitops/scripts/local/evaluation_dormant_status.py \
  --state-dir infrastructure/gitops/.local/fork \
  --restore-report /private-backups/evaluation-retained.json \
  --langfuse-url "$LANGFUSE_URL" \
  --archive /private-backups/ops-state.enc \
  --key-file /private-backups/ops-state.key \
  > /private-backups/evaluation-dormant-handoff-status.json
```

검사 흐름은 `Argo·replica 0 조회 → 백업 인증·원본 DB/볼륨/중지 상태·기존 Secret 검증 →
동일 SHA CI·발행 재검증 → 원본·Secret 재검증 → Argo·Pod 부재 재조회`다.

- 백업 해시·개인 state·Compose 프로젝트가 복원 보고서 및 현재 연결과 같아야 한다.
  기존 원본 최신성 검사로 Ops DB 덤프·테이블 개수, Prefect·결과 파일과 runtime key를 대조한다.
  접수·writer가 재개됐거나 데이터가 달라졌으면 실패한다. 파일 비교에는 원본 볼륨을 읽기 전용으로
  마운트하는 임시 Docker helper를 사용하며, 원본 서비스·데이터와 Kubernetes는 수정하지 않는다.
- 기존 실행기의 예산 토큰과 Langfuse 인증값을 `llmops-runner`에 대조한다.
  실행기 Secret이 존재하고 immutable·namespace UID·백업 해시·state 연결까지 일치해야 한다.
  누락·교체·값 변경은 자동 복구하지 않는다. 기존 Langfuse 프로젝트 인증도 다시 확인한다.
- Secret 값과 평문 SQL은 출력하지 않는다. 결과의 `sourceHandoff`에는 백업 해시·리소스 식별자와
  인증 결과만 남긴다. 두 검사 사이에 식별자·인증 상태·발행·설정·복원 보고서·workload가 바뀌면 실패한다.
  로컬 state 잠금은 다른 운영자의 클러스터 변경을 막지 못한다.
- 성공 시에만 `archiveFreshnessVerified`, `sourceQuiescenceVerified`, `preparedSecretsVerified`가 true다.
  관찰 범위는 `sourceVerificationScope=before_and_after_dormant_verification`이며 이후 변경을 보장하지 않는다.
  기본 조회는 이 세 값을 false로 유지한다. 실패 시 전체 결과는 `BLOCKED`다.
- 보존 **대상 PVC 내부 데이터** 재검사·실제 Kubernetes 인증 경로·NetworkPolicy 집행·서비스 기동·
  Ops URL 전환은 포함하지 않는다. `storageDataReverified`, `networkPolicyEnforcementVerified`,
  `runtimeVerified`, `activationAuthorized`는 계속 false다. 이 결과만으로 전환 완료를 선언하지 않는다.

관련 오프라인 테스트는 기존 Infra CI의 `test_*.py` 검색에 포함된다. 실제 개인 환경에서는 최신 SHA의
필수 CI·공개 발행과 최신 백업·보존 PVC·Secret·replica 0 동기화를 완료한 뒤 이 추가 검사를 수행한다.

### 보존 PVC 내부 데이터 재검증

위 백업 옵션에 `--verify-storage`를 추가하면, 원본 최신성과 인증값을 확인한 후 **대상 PVC의 내용**도
검사한다. 이 옵션은 `govbiz-evaluation`에 검사 Pod 한 개를 생성하고 제거한다. 서비스 replica·
Argo 선언·Ops URL·Secret·PVC·PV는 변경하지 않는다.

```bash
python3 -B infrastructure/gitops/scripts/local/evaluation_dormant_status.py \
  --state-dir infrastructure/gitops/.local/fork \
  --restore-report /private-backups/evaluation-retained.json \
  --langfuse-url "$LANGFUSE_URL" \
  --archive /private-backups/ops-state.enc \
  --key-file /private-backups/ops-state.key \
  --verify-storage > /private-backups/evaluation-retained-data-status.json
```

- 같은 SHA의 발행 계획에 있는 불변 Prefect 이미지를 사용하고 UID/GID 10001·권한 상승 금지·
  읽기 전용 루트 파일시스템을 유지한다. 두 PVC는 claim과 mount 모두 읽기 전용이며 ServiceAccount
  토큰·Secret·환경변수를 주입하지 않는다. 앱 label을 붙이지 않아 기존 `deny-all` 정책 아래 검사한다.
- 백업은 호스트에서 인증·복호화하고 파일 데이터는 `kubectl exec`의 stdin으로만 전달한다.
  데이터가 명령 인자·Pod spec·보고서에 들어가지 않는다. 파일 수·크기는 기존 백업 제한을 따른다.
- 결과 파일과 SQLite 이외 Prefect 파일의 경로·종류·크기·SHA-256을 백업과 비교하고,
  현재 파일의 UID/GID·0750/0640 권한도 검사한다. 추가 파일·심볼릭 링크·권한 변경을 거부한다.
- Prefect의 `prefect.db`, WAL·SHM만 256Mi 한도의 임시 메모리 볼륨에 복사한다. 백업 사본과 현재
  사본 각각의 SQLite 무결성·참조·미완료 실행·활성 스케줄을 검사하고 논리 덤프 해시를 대조한다.
  기존 복원 중 발생할 수 있는 WAL checkpoint 차이는 허용하되 커밋된 WAL의 데이터는 포함한다.
  PVC의 SQLite를 직접 열거나 `immutable=1`로 WAL을 무시하지 않는다.
- 검사 전후 대상 파일의 내용·메타데이터와 저장소 UID를 대조한다. 검사 Pod는 무작위 이름·소유
  label·UID로 확인하고 API UID precondition으로 그 Pod만 삭제한다. 생성 응답 유실 때도 같은
  소유권을 확인하며, 외부 Pod나 교체된 저장소를 자동 삭제하지 않는다. 삭제 확인 실패도 `BLOCKED`다.
- `storageProbe`에는 생성 시도·확인·정리 상태를 남긴다. Pod를 만들었으면 최종 정리 후에도
  `clusterChanged=true`로 기록하며, 생성 응답이 불확실한 실패는 null일 수 있다.
  데이터 검사·정리와 후속 원본·Argo 재검사가 모두 성공해야 `storageDataReverified=true`다.
  `activationAuthorized`, `runtimeVerified`, `networkPolicyEnforcementVerified`는 계속 false다.

Infra CI는 실제 SQLite/WAL·파일 비교와 Pod 소유권·읽기 전용 mount·실패 시 정리를 오프라인 검사한다.
기존 LLMOps CI의 `smoke_evaluation_pvc.py`도 새로 만든 합성 보존 PVC에서 이 경로를 실제 실행한다.
로컬 선택 테스트는 이 최신 SHA의 Kubernetes 통합 검증이나 개인 데이터의 실제 이전을 대신하지 않는다.
2026-10-10 로컬 관련 테스트 57개를 통과했고, 마지막 Pod label·환경변수 검증 보완 후 해당 테스트
6개를 다시 통과했다. 기존 개인 클러스터의 서버 dry-run에서도 보안·마운트 기본값 일치를 확인했다.
이 dry-run은 기존 업무 namespace에서 API 수용 여부만 확인했으며 Pod 생성·스케줄링·PVC 읽기는 수행하지 않았다.

### Prefect의 첫 기동 요청

`evaluation_storage_start.py`는 위 replica 0 동기화가 검증된 환경에서 **Prefect만**
기동하도록 Argo에 요청한다. 평가 실행기는 replica 0을 유지하며 Ops 접수·URL·원본 Compose
서비스를 변경하지 않는다. 원본 중지·최신 백업·보존 복원·Secret 준비를 먼저 완료해야 한다.

WSL/Linux에서 기본 명령은 검토만 수행한다. 백업·원본·인증값과 Argo 상태를 읽고 발행 Base를
렌더링하며, Kubernetes 검사 Pod·통신 검사 자원·기동 요청을 만들지 않는다.

```bash
python3 -B infrastructure/gitops/scripts/local/evaluation_storage_start.py \
  --state-dir infrastructure/gitops/.local/fork \
  --restore-report /private-backups/evaluation-retained.json \
  --langfuse-url "$LANGFUSE_URL" \
  --archive /private-backups/ops-state.enc \
  --key-file /private-backups/ops-state.key \
  > /private-backups/evaluation-storage-start-review.json
```

실제 기동을 요청할 때는 같은 명령에 `--request-start`를 추가한다. 기본 성공 상태는
`STORAGE_START_PLANNED`이며 서비스 실행을 보장하지 않는다. 요청 모드는 다음 순서를 따른다.

1. 같은 SHA의 필수 CI·공개 이미지·발행 증거와 Argo replica 0 동기화, 원본 writer 중지·백업
   최신성·준비된 Secret을 검증한다. 대상 PVC는 위 읽기 전용 임시 Pod로 다시 검사하고 정리를 확인한다.
2. **발행 SHA의 Base**로 Prefect의 replica만 1로 바꾼 구성을 렌더링한다. 이미지·
   실행 명령·저장소·연결 설정은 유지하며 실행기는 0이다. 렌더링 결과에서 replica만 0으로 되돌린
   해시가 원래 발행 계획과 같아야 하므로, 기동 시에만 추가되는 Pod 설정·리소스도 거부한다.
   최초 복원 연결 annotation은 보존하고,
   Prefect Application에만 변경을 반영한다. 실행기는 replica 0을 유지한다.
3. 발행 상태와 복원 데이터, 원본·인증값·Argo 소유권을 재확인한다.
4. 서버 dry-run을 통과한 뒤 Prefect에 수동 sync를 요청한다. UID·resourceVersion·전체
   spec·annotation을 JSON Patch의 test 조건으로 확인한다. 기존 선언이나 실행기 상태가 달라지면 중단한다.

Prefect 동기화는 차트 버전과 Git SHA를 순서대로 고정하고 실행기는 Git SHA를 고정한다. 자동 sync·prune·force는 끄며 retry limit은 0이다.
Deployment를 직접 scale하지 않는다. 로컬 state 잠금과 API의 조건부 갱신은 다른 운영자의 모든
클러스터 변경을 막는 전역 잠금이 아니므로 검사 이후 상태까지 보장하지 않는다.

성공은 `STORAGE_START_REQUESTED`, `syncRequested=true`, `clusterChanged=true`다.
이는 **Prefect 요청의 API 응답을 확인했다는 뜻**이며 rollout·Prefect API 응답·데이터 보존·평가 성공은 별도다.
`syncCompleted=null`, `runtimeVerified=false`, `runnerActivationRequested=false`,
`opsRoutingChanged=false`를 유지한다. `storagePolicyEnforcementVerified=true`의 범위도 위
합성 검사에 한정된다. 이후 실제 Prefect 상태와 인증·데이터를 검증하고 실행기·Ops를 전환한다.

실패는 종료 코드 1과 `BLOCKED`로 반환한다. `progress.attempted`는 전송을 시도한 Application,
`acknowledged`는 원하는 선언과 operation을 응답에서 확인한 Application이다. 응답 유실 때
`syncRequested=null`일 수 있으며, 검사 Pod 생성만으로도 `clusterChanged=true`가 될 수 있다.
일부 기동 후 실패하거나 응답이 불확실하면 Argo와 실제 Pod·데이터 상태부터 확인한다. 자동 재요청·
replica 원복·PVC 삭제·과거 Compose 데이터로의 URL 롤백은 수행하지 않는다. 이미 replica 1로
변경된 환경에서 같은 명령을 다시 실행하면 초기 replica 0 검사에서 차단된다.

Infra CI의 기존 `test_*.py` 검색이 새 오프라인 테스트를 포함한다. 테스트는 발행 Base 렌더링과
정책 해시 일치, 사전 조건·동시 변경·입력 변조·부분 요청·응답 유실 및 비밀정보 없는 실패 출력을
검증한다. 기존 LLMOps 격리 실행은 Base의 실제 서비스 경로를 검증하지만 **이 새 Argo 요청 명령의
실제 controller 실행 검증을 대신하지 않는다**. 새 명령의 개인 환경 서버 dry-run·요청·rollout 확인은
최신 필수 CI·발행과 보존 인계가 완료된 후 수행하며, 이번 로컬 구현에서 실제 기동은 수행하지 않았다.

### 기동 후 Argo·Pod·Service 연결의 읽기 전용 확인

저장 서비스 기동을 요청한 뒤 같은 도구의 `--verify-started`로 현재 rollout 상태를 확인한다.
이 옵션은 `--request-start`와 함께 사용할 수 없다. Pod나 검사 namespace를 만들거나,
동기화·scale·restart·HTTP 요청을 수행하지 않는다. 기존 원본과 백업의 대조에는 앞서 설명한
읽기 전용 Docker helper 및 원래 Langfuse 인증 조회를 재사용한다.

```bash
python3 -B infrastructure/gitops/scripts/local/evaluation_storage_start.py \
  --state-dir infrastructure/gitops/.local/fork \
  --restore-report /private-backups/evaluation-retained.json \
  --langfuse-url "$LANGFUSE_URL" \
  --archive /private-backups/ops-state.enc \
  --key-file /private-backups/ops-state.key \
  --verify-started > /private-backups/evaluation-storage-rollout.json
```

검사 흐름은 `현재 CI·발행·Base 확인 → Argo·저장소·workload·EndpointSlice 관측 →
원본·백업·Secret 및 발행 재확인 → 같은 리소스 재관측`이다.

- Prefect Application은 기동 계획과 replica 1 선언에 일치해야 한다. 두 Application 모두
  동일 SHA의 `Synced/Healthy`와 최신 작업 `Succeeded`를 만족해야 한다.
  과거 replica 0의 sync 결과, 조건 오류·누락·다른 소유권은 거부한다.
- 실제 Deployment 전체 spec을 발행 Base와 비교한다. Prefect의 관측 generation과
  전체·updated·ready·available replica는 모두 1이어야 하며, unavailable·terminating은 0이다.
  실행기 Deployment와 그 ReplicaSet은 계속 0이고 실행기 Pod도 없어야 한다.
- Prefect의 활성 ReplicaSet 하나와 Ready Pod 하나만 허용한다. Deployment → ReplicaSet →
  Pod의 owner UID, template·selector·label·노드·Pod 설정을 대조한다. 알려진 API 기본값만 정규화하며,
  추가 컨테이너·볼륨·권한·임의 ServiceAccount·변경된 label은 허용하지 않는다.
- 일반 컨테이너의 Running·Ready와 init container의 종료 코드 0을 요구한다. 컨테이너 ID·image ID·
  재시작 횟수를 관측해 검사 도중 변경을 거부한다. image ID 기록 자체를 registry의 플랫폼별 manifest
  digest 검증으로 보고하지 않는다.
- Prefect Service의 EndpointSlice 소유권과 실제 Ready Pod UID·이름·namespace·IP·포트를 대조한다.
  과거 Pod를 가리키는 연결, 누락·다른 대상·준비되지 않은 연결은 차단한다. Service·NetworkPolicy와
  namespace·PVC·PV·StorageClass도 기존 선언과 복원 소유권을 유지해야 한다.
- 원본 writer 중지·백업 최신성·준비된 Secret을 재검증하고, 두 관측 사이 리소스 식별자·spec·Pod
  실행 ID·EndpointSlice·원본 인증값·발행이 바뀌면 성공으로 보고하지 않는다. 이후 발생하는 변경을
  차단하는 전역 잠금은 아니다.

성공은 `STORAGE_ROLLOUT_VERIFIED`이며 `syncCompleted`, `storagePodsReady`,
`serviceEndpointsVerified`, `runnerStopped`가 true다. `clusterChanged=false`,
`syncRequested=false`이며 `runtimeVerified`, `httpTrafficVerified`,
`networkPolicyEnforcementVerified`, `storageDataReverified`는 false로 유지한다.
기동 후 변경될 수 있는 대상 SQLite를 과거 백업과 다시 비교하지 않으며, 실제 Prefect API 응답·이력 조회·
데이터 보존 검증을 대신하지 않는다. 접수·원본 중지를 유지한 **실행기 및 Ops 전환 전 단계 전용 검사**다.

미완료·변경·오류는 종료 코드 1과 `BLOCKED`로 반환하고 자동 복구하지 않는다. 보고서에는
관측 식별 정보와 해시·고정 상태만 기록하며 live 환경변수·Secret·오류 원문을 출력하지 않는다.
기존 replica 0 검사는 기본 조건을 유지하므로 기동한 상태를 dormant 성공으로 처리하지 않는다.

새 테스트는 기존 Infra CI의 오프라인 검색에 포함된다. 실제 Helm 구성과 합성 Argo·Kubernetes
응답으로 성공·진행 중·소유권 오류·Pod 설정 변경·잘못된 EndpointSlice·검사 도중 재시작을 검증한다.
2026-10-10 개인 클러스터의 서버 dry-run에서 두 Pod의 API 기본값 호환성도 확인했다. 이 확인은
기존 업무 namespace에서 Pod 수용 여부만 검사했으며 Pod 생성·스케줄링·실제 rollout은 수행하지 않았다.
새 조회 명령으로 개인 평가 환경의 실제 rollout을 검증하는 작업은 보존 인계와 기동 이후에 남아 있다.

## Prefect API와 완료 이력 검증

`evaluation_storage_start.py --verify-http`는 검증된 Prefect Pod에 loopback 포트 포워딩을 열어 완료 이력을 조회한다.
`--request-start`, `--verify-started`와 함께 사용할 수 없으며, 실행기는 replica 0이고
Ops 접수·원본 writer는 중지된 전환 전 단계에서만 사용한다.

```bash
python3 -B infrastructure/gitops/scripts/local/evaluation_storage_start.py \
  --state-dir infrastructure/gitops/.local/fork \
  --restore-report /private-backups/evaluation-retained.json \
  --langfuse-url "$LANGFUSE_URL" \
  --archive /private-backups/ops-state.enc \
  --key-file /private-backups/ops-state.key \
  --verify-http > /private-backups/evaluation-storage-http.json
```

검사 흐름은 `발행·원본·백업·Secret·rollout 확인 → 중지된 원본 Ops DB 완료 기록과
인증된 백업 대조 → 대상 Pod의 HTTP GET 대조 → 같은 rollout·원본·발행 재확인`이다.
`--verify-started`와 같은 실행 경로에서 HTTP 검사를 전후 확인 사이에 넣는다. 전체 기동 검증을
다시 감싸 실행하지 않으므로 발행·원본·리소스 관측은 전후 한 번씩이며 HTTP 도중 변경도 감지한다.
DB 조회에는 기존 고정 SELECT만 사용하며 별도 DB 복원이나 migration을 수행하지 않는다.

- 포워딩은 관측한 정확한 Pod 이름을 지정하고 `--address=127.0.0.1`과 임의 할당 포트를 사용한다.
  기존 로컬 리스너나 Service 선택자를 재사용하지 않는다. 시작 전·준비 직후·검사 후 Pod UID,
  spec, 컨테이너 ID·image ID·재시작 횟수와 Ready 상태가 같아야 한다.
- 백업에서 검증한 파일 기록과 DB 실행 정보를 대조한다.
- Prefect의 health, 완료 실행의 ID·상태·실행 명세·데이터셋, deployment 연결과 현재 완료 상태
  이력을 조회한다. 출처가 검증된 공유 검토 복제본도 결과 파일은 검사하지만, 다른 환경의 Prefect
  이력을 현재 서버에 요구하거나 로컬 실행으로 집계하지 않는다.
  완료 실행·deployment·상태 이력의 판정은 격리 복원 검사와 공통 함수를 사용한다. 격리 복원의
  replay 전용 조건과 현재 환경의 백업 실행 명세 대조는 각 경로에서 유지한다.
- 프록시와 리다이렉트를 사용하지 않고 응답 크기·시간을 제한한다. 검사 실패 시에도 자신이 만든
  포워딩 프로세스만 종료하며, 정리 실패는 성공으로 처리하지 않는다.
- 새 Pod·namespace 생성, Argo 동기화, scale, 평가 접수·재실행, Ops URL 변경을 수행하지 않는다.
  기존 원본 검증의 읽기 전용 Docker helper와 Langfuse 인증 조회는 유지한다. 유료 모델 호출은 없다.

성공은 `STORAGE_HTTP_VERIFIED`, `httpTrafficVerified=true`이며 `httpVerification.scope`는
`pod_loopback_port_forward`다. 결과에는 대조한 보고서·파일·로컬 Prefect 실행·공유 복제본 수와
포워딩 정리 여부만 추가한다. 원문 보고서·실행 매개변수·Secret·오류 원문은 출력하지 않는다.

이는 Kubernetes API 포워딩을 통한 **해당 Pod의 HTTP 응답** 검증이다. Service DNS·ClusterIP 및
업무 Pod 간 실제 통신을 검증한 결과가 아니므로 `clusterServiceTrafficVerified=false`,
`networkPolicyEnforcementVerified=false`를 유지한다. 전체 평가 파일·전체 PVC·대상 SQLite의
재검증이나 새 평가 실행도 아니므로 `storageDataReverified=false`, `runtimeVerified=false`다.
실제 전환에는 이후 통신 검증·실행기 활성화·Ops URL 전환이 필요하다.

Infra CI의 `test_*.py` 검색에 해당 테스트가 포함된다. 로컬에서는 임시 HTTP 서버의 Prefect 응답과
Kubernetes 명령 대역으로 이력 불일치·응답 크기 초과·재시작·정리 실패를
검증한다. **개인 Kubernetes의 이 HTTP 검사는 아직 실행하지 않았으며**, 보존 PVC 인계·저장
서비스 기동과 해당 SHA의 필수 CI·발행 검증 이후 실제 환경에서 수행해야 한다.

## 격리 Kubernetes에서 실제 평가 실행 검증

LLMOps CI의 기존 격리 통합 검증에 `--evaluation-runtime` 단계를 연결했다.
`smoke_ops_bridge.py --evaluate --evaluation-runtime --report <새 보고서 경로>`로 실행하며,
도구가 직접 만든 클러스터·Compose 프로젝트만 사용한다. 개인 클러스터를 지정하는 옵션은 없다.

실행 흐름은 `관리자 HTTP 로그인 → Kubernetes Ops API → Kubernetes Prefect → Kubernetes 실행기
→ Ops 결과 저장 → Ops MySQL → 인증된 결과 조회`다. Langfuse는 이 검증의
격리 Compose에 유지하며, 관측 서비스까지 Kubernetes로 이전했다고 보고하지 않는다.

1. 기존 격리 MySQL·볼륨 복원 검증을 먼저 완료한다. Ops API·sync와 Compose 평가 writer가 정지한
   상태에서 실제 Prefect SQLite와 완료 보고서를 읽는다. 개인 백업·운영 데이터는 사용하지 않는다.
2. 격리 Compose의 Langfuse 프로젝트 인증과 위 Base 정책의 합성 통신 검사·임시 자원 정리를
   먼저 통과해야 한다. 인증 결과는 `evaluation_kubernetes_runtime.langfuse_authentication`에 남긴다.
   그 뒤 기존 PVC 복원
   도구로 새 namespace·StorageClass·PVC 2개에 복원하고 실행 ID·보고서 해시·권한을
   검증한다. 앞의 최소 합성 SQLite 대신 실제 평가에 사용했던 Prefect 스키마를 그대로 사용한다.
3. [Prefect 공식 차트 설정](../official-charts/prefect/integration-test/values.yaml)으로 서버와 Service를 생성한다.
   차트의 자동 SQLite 볼륨 생성을 끄고 `externalDatabase.connectionString`과 `extraVolumes`로
   복원된 `prefect` PVC의 `/data/prefect.db`를 연결한다. 기존 DB 검사와 통신 정책을 유지한다.
   [실행기 Overlay](../applications/overlays/integration-test/evaluation-runner/)는 `results` PVC를 사용한다.
   스크립트가 격리 노드, 이미지와 Langfuse 주소를 지정한다. 실행기 메모리 한도는 2Gi다.
   복원 namespace의 `deny-all`을 제거하지 않고 Base ingress·egress 허용만 추가한다.
   실행기만 로컬 태그로 kind에 적재한다. Prefect는 원본 Compose 이미지 ID와 고정 digest의
   이미지 ID가 같은지 검사하고, 복원 helper가 확보한 원본 참조를 그대로 사용한다.
   같은 이미지로 렌더링한 Prefect를 먼저 기동하고 실행기 1개를 시작한다. 자동 migration은
   계속 비활성화한다. Ops API와 sync의 Prefect URL을 바꾼다. 앞선 Core DB 복원 검증이 원본 보존을
   위해 중지했던 격리 Core는 복원 검증 성공·원본 보존·복원 컨테이너 정리를 확인한 뒤 재개한다.
   replica 0과 resourceVersion 조건으로 1개만 기동하고 rollout 완료 후 격리 접수와 웹 검증을 재개한다.
4. 기존 완료 이력을 확인하고 무료 평가를 접수한다. 동일 요청 재전송의 flow 일치, 백그라운드 상태
   반영, 인증 보고서 조회와 모델 호출 0회를 확인한다.
5. 실행기를 정지한 뒤 Prefect Pod를 교체하고 실행기를 다시 시작한다. 실제 Pod UID 변경,
   이미지 동일성, DB 실행 ID·명세·보고서 해시 보존을 대조하고 새 무료 평가를 한 번 더 실행한다.
6. 원본 Compose 볼륨이 변경되지 않았는지 다시 읽어 비교한다. 임시 namespace·PVC·PV·StorageClass와
   이미지 태그를 정리하고, 바깥 실행기가 격리 클러스터·Compose 프로젝트를 제거한다. 검증 실패도
   정리 경로를 거치며 새 Kubernetes 쓰기를 과거 Compose DB로 되돌리지 않는다.

`ops-bridge.json`의 `evaluation_kubernetes_runtime`에 단계별 증거를 남긴다.
`scope=disposable_kubernetes_evaluation_runtime`, `observability_runtime=isolated_compose`,
`production_cutover=false`, `personal_environment_verified=false`를 명시한다. NetworkPolicy 성공은
별도 합성 검사를 통과한 경우에만 `network_policy_enforcement_verified=true`로 기록하며 범위는
`network_policy_scope=single_node_synthetic_chart_ingress_runner_cluster_egress_pod_service_dns`다. 이 결과는 Argo CD 배포·공개 이미지
발행·운영 PVC 인계의 증거가 아니다. 로컬 단위·렌더링 검사만 통과한 상태에서는
**실제 런타임 검증은 최신 SHA CI 대기**다.

평가 Deployment의 rollout이 실패하면 임시 namespace를 정리하기 전에 같은 보고서의
`evaluation_kubernetes_runtime.rollout_failure`에 실패 component·오류 종류, Pod 배치 여부,
init/main 컨테이너의 준비 상태·재시작 횟수·현재/직전 종료 사유와 코드를 남긴다.
Pod 로그와 이벤트는 크기·시간 제한 안에서 읽고, 권한·읽기 전용 파일시스템·DB 스키마·볼륨 마운트·
메모리/디스크 압박·프로브 연결 거부 등의 **고정 진단 코드**만 `signals`에 기록한다.
로그 원문, Pod spec, 환경변수·Secret 값, 이벤트 원문은 artifact에 저장하지 않는다.
진단 조회 자체가 실패하면 `diagnostic_errors`로 구분하고 원래 rollout 오류를 그대로 반환한다.
최초 기동·Prefect 재시작의 240초와 실행기 재기동의 180초 제한, CI 실패 판정,
임시 PVC·태그 정리 경로는 유지한다. 진단 정보가 없거나 일부만 수집됐다고 정상으로 처리하지 않는다.

임시 PVC 정리가 실패하면 `evaluation_kubernetes_runtime.restored_pvc.cleanup_failure`에
실패 단계·오류 종류를 남긴다. 같은 namespace UID·소유권을 확인한 뒤 삭제 진행 여부,
알려진 namespace 정리 조건, 남은 Pod·PVC 개수와 삭제 중·finalizer 보유 개수만 조회한다.
진단은 조회당 최대 10초인 두 번의 읽기로 제한하고, 이름·조건 메시지·finalizer 이름·spec·로그는
저장하지 않는다. 조회 실패는 고정 `diagnosticErrors`로 구분하며 원래 정리 오류를 유지한다.
삭제 재시도·강제 삭제·finalizer 제거와 제한 시간 증가는 수행하지 않는다.

이 경로를 수정한 뒤에는 `test_smoke_evaluation_runtime`의 실패·민감값 비노출·정리 순서 검증과
최신 SHA의 실제 LLMOps CI를 함께 확인한다. 별도 합성 데이터로 수행한 로컬 Prefect 기동 성공은
CI의 전체 Ops 복구·평가 실행·Pod 교체 성공을 대체하지 않는다.

`4103390`의 LLMOps CI에서는 두 평가 Pod의 최초 기동까지 통과했지만, 후속 웹 포트포워드 시작에
실패했다. Core DB 복원 도구가 `core-service`를 replica 0으로 남긴 뒤 평가 런타임 경로가 이를
재개하지 않은 결함을 수정했다. `evaluation_kubernetes_runtime.core_resume`에 재개 결과를 기록하며
실제 전체 통과 여부는 이 수정이 포함된 최신 SHA의 CI로 확인한다. 개인 Core를 자동 재시작하는 기능은 아니다.

2026-10-08 `faf8c9a`의 [LLMOps CI](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37723156467)가
통과했다. 보고서에서 평가 런타임 `PASS`, 기존 완료 이력 3개 복원, 무료 평가와 Pod 교체 후 재평가,
인증 보고서 조회, 원본 저장소 보존, 모델 호출 0회와 정리 완료를 확인했다. 이는 격리된 런타임의
검증 기록이며 개인 환경 전환·이미지 발행이나 이후 Service/DNS·인증 변경의 최신 SHA CI를 대신하지 않는다.

같은 날 `4a99bf2`의 [LLMOps CI](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37729887987)는
Service·DNS를 포함한 접근 통제, PVC 복원, 무료 평가와 Pod 교체 후 재평가까지 통과했지만
마지막 임시 namespace 삭제 단계에서 실패했다. 기존 보고서에는 삭제 실패 원인이 없어
위의 정리 진단을 추가했다. 삭제 지연·finalizer 등을 원인으로 확정하거나 해결됐다고 판단하지 않으며,
새 진단이 포함된 최신 SHA의 전체 실행 결과를 확인해야 한다.

`81c34d5`의 [LLMOps CI](https://github.com/ilil1/SKN34-4th-1Team/actions/runs/37739740166)는 통과했다.
artifact에서 평가 런타임 `PASS`, 네트워크 정책 집행 확인, 모델 호출 0회와 `cleanup_complete=true`를
확인했다. 해당 실행에서는 정리 실패가 재현되지 않았으며, 과거 간헐 실패의 원인이 해결됐다는 뜻은 아니다.

Kubernetes 1.36의 이미지 자격 증명 검증은 이미지 ID 외에 저장소 이름별 pull 기록도 확인한다.
복원 helper가 받은 Prefect 이미지를 `govbiz/prefect:...`로 바꾸면 CRI에 이미지가 있어도 새 저장소의
기록이 없어 `Never` 정책에서 `ErrImageNeverPull`이 발생할 수 있다
([Kubelet pull 기록 처리](https://github.com/kubernetes/kubernetes/blob/v1.36.4/pkg/kubelet/images/pullmanager/image_pull_manager.go),
[Never 정책 처리](https://github.com/kubernetes/kubernetes/blob/v1.36.4/pkg/kubelet/images/image_manager.go)).
원본 digest 참조를 보존해 이 불일치를 방지한다. Kubelet의 검증 설정·기록과 rollout 제한은 변경하지 않는다.

## 후속 완료 기준

1. **다음 실제 이전은 Langfuse:** 평가 PVC·Ops DB의 새 백업과 격리 복원은 위 기록대로 완료했다.
   남은 운영 복구 범위는 주기 실행·별도 보관 위치, 전체 Argo 설정·Secret 복구와
   Compose 전용 진단·중지 계획의 전환이다. 이 과제를 이유로 Langfuse 이전을 계속 미루지 않는다.
2. **Langfuse 실제 이전:** 웹·worker·PostgreSQL·ClickHouse·Redis·객체 저장소의 데이터를 보존해
   Kubernetes로 옮긴다. 실행기의 Langfuse 주소·정책을 내부 Service로 전환하고, 점수 저장과
   재조회를 확인한 후 기존 Compose 관측 서비스를 중지한다.
3. **남은 배포 구성:** 배포용 웹, 외부 접근·TLS, 운영용 데이터·검색·캐시 구성과 재시작 후 복구를
   완성한다. 로컬 Vite·Windows/WSL 포워딩·단일 kind 노드에 의존한 결과를 최종 배포로 계산하지 않는다.
4. **실행 중 응답 지연:** 이번 무료 평가 중 발생한 Langfuse 점수 조회와 관리 목록의 시간 초과를
   실제 자원 사용·응답 시간으로 조사한다. 실패를 숨기거나 시간 제한만 늘려 정상으로 처리하지 않는다.
5. 새 코드의 필수 CI를 최신 커밋에서 확인하고, 기존 Compose 볼륨은 별도의 보존·복구 판단 전까지
   유지한다. 이전 단계의 이미지·테스트 성공을 새 코드의 전체 CI 성공으로 표시하지 않는다.
