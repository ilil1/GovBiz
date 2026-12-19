# 이미지 발행과 배포의 현재 경계


로컬 업무 서비스의 배포 설정은 발행 대상 커밋의 [Kustomize Base](../applications/base/), [로컬 Overlay](../applications/overlays/local/), [통합 테스트 Overlay](../applications/overlays/integration-test/)와 [실행 설정](../scripts/smoke/config/)에서 읽는다. 필요한 파일이 없으면 발행을 중단한다. 다른 커밋이나 로컬 작업 트리에서 설정을 보충하지 않는다.

별도 `deploy/fork` 브랜치와 배포 PR 절차는 사용자 요청으로 제거했다.
현재 흐름은 `skn-* → main 개발 PR → 필수 CI → 검증된 이미지 발행`이다.
배포용 PR이나 추가 리뷰 승인은 요구하지 않는다.

`MSA image candidates`의 CI gate·이미지 출처·digest·receipt 검증은 유지한다.
`MSA_RELEASE_ENABLED`로 이미지 발행을 제어한다.
자동 배포는 [로컬 배포 태그와 Argo CD](local-auto-sync.md)를 사용한다.
자세한 적용 상태는 [배포 PR 제거 기록](deployment-candidates.md)을 참고한다.

## 클러스터 적용 없이 공개 이미지 검증

기존 개발 환경을 유지한 채 공개 이미지의 발행 증거만 확인하려면 저장소 루트에서 실행한다.
Python 3.13·Git·kubectl 1.36과 [GitOps Python 의존성](../scripts/requirements.txt),
해당 포크의 CI·Actions artifact를 읽을 수 있는 `gh` 로그인이 필요하다.
Docker·kind·kubeconfig나 `fork_cluster.py init`은 필요하지 않다.

```bash
gh auth status
python -B infrastructure/gitops/scripts/release/deployment.py verify-public
```

검증 대상은 `origin`의 기본 브랜치이며 현재 작업 브랜치의 로컬 수정은 사용하지 않는다.
기본 브랜치를 별도로 지정해야 할 때는 `--branch main`을 사용한다.
kubectl 1.36 계열의 Kustomize로 검증한 소스 커밋의 Base와 설정만 렌더링한다.
데이터 저장소 설치와 차트 검증에는 별도로 Helm 4.3.0이 필요하다.

검증 순서는 `현재 소스·필수 CI → 네 receipt와 Git tree → 동일 소스 Kustomize 정책
→ 네 digest의 익명 manifest HEAD → 소스·CI·발행 run·artifact 재확인`이다.
공개 receipt만 허용하며, 비공개·v1 receipt는 PAT 입력으로 우회하지 않는다.
GHCR에서는 익명 scoped token으로 manifest를 조회하므로 개인 PAT나 Kubernetes Secret을 읽지 않는다.

성공 시 종료 코드 `0`과 `msa-publication-check-v1` JSON을 출력한다.
`sourceSha`, `publisherRunId`, `images`에 검증한 대상을 기록하고,
`receiptsVerified`, `kustomizePolicyVerified`, `registryManifestsVerified`를 `true`로 표시한다.
이미지 레이어 다운로드·실행·내용 검사는 하지 않으므로 `layersDownloaded: false`,
실제 배포나 서비스 상태를 확인하지 않으므로 `clusterVerified: false`를 유지한다.
manifest 조회 성공만으로 전체 pull·서비스 기동·Argo 동기화 완료로 판단하지 않는다.

검증 실패 시 종료 코드 `1`, `status: BLOCKED`와 안전한 사유·제한된 진단 정보를 출력한다.
`publication_not_available`은 완전한 발행 증거가 아직 없다는 뜻이며,
`required_source_checks_not_verified`는 필수 소스 검증이 충족되지 않았다는 뜻이다.
검증 중 변경이 감지되면 `source_not_current`, `publication_changed`, `ci_evidence_changed`로 중단한다.
기타 오류는 `verification_failed`이며 원본 예외·인증 정보는 JSON에 넣지 않는다.
최신 발행이 실행 중이거나 실패한 경우 과거의 성공 이미지를 대신 사용하지 않는다.

`publication_not_available`, `source_not_current`, `required_source_checks_not_verified`로
차단되면 현재 기본 브랜치를 다시 조회해 `publicationBlocker`를 추가한다.
발행 워크플로가 초록색이어도 필수 CI gate에서 이미지 발행이 건너뛰어질 수 있으므로,
워크플로 성공을 receipt 발행 성공으로 해석하지 않는다.

| `publicationBlocker.stage` | 의미와 다음 확인 |
|---|---|
| `upstream` | 원본 저장소의 최신 병합 내용과 일치하지 않음. 기존 원본 병합 검증 조건 확인 |
| `required_ci` | 현재 SHA의 필수 CI를 확인하지 못함. `workflow`에 표시한 워크플로의 최신 push 실행·필수 job 확인 |
| `publication` | 소스 검사는 통과했지만 이번 실행에서는 검증된 현재 발행본을 얻지 못함. 이미지·receipt 발행 결과 확인 |
| `source` | 진단 도중 기본 브랜치가 변경됨. `status: UNKNOWN`, `reason: source_changed`로 진단 결과 폐기 |
| `unknown` | API 오류·확인 불가 응답 등으로 진단 실패. 인증·연결을 확인한 뒤 명령 재실행 |

CI 사유는 `ci_run_missing`, `ci_run_not_successful_or_untrusted`,
`ci_jobs_not_successful_or_incomplete`, `ci_run_changed`로 구분한다. 실행 중·실패·출처 불일치는
성공으로 취급하지 않으며, 진단은 첫 번째 충족되지 않은 검사만 보여준다.
확인 중 브랜치가 유지됐을 때만 `observedSourceSha`를 기록한다. 이는 검증된 이미지의 `sourceSha`가 아니다.
`advisoryOnly: true`를 유지하며 진단 성공·실패와 관계없이 원래 오류·종료 코드 1·배포 차단을 보존한다.
API 응답·원본 예외·인증값은 출력하지 않고, CI·발행을 재실행하거나 과거 이미지를 대신 사용하지 않는다.
동일 진단은 공개 발행 검증까지 도달한 `plan-gitops`와 `review-published-runtime`에도 적용한다.
기존 런타임 충돌로 먼저 중단된 계획에는 불필요한 GitHub 진단을 추가하지 않는다.

클러스터·DB·Secret·원격 Git·작업 파일·index·브랜치를 변경하지 않는다.
로컬에 소스 Git 객체가 없으면 `origin`에서 해당 SHA만 fetch할 수 있다.
검증 결과는 실행 시점의 증거이며 이후 배포를 승인하거나 미래의 상태를 보장하지 않는다.
예전 `bootstrap`, `prepare`, `propose`, `check` 배포 PR 명령은 계속 비활성 상태다.

## 실제 배포 없이 고정된 Argo 입력 준비

공개 이미지 검증을 통과한 소스의 Argo 구성을 확인하려면 다음 명령을 사용한다.
`verify-public`과 같은 Python·Git·kubectl·`gh` 환경이 필요하다.

```bash
python -B infrastructure/gitops/scripts/release/deployment.py plan-gitops
```

`--branch`와 `--helm` 옵션은 `verify-public`과 같다. 실행 흐름은
`최신 소스·필수 CI → 공개 receipt·Kustomize 정책·익명 manifest 검증 → 변경 여부 재확인 → Argo 계획 JSON`
이다. 실패하면 종료 코드 1과 `BLOCKED`를 반환하고 일부 Application을 출력하지 않는다.
기존 `verify-public`의 출력 계약과 과거 배포 PR 명령의 비활성 상태는 유지한다.

성공한 `msa-gitops-plan-v1` 보고서는 `status: PLANNED`와 다음을 포함한다.

- `resources`: AppProject 1개와 서비스별 Application 4개. Base의 `targetRevision`은 검증한
  전체 소스 SHA로 고정하고, 발행 receipt와 설정으로 생성한 패치를 `spec.source.kustomize.patches`에 넣는다.
  이후 `main` 병합을 따라가거나 소스 커밋에 남아 있는 과거 이미지 values를 다시 읽지 않는다.
- 네 서비스 이미지 digest, 발행 run ID, Argo 리소스와 서비스별 렌더링 결과의 SHA-256.
  해시는 비교용이며 전자서명이나 배포 승인이 아니다.
- 자동 동기화·prune·self-heal 비활성, 자동 재시도 0회. 기존 서비스 namespace와
  Deployment·Service·Ops migration Job 범위만 허용하고 DB·PVC·Secret 관리 권한은 추가하지 않는다.
- `clusterVerified`, `existingRuntimeVerified`, `deploymentAuthorized`, `layersDownloaded`는 모두
  `false`. 기본 실행은 클러스터·로컬 state·Secret에 접근하지 않으며 원격 Git 변경이나 파일 저장도 하지 않는다.
  필요한 Git 객체 fetch와 임시 Kustomize 렌더링은 기존 공개 검증 경로와 같다.

이는 **현재 개인 환경에 즉시 적용할 전환 파일이 아니라, 발행된 기본 서비스 구성의 검토용 계획**이다.
개인 Ops↔Compose 연결 설정·Secret 존재·Argo 리소스 추적 설정·기존 DB 호환성은 검사하지 않는다.
Argo 설치·Application 적용·sync·원본 migration·런타임 교체 기능은 이번 명령에 없다.
자동 동기화를 꺼도 나중에 사람이 sync하면 Ops PreSync migration Job이 실행될 수 있다.
실제 전환 때에는 최신 검증과 [개인 환경 전환 절차](../../../docs/ops-upgrade-runbook.md)를
수행하고 현재 실행 설정과의 차이를 확인해야 한다. 준비 결과를 재사용 가능한 배포 승인서로 쓰지 않는다.

무료 회귀 테스트는 kubectl kustomize로 각 Application의 고정 Base와 패치를 렌더링해
발행 검증 결과와 비교하고, 공개 검증 실패·소스 불일치·원격 변경 없음도 확인한다.
Infra CI의 기존 `test_*.py` 검색에 포함되며 실제 Argo controller 동작 검증은 별도다.

### 개인 환경의 연동 설정 충돌 먼저 확인하기

개인 WSL/kind 환경에서는 `--state-dir`을 지정해 공개 이미지 조회 전에 기존 연동 설정을
읽기 전용으로 점검할 수 있다. 이 옵션은 `plan-gitops`에서만 허용한다.

```bash
# WSL의 기존 Linux Python 환경에서 실행한다.
python3 -B infrastructure/gitops/scripts/release/deployment.py plan-gitops \
  --branch main --state-dir "$OPS_STATE_DIR"
```

전용 loopback 클러스터·소유권을 확인하고, 로컬 연결 기록 및 Core·Catalog·AI·Ops Deployment·Service를 읽는다.
dev 모드에서는 기존처럼 Argo Application이 없어야 한다. 이미 GitOps로 전환한 환경도 읽기 전용으로
점검할 수 있지만, 전용 AppProject와 네 Application이 다음 조건을 모두 만족해야 한다.

- 프로젝트의 저장소·배포 대상·리소스 권한이 전용 포크 정책과 일치한다.
- 네 Application의 저장소·Base·대상 namespace·Kustomize 패치가 일치하고,
  source는 커밋 SHA로 고정되어 있다. 다중 source와 별도 Helm override는 허용하지 않는다.
- 자동 동기화·prune·self-heal이 꺼져 있고 재시도는 0이다. 대기 중 operation이 없으며,
  마지막 operation은 `Succeeded`, 현재 상태는 해당 SHA의 `Synced`·`Healthy`여야 한다.
- 관찰 전후 프로젝트·Application의 UID·spec 지문이 같아야 한다. 변경·교체·삭제 중이거나
  동기화가 진행 중이면 설정을 준비 호출자에게 넘기기 전에 실패한다.

GitOps 관찰 결과는 `argoObservation`에 UID·source SHA·spec 지문만 기록한다. 현재 Application의
설정값은 보고서에 포함하지 않으며, 이 검사가 다음 후보의 CI·공개 이미지 검증을 대신하지 않는다.
개인 설정 기록이 없어도 각 서비스의 현재 환경변수를 비교하며, 여덟 리소스 중 하나라도 조회할 수 없으면 실패한다.
현재 Base·서비스별 values를 메모리에
캡처하고 임시 경로에서 렌더링한 Deployment·Service를 기준으로 삼는다. 임시 파일은 성공·실패 시 제거하며,
이 렌더링은 클러스터·DB·Secret을 변경하거나 migration Job을 실행하지 않는다.
Secret 값·환경변수 값은 보고서에 출력하지 않는다. 다음 충돌은 종료 코드 1과
`reason: runtime_transition_required`, `runtimePreflight.status: BLOCKED`로 반환한다.

| 차단 코드 | 필요한 확인 |
|---|---|
| `local_integration_profile` | 기본 Argo values에 포함되지 않은 개인 연동 설정의 보존 방법 |
| `local_development_images` | 개발 이미지 override의 명시적인 정리·전환 |
| `connected_or_unverified_ops` | Ops 활성화·브리지 기록 또는 Prefect 연결과 최초 migration 절차 |
| `ops_container_layout_differs` | 기본 계획에 없는 `ops-sync` 등 컨테이너 구성의 보존 방법 |
| `ops_environment_differs` | Ops 기본 환경과 다른 환경변수·Secret 참조의 변경·추가·누락 검토 |
| `ops_env_from_uninspected` | `envFrom`으로 주입된 설정의 별도 검토; Secret·ConfigMap 값은 조회하지 않음 |
| `service_container_layout_differs` | Core·Catalog·AI의 추가·누락된 컨테이너 구성 검토 |
| `service_environment_differs` | Core·Catalog·AI 기본 환경 대비 환경변수·Secret 참조의 변경·추가·누락 검토 |
| `service_env_from_uninspected` | Core·Catalog·AI 컨테이너의 `envFrom` 주입 별도 검토 |
| `service_execution_or_storage_differs` | 네 서비스의 저장소·실행 명령·초기화 컨테이너·복제 수·배포 전략 차이 검토 |
| `service_runtime_policy_differs` | 네 서비스의 probe·자원·보안·서비스 계정·DNS·컨테이너 포트·lifecycle·노드 배치 선언 차이 검토 |
| `service_routing_differs` | 네 Service의 선언 차이, Deployment selector·Pod 라벨 차이, Pod 선택·이름 기반 targetPort 연결 오류 검토 |

`runtimePreflight.preservationReview`에는 전환 때 검토할 항목을 값 없이 제공한다.

- `integrationFeatures`, `modelSettingNames`: 검증된 개인 설정에 기록된 기능과 모델 설정 키 이름.
  기능 연결의 정상 동작을 증명하지 않으며 실제 Deployment 설정 차이는 `serviceReviews`에서 확인한다.
- `containers`: Ops 기본 구성에 없는 컨테이너와 누락된 기본 컨테이너 이름.
- `environmentChanges`: `ops-service`·`ops-sync` 각각의 `changed`, `runtimeOnly`, `missing` 이름 목록.
  각 컨테이너를 같은 Ops 기본 환경과 비교한다. 변수 순서는 무시하지만 중복 이름·모호한 주입 형식은 거절한다.
  Secret 참조 대상이 달라져도 변수 이름만 표시하고 값·Secret 이름·key는 출력하지 않는다.
- `uninspectedEnvFrom`: 주입 내용을 확인하지 않은 컨테이너 이름. 참조를 따라가 값을 읽지 않는다.
- `serviceReviews`: Core·Catalog·AI의 서비스 이름별 비교 결과. 각각 `containers`, `environmentChanges`,
  `uninspectedEnvFrom`, `reference`, `referenceSha256`을 포함한다. 추가 컨테이너의 환경변수는 비교하지
  않고 구성 차이로 차단하며, 기본 서비스 컨테이너가 누락돼도 차단한다. 기존 Ops 필드 위치는 유지한다.
- `connectionRecordConflict`: 활성화·브리지 기록의 Compose 프로젝트가 서로 다른지 표시.
  프로젝트 이름·주소·인증값은 보고서에 포함하지 않는다.
- `runtimeReviews`: 네 서비스별 `changedFields` 목록. `replicas`, `strategy`, `volumes`, `initContainers`와
  기본 서비스 컨테이너의 `command`, `args`, `volumeMounts`, `volumeDevices`를 비교한다.
  명령 인수·경로·PVC 이름·init container 설정값은 출력하지 않고 차이가 있는 필드 이름만 표시한다.
  볼륨·마운트 순서 차이는 무시하고 중복된 볼륨 이름은 거절한다. 추가 컨테이너는 기존 구성 차이로 차단한다.
- `chartSha256`: 캡처한 Base 파일 경로와 내용 해시로 계산한 비교 기준 지문.
  서비스별 values의 `referenceSha256`과 함께 사용하며 서명이나 배포 승인이 아니다.
- `policyReviews`: 네 서비스별 `changedFields` 목록. 다음 선언을 같은 Kustomize 기준과 비교한다.
  - Pod: `securityContext`, `automountServiceAccountToken`, `serviceAccountName` 및 기존 `serviceAccount`,
    `hostNetwork`, `hostPID`, `hostIPC`, `shareProcessNamespace`, `dnsPolicy`, `dnsConfig`, `hostAliases`,
    `terminationGracePeriodSeconds`, `resources`.
  - 배치 선언: `nodeSelector`, `nodeName`, `affinity`, `tolerations`, `topologySpreadConstraints`,
    `schedulerName`, `schedulingGates`, `priorityClassName`, `priority`, `preemptionPolicy`,
    `runtimeClassName`, `resourceClaims`. 노드·라벨·taint·클래스·claim 이름과 값은 출력하지 않는다.
  - 기본 서비스 컨테이너: 세 probe, `resources`, `securityContext`, `ports`, `lifecycle`.
  - probe 헤더·handler 명령·DNS 주소·계정 이름 등 값은 출력하지 않는다. 삭제된 probe·필수 보안 설정과
    누락된 자원 요청/한도도 차이로 처리한다. 추가 컨테이너는 기존 구성 차이로 차단한다.
- `networkReviews`: 네 서비스별 `changedFields`와 `routingErrors` 목록.
  - Service의 `selector`, `ports`(targetPort·protocol 포함), `type`, headless 여부, IP family 정책,
    session affinity, 트래픽 정책, 외부 주소 및 LoadBalancer 설정을 같은 Kustomize 기준과 비교한다.
    Deployment의 `spec.selector`와 Pod template 라벨 차이도 고정된 필드명으로 표시한다.
  - Service selector가 비어 있거나 Pod template 라벨을 선택하지 못하면
    `selector_does_not_match_pod`를 기록한다. 이름 기반 targetPort와 같은 protocol의 포트가
    일반 컨테이너에 정확히 하나 없으면 `named_target_port_unresolved_or_ambiguous`로 차단한다.
    숫자 targetPort에는 containerPort 선언을 강제하지 않는다.
  - selector 값·주소·포트 값은 출력하지 않는다. 미지의 Service spec 필드가 달라지면 값이나 이름을
    노출하지 않고 `service.otherFields`로 차단한다. 포트 순서는 무시하되 중복 항목을 덮어쓰지 않는다.

probe 비교는 [Kubernetes 1.36의 기본값 처리](https://github.com/kubernetes/kubernetes/blob/v1.36.0/pkg/apis/core/v1/defaults.go)를
반영한다. 생략된 probe 시간·횟수, HTTP scheme·path와 명시된 기본값을 같은 것으로 비교하며,
알 수 없는 probe 필드를 삭제해 무시하지 않는다. 포트 목록 순서와 기본 `TCP` 표기도 구분하지 않는다.
자원 비교는 [Kubernetes 수량 표기](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/)의
SI·이진·지수 표기를 유리수로 바꿔 `100m=0.1`, `1Gi=1024Mi`를 정확히 비교한다.
요청과 한도는 별도로 유지하며, 알 수 없는 표기·비유한 값·지원 범위 밖 수량은 `UNKNOWN`으로 실패한다.
이 비교는 API의 수량 반올림·범위 보정이나 admission 검증 전체를 재현하지 않는다.

배치 선언 비교는 Deployment의 Pod template만 읽으며 Node·PriorityClass·RuntimeClass·ResourceClaim을
조회하지 않는다. [Kubernetes 1.36의 PodSpec 기본값](https://github.com/kubernetes/kubernetes/blob/v1.36.0/pkg/apis/core/v1/defaults.go)에
따라 생략되거나 빈 `schedulerName`은 `default-scheduler`와 같은 것으로 비교한다.
[Toleration API 계약](https://github.com/kubernetes/kubernetes/blob/v1.36.0/staging/src/k8s.io/api/core/v1/types.go)의
기본 `operator: Equal`과 빈 key·value·effect를 정규화하되, `tolerationSeconds: 0`과 무기한은 구분한다.
toleration·배치 분산·gate·claim의 최상위 목록 순서는 무시하고 중복 항목과 알려지지 않은 하위 필드는
유지한다. affinity 등 중첩 조건은 그대로 비교하므로 논리적으로 같은 조건의 표현 차이도 검토 대상으로 남을 수 있다.
PriorityClass·RuntimeClass admission이 채우는 값을 추측하지 않으며, 목록 형식을 읽을 수 없으면 검사에 실패한다.
이 비교는 실제 노드 배치·용량·taint 수용·클래스/claim 존재 여부나 Pending 해소를 증명하지 않는다.

Service 비교에는 [Kubernetes Service 기본 동작](https://kubernetes.io/docs/concepts/services-networking/service/)의
`ClusterIP`, `TCP`, 생략된 targetPort, session affinity·트래픽 정책 등의 기본값을 반영한다.
Base에 없는 자동 할당 `clusterIP`·`clusterIPs`·`ipFamilies`는 값 비교에서 제외하지만
headless 모드와 `ipFamilyPolicy` 변경은 차단한다. Base가 주소·family를 명시하면 해당 값도 비교한다.
Service metadata의 annotation·label, EndpointSlice, 실제 Pod·프로세스·통신 상태는 이 검사 범위에 없다.
현재 EndpointSlice·Pod 연결 대상은 별도 [읽기 전용 진단](../../../docs/local-fork-development.md#kubernetes-service의-실제-연결-대상-확인)의
`fork_cluster.py status --json --network-details`로 확인한다. 해당 진단이 통과해도 전환 충돌을 해제하거나 배포를 승인하지 않는다.

비교 기준은 **현재 checkout의 로컬 Overlay, `applications/overlays/integration-test`와 `scripts/smoke/config`에서 구성한 기본 환경**이다.
Ops는 `reference: checkout_portfolio_ops_defaults`, 나머지는 `checkout_portfolio_service_defaults`와
각 파일의 SHA-256을 기록한다. `runtimePreflight.inspectedServices`에 검사한 네 서비스를 표시하고,
`scope: local_overrides_and_service_runtime`으로 비교 범위를 구분한다.
네 Deployment와 네 Service의 종류·식별자·resourceVersion·spec과 Base·values 파일을 다시 읽어 검사 도중 변경도 거절한다.
Kustomize 실행 실패, 서비스별 Deployment·Service 누락·중복·다른 namespace, 렌더링 결과와 기본 환경의 불일치도
`UNKNOWN`으로 실패하며 계획을 출력하지 않는다.
이 비교를 최신 공개 이미지·발행된 Base와의 전체 차이 검증으로 해석하지 않는다.
`configurationValuesIncluded=false`, `overlayGenerated=false`를 유지하며 기존 설정을 Argo values로
자동 복사하지 않는다. 표시된 차이가 모두 유지해야 할 설정이라는 뜻도 아니므로 항목별로 검토한다.

활성화 기록이 없어도 실제 `PREFECT_API_URL`이 비활성 기본값과 다르거나 확인 불가이면 차단한다.
검사 전후 Deployment·Service 식별자·설정·로컬 기록이 달라지거나 소유권·조회에 실패하면
`runtimePreflight.status: UNKNOWN`으로 실패하고 계획을 출력하지 않는다. 파일 삭제나 연결 해제는 하지 않는다.

충돌이 없을 때의 `NO_LOCAL_OVERRIDES`는 **이 검사 범위에서 기본 구성과 충돌하는 기록이 없다는 뜻**이다.
그 뒤에도 동일한 소스 CI·공개 발행 검증을 통과해야 계획이 생성된다. Docker·Compose 컨테이너 상태,
Secret 존재·키·DB schema, 이미지·NetworkPolicy 설정의 기준 차이, 실제 노드 배치 가능 여부, Service의 실제 통신·EndpointSlice 상태,
실제 probe 성공·자원 사용량·RBAC 권한·PVC 데이터·마운트 동작·관리자 인증이나 Argo 기동을 검증하지 않으며
`existingRuntimeVerified=false`를 유지한다. 실제 적용 전에는 전체 전환 절차가 필요하다.

### 현재 연결 설정을 Kustomize로 재현해 보기

기본 환경과 차이가 있다면 다음 옵션으로 현재 환경변수·Secret 참조와 Ops sync 구성을
임시 values에 반영해 같은 checkout의 Base로 렌더링할 수 있다.

```bash
python3 -B infrastructure/gitops/scripts/release/deployment.py plan-gitops \
  --branch main --state-dir "$OPS_STATE_DIR" --review-preservation
```

`runtimePreflight.preservationReview.helmPreservation`은 네 서비스의 환경변수와 Ops API/sync의
동일 환경을 재현한 뒤 실행·저장소·probe·자원·보안·노드 배치·Service 선언을 다시 비교한다. RabbitMQ 큐,
개인 관리자 로그인, Compose Prefect 연결을 기본값으로 덮지 않고 표현할 수 있는지
검토하는 단계다. Secret의 실제 값은 조회하지 않는다. 추가·누락된 컨테이너, `envFrom`, 평문
비밀번호·토큰, Base가 표현할 수 없는 참조, API와 다른 sync 환경·이미지는 재현 대상으로 인정하지 않는다.
sync의 명령·마운트·보안·자원 차이도 비교하므로 컨테이너 이름만 같다고 일치로 처리하지 않는다.

- `MATCHES_INSPECTED_FIELDS`: 비교한 필드를 현재 Base로 재현할 수 있음. 최신 발행 Base와의
  호환성, 이미지·Secret 존재·DB schema·외부 연결·실제 노드 배치 가능 여부·NetworkPolicy·실제 통신은 별도 검증이다.
- `BLOCKED`: 지원하지 않는 주입/컨테이너 구성이 있거나 렌더링 후에도 비교 필드에 차이가 있음.
- `UNKNOWN`: Kustomize 실행·렌더링 결과 비교를 완료하지 못함. 외부 오류 본문은 출력하지 않는다.

재현이 실패하거나 확인 불가이면 `preservation_not_verified`도 차단 목록에 추가한다.
기본 환경과 차이가 없더라도 요청한 재현 검사를 완료하지 못하면 공개 발행 검증·Argo 계획으로
넘어가지 않는다. `UNKNOWN`은 상위 `runtimePreflight.status`에도 반영한다.

보고서에는 상태·고정된 사유·차이 필드명만 포함한다. values는 임시 디렉터리에서만 사용하고 제거하며
출력·영구 저장·Argo 반영을 하지 않는다. 점검 전후 기존 리소스·Base·로컬 기록의 변경도 재확인한다.
재현에 성공해도 기존 `runtime_transition_required`와 차단 목록은 유지된다. 공개 이미지·migration·
백업·실제 전환 검증을 대신하지 않으며, `--state-dir` 없는 계획이나 `verify-public`에는 사용할 수 없다.

### 검증된 공개 발행본으로 기존 연결 설정 비교하기

작업 폴더의 Base가 아닌 실제 공개 발행본을 기준으로 비교하려면 별도 읽기 전용 명령을 사용한다.

```bash
python3 -B infrastructure/gitops/scripts/release/deployment.py review-published-runtime \
  --branch main --state-dir "$OPS_STATE_DIR"
```

1. `verify-public`과 같은 최신 소스·필수 CI·공개 receipt·Kustomize 정책·익명 manifest 검증을 먼저 수행한다.
   확인할 수 있는 발행본이 없으면 Kubernetes를 조회하기 전에 차단한다. 과거 성공 발행본으로 대체하지 않는다.
2. 검증된 커밋의 Base와 발행 정보가 반영된 공통 설정으로 현재 환경변수·Secret 참조·
   Ops sync 재현 검사를 수행한다. 작업 폴더의 Base·portfolio values로 대체하지 않는다.
3. 발행 검증과 최신 필수 CI 확인을 다시 수행하고 소스 SHA·publisher·receipt·캡처한 파일을 비교한다.
   발행본이 바뀌거나 재검증에 실패하면 런타임 관찰 결과를 버리고 `BLOCKED`로 종료한다.

보고서 schema는 `msa-published-runtime-review-v1`이며 비교 기준은 `referenceScope: verified_publication`이다.
전후 검증을 모두 마쳤을 때만 `publishedReferenceVerified: true`, `sourceSha`, `publisherRunId`와
`runtimePreflight` 결과를 함께 제공한다. 서비스별 `reference`도 `verified_publication_ops_defaults`
또는 `verified_publication_service_defaults`로 구분하며 values·Base 지문을 유지한다.

현재 환경에 전환 차단 항목이 있으면 Kustomize 재현에 성공해도 종료 코드 1과 `runtime_transition_required`를
유지한다. 차단 항목이 없으면 `REVIEWED`와 종료 코드 0을 반환하지만 Application이나 values를 출력하지
않고 자동 동기화·배포를 승인하지 않는다. `publishedReferenceVerified`는 **비교에 사용한 발행본**의 검증이며
실행 중 이미지의 교체, Secret·DB·Compose 연결 정상, 백업·migration 완료를 의미하지 않는다.
발행 기준 파일은 임시 렌더링에만 쓰고 기존 state·브랜치·작업 파일은 바꾸지 않는다.
소스 Git 객체가 없다면 검증된 SHA를 `origin`에서 fetch할 수 있다.

이 명령에는 `--state-dir`가 필수이며 재현 검사를 항상 수행하므로 `--review-preservation`을 함께 지정하지 않는다.

### 기존 환경의 비공개 전환 파일 준비

`review-published-runtime`은 값이 없는 비교 보고서만 출력한다. 기존 RabbitMQ·개인 로그인·
Compose Prefect 연결을 보존한 실제 Argo 입력을 검토하려면 다음 명령을 사용한다.
Windows에서는 기존 state가 있는 WSL Linux 파일시스템에서 실행한다.

```bash
python3 -B infrastructure/gitops/scripts/argocd/gitops_transition.py \
  --branch main --state-dir "$OPS_STATE_DIR" \
  --output-name gitops-transition-review-01
```

실행 흐름은 **현재 공개 발행 검증 → 기존 환경 관찰·Kustomize 재현 → 전환 입력 렌더링 →
공개 발행 재검증 → 개인 파일 저장**이다. 원격 저장소·PR·클러스터·DB·Compose를 변경하지 않는다.
dev 환경의 최초 인계와 위 조건을 만족하는 기존 GitOps 환경의 다음 후보 준비를 지원한다.

- 같은 SHA의 필수 CI·receipt·익명 manifest·발행 Base 검증을 먼저 통과해야 한다. 과거 발행본이나
  현재 checkout의 Base로 대체하지 않는다. 마지막 검증에서 발행본이 달라지거나 최신 필수 CI를
  재확인하지 못하면 파일을 저장하지 않는다.
- 네 서비스의 환경변수·Secret 참조와 Ops sync만 보존한다. 이미지 digest, migration, 저장소,
  probe·자원·보안·Service·배치 설정은 발행본 기준을 유지하며 기존 선언과 재현 결과가 달라지면 거절한다.
  `envFrom`, 지원하지 않는 Secret 참조·컨테이너, 자격증명 이름으로 식별된 평문 주입,
  연결 기록 충돌, 개발 이미지 override, 알 수 없는 차단 항목도 파일 생성 대상이 아니다.
- kubectl kustomize로 렌더링한다. 앱·sync·migration의 이미지와
  환경 일치, 서비스별 Secret 경계, Ops PreSync Job을 다시 검사한다. 기존 개인 연동을 보존하므로
  공유 bootstrap의 모든 기능 비활성 정책을 통과했다고 표시하지 않는다.
- 저장 위치는 `$OPS_STATE_DIR/<output-name>/transition.json`이며 새 `gitops-transition-...` 이름만
  허용한다. 디렉터리는 `0700`, 파일은 `0600`으로 만들고 Git 제외 파일도 함께 둔다.
  기존 경로를 덮어쓰지 않으며 저장 실패 시 이번에 생성한 불완전 파일만 제거한다.
  파일에는 개인 주소·로그인 이메일 등 설정이 포함될 수 있으므로 공개 이슈·Git에 올리지 않는다.
  Secret 리소스의 값은 조회하지 않고 참조만 유지한다. 표준 출력에는 설정값을 포함하지 않는다.

파일 schema는 `msa-gitops-transition-v1`, 상태는 `PREPARED_NOT_APPLIED`다. 고정 SHA와 digest,
AppProject·Application, 실제 렌더링 리소스, 파일 내 리소스 지문, 원래 전환 차단 항목과
`pendingChecks`를 함께 기록한다. 지문은 서명이나 배포 승인이 아니다.
기존 Argo 환경은 `runtimePreflight.argoObservation`을 저장하고 수동 갱신을
`manual_argo_update`로 남긴다. dev 환경의 최초 인계는 `manual_argo_handoff`를 유지한다.
자동 동기화·prune·self-heal은 꺼져 있고 자동 재시도는 0이며 sync operation은 생성하지 않는다.
`deploymentAuthorized=false`, `existingRuntimeVerified=false`를 유지한다.

종료 코드 0은 **전환 파일 생성 성공만** 의미한다. 기존 `plan-gitops`와
`review-published-runtime`의 차단 동작은 그대로다. 파일을 적용하는 명령은 아직 제공하지 않는다.
실제 전환 시에는 소스·CI·발행본과 현재 환경을 다시 확인하고 최신 백업·복원, Ops writer 중지와
migration, Secret·외부 연결 확인, Argo 인계, 관리자 로그인·무료 평가 및 복구 검증을 완료해야 한다.
생성 후 환경이 바뀔 수 있으므로 이 파일을 재사용 가능한 실행 승인으로 취급하지 않는다.

Infra CI의 `kubernetes-manifests` 작업은 `test_*.py` 검색으로 `test_gitops_transition.py`도 실행한다.
관련 무료 로컬 검증은 다음과 같다. 실제 Argo 설치·동기화·DB migration 검증은 포함하지 않는다.

```bash
cd infrastructure/gitops/scripts
python3 -B -m unittest test_gitops_transition test_gitops_runtime test_gitops_preservation test_published_runtime
```

### 저장된 전환 파일 재검증

전환 파일을 생성한 뒤 소스·이미지 발행본·기존 환경이 바뀌었는지 확인하려면 같은 이름에
`--verify`를 지정한다. 기본 생성 명령은 기존 경로 덮어쓰기를 계속 거절한다.

```bash
python3 -B infrastructure/gitops/scripts/argocd/gitops_transition.py --verify \
  --branch main --state-dir "$OPS_STATE_DIR" \
  --output-name gitops-transition-review-01
```

실행 흐름은 **비공개 파일 읽기 → 저장소·state 식별자 확인 → 최신 공개 발행 검증 →
현재 환경 관찰·Kustomize 재현 → 발행 재검증 → 파일 전체 대조 → state·파일 재확인**이다.
저장된 `PASS` 표시나 리소스 지문만으로 통과시키지 않으며, 파일에서 읽은 설정으로 GitHub·
Kubernetes 조회 대상을 정하거나 배포 설정을 렌더링하지 않는다. 조회 대상은 현재 `origin`과 소유권을
확인한 state이며, 렌더링 입력은 새로 검증한 발행본과 현재 환경에서만 가져온다.

- 기존 state 내부의 이름으로만 파일을 선택한다. POSIX 소유자·비공개 권한을 확인하고
  심볼릭 링크 디렉터리·파일, 여러 하드 링크, 일반 파일이 아닌 입력을 거절한다.
  생성·읽기 크기는 16 MiB 이하로 제한한다. 중복 JSON 키·비유한 숫자·잘못된 형식도 실패한다.
- 저장소·state·schema·소스 SHA·발행 run·설정·리소스·동기화 정책·미완료 검증 목록을 대조한다.
  리소스를 바꾸고 지문까지 다시 계산해도 새로 생성한 계획과 다르면 거절한다.
  `generatedAt`만 비교에서 제외하며 시간대가 있는 날짜 형식인지 검사한다. 생성 시간은 승인이나
  유효 기간이 아니며, 최신 발행·환경 확인을 대신하지 않는다.
- 파일을 연 시점의 식별자·크기·변경 시간과 내용을 확인하고, 외부 검증 후 파일과 state를 다시
  읽어 교체·수정을 거절한다. 검증에 실패해도 기존 파일을 삭제하거나 최신 내용으로 덮어쓰지 않는다.
- dev 상태에서 저장한 뒤 Argo로 인계했거나, 기존 프로젝트·Application의 UID·source·spec이
  바뀌면 이전 파일은 `plan_comparison`의 `runtime` 변경으로 거절된다. 최신 입력으로 다시
  준비할 때는 새 `--output-name`을 사용한다. 과거 파일을 수정해 현재 상태에 맞추지 않는다.
- 성공 상태는 `REVALIDATED_NOT_APPLIED`, `savedPlanMatched=true`다. 표준 출력은 설정값을
  제외한 요약만 제공하며 파일을 갱신하지 않는다. `deploymentAuthorized=false`,
  `existingRuntimeVerified=false`와 원래 `pendingChecks`를 유지한다.

재검증은 선언된 입력이 현재 관찰과 일치하는지만 확인한다. 실행 중 이미지·Secret 실제 값·DB
상태·백업·외부 연결·실제 트래픽이나 Argo 인계 완료를 증명하지 않는다. 검증 후 환경은 다시
바뀔 수 있으므로 실제 적용 시 재확인해야 하며, 자동 적용 명령은 아직 제공하지 않는다.

관련 무료 테스트는 다음과 같다. Infra CI의 기존 `test_*.py` 검색에도 포함된다.

```bash
cd infrastructure/gitops/scripts
python3 -B -m unittest test_gitops_transition test_gitops_transition_verify
```

### 전환 준비·재검증 실패 진단

생성·재검증 명령은 실패 시 `BLOCKED`와 종료 코드 1을 유지하며 `failureStage`로 중단 단계를
표시한다. 예외 원문·명령 인수·개인 경로·설정값은 진단 JSON에 넣지 않는다.

| `failureStage` | 확인할 작업 |
| --- | --- |
| `repository_identity` | 현재 checkout의 `origin`과 개인 저장소 식별 |
| `output_path_check` / `plan_write` | state 소유권·권한, 새 출력 이름, 파일 저장 가능 여부 |
| `saved_plan_read` / `saved_plan_identity` | 기존 파일의 권한·형식과 저장소·state 일치 여부 |
| `publication_verification` / `publication_revalidation` | 현재 소스의 필수 CI·발행·receipt·공개 이미지 및 전후 일치 여부 |
| `runtime_preservation` | 기존 클러스터 조회와 연결 설정의 Kustomize 재현 |
| `plan_rendering` | 검증된 발행본으로 만든 최종 Argo 입력·렌더링 정책 |
| `plan_comparison` | 저장 파일과 현재 계획의 차이 |
| `state_revalidation` / `saved_plan_revalidation` | 검증 도중 state나 파일이 바뀌었는지 확인 |

`plan_comparison` 실패의 `changedSections`는 `publication`, `runtime`, `argo_resources`,
`rendered_resources`, `safety_contract`, `other_fields` 중 달라진 영역만 표시한다.
알 수 없는 필드도 비교하지만 입력에서 가져온 필드명이나 전후 값은 출력하지 않는다.
생성 시각을 제외한 전체 비교, 누락·`null` 및 불리언·숫자 구분은 유지한다.
차이가 있으면 기존 파일을 수정하지 않고 현재 상태를 검토한 뒤 새 이름으로 다시 생성한다.

외부 명령은 `failureKind: external_command_failed` 또는 `external_command_timeout`으로
구분하고 `externalTool`에는 `gh`, `git`, `helm`, `kubectl`, `unknown` 중 하나만 표시한다.
예를 들어 `publication_verification` + `gh` 실패는 GitHub 조회 도구부터 확인할 근거이며,
Kubernetes나 Docker 장애로 단정하거나 서비스를 재시작할 근거가 아니다.
발행 검증의 GitHub API 호출은 표준 오류를 수집하고 호출당 90초로 제한한다. 명령 전체의
90초 완료를 보장하지 않으며 시간 초과 시 과거 성공 결과로 대체하지 않는다.
기존 `publicationBlocker`는 소스·CI·발행 차단의 참고 진단으로 계속 제공한다.

새 진단은 차단 원인 확인을 돕는 정보이며 배포·재시작·자동 복구 승인이 아니다.
Infra CI의 기존 검색은 `test_transition_diagnostics.py`도 실행한다.

```bash
cd infrastructure/gitops/scripts
python3 -B -m unittest test_gitops_transition test_gitops_transition_verify test_transition_diagnostics test_sync_images
```

## 배포 PR 없이 GHCR 이미지로 로컬 초기화

`fork_cluster.py up`은 개인 포크 기본 브랜치의 현재 SHA에 대해 다음을 직접 검증한다.

1. 후보 SHA의 upstream 병합 이력 포함 여부 및 다섯 CI의 필수 16개 job·종합 판정 5개 성공.
2. 성공한 이미지 발행 run/attempt와 정확한 네 receipt의 저장소·SHA·checksum·Git tree.
3. 같은 Git 커밋의 Base·values와 검증된 digest로 구성한 Kustomize 렌더링.
4. 무료 실행 정책, Secret 참조, Ops 앱과 동일 이미지의 필수 migration Job.
5. 렌더링 후 소스·CI 증거·최신 발행 run·artifact가 바뀌지 않았는지 재확인.

실행 흐름은 `up → 현재 발행 검증 → immutable Git 설정 + receipt → Kustomize 검사 → 이미지 pull 권한 확인
→ 전용 kind 초기화 → Ops migration → 서비스 준비 확인`이다.
검증 실패·만료 artifact·최신 발행 실패를 과거 이미지로 대신하지 않는다.
개인 포크 기본 브랜치의 후보 SHA를 유지하면 팀 upstream의 후속 병합은 이 검증을 무효화하지
않는다. 개인 기본 브랜치가 새 소스로 바뀌면 새 SHA의 CI·발행을 요구한다. 포크 전용 빈 커밋이나
digest 변경처럼 원본 이력에 직접 포함되지 않은 후보의 예외는 [소스 검증 경계](../../../docs/msa-image-release.md#검증재실행-경계)를 따른다.
임시 디렉터리에서 렌더링하며 작업 브랜치·index·로컬 수정·원격 Git을 변경하지 않는다.
소스 객체가 없으면 `origin`에서 해당 SHA만 fetch한다.

Python 3.13·Git·Helm·kind 외에 GitHub CLI `gh`와 해당 포크의 CI·Actions artifact를 읽을 수 있는
로그인이 필요하다. `gh`의 GitHub 조회 인증과 이미지 pull용 `read:packages` 인증은 별개다.
[공개 패키지 준비](../../../docs/public-ghcr-transition.md) 또는
[비공개 패키지 준비](../../../docs/private-ghcr-setup.md)를 마친 뒤 저장소 루트에서 실행한다.

```bash
gh auth status
python -B infrastructure/gitops/scripts/local/fork_cluster.py init
python -B infrastructure/gitops/scripts/local/fork_cluster.py doctor
python -B infrastructure/gitops/scripts/local/fork_cluster.py up
python -B infrastructure/gitops/scripts/local/fork_cluster.py status
```

비공개 이미지는 기존 숨김 입력/`--token-file` 방식으로 pull Secret을 준비하고 공개 이미지는
익명 digest 조회를 확인한다. `up` 완료 후 로컬 `baseline.json`의 `release`에 소스 SHA·발행 run·digest를 기록한다.
로컬 소스의 `up --local-images`는 `gh`·GHCR 없이 계속 사용한다.
로컬 `integrations.json` override는 검증된 발행 설정에 섞지 않으며 해당 연동은 소스 이미지 경로를 사용한다.

이 경로는 명시적인 로컬 초기화이며 Argo 자동 배포가 아니다. 기존 GitOps 모드의 인증 갱신은
로컬 `baseline.json`에 저장된 발행 실행 ID로 CI와 이미지 영수증을 다시 검증한다. 기록이 누락되거나 일치하지 않으면 갱신을 중단한다.
GitHub 조회와 클러스터 적용 전체를 하나의 transaction으로 잠그지는 않으며,
선택한 이미지의 변경 불가능한 digest와 확인한 소스 SHA를 기준으로 초기화한다.

## 로컬 검증 도구

`sync_images.py`는 네 서비스의 발행 증빙과 Git tree를 검증하고 로컬 Overlay, `applications/overlays/integration-test`와 `scripts/smoke/config`에서 구성한 공통 설정에 각 이미지 저장소와 digest를 적용한다.
공개 이미지는 pull Secret 없이 실행하고 비공개 이미지는 `ghcr-pull`을 참조한다. 서비스별 Secret 참조는 유지한다.
`publication_inputs.py`는 같은 커밋의 Base에서 렌더링 결과를 검증한다. 생성한 설정과 발행 기록은 메모리에서 전달하며 Git에 쓰지 않는다.

```bash
PYTHONPATH=. python -B -m unittest discover -s infrastructure/gitops/tests -p 'test_promote_image.py'
PYTHONPATH=. python -B -m unittest discover -s infrastructure/gitops/tests -p 'test_sync_images.py'
PYTHONPATH=. python -B -m unittest discover -s infrastructure/gitops/tests -p 'test_deployment.py'
PYTHONPATH=. python -B -m unittest discover -s infrastructure/gitops/tests -p 'test_published_release.py'
```

Python 3.13, kubectl 1.36과 GitOps requirements가 필요하다.
[이미지 발행 최초 설정](../../../docs/msa-image-release.md)
