# 로컬 Argo CD 자동 배포

[로컬 통합 Application](../argocd/applications/local/services/govbiz-local.yaml)과 [AppProject](../argocd/projects/local/services/govbiz-local.yaml)에서 추적 태그와 동기화 정책, 권한을 확인합니다.
[로컬 서비스 등록 경로](../argocd/applications/local/services/)에는 `govbiz-local`의 AppProject와 Application만 포함됩니다. DB와 공식 차트는 등록 대상에서 제외됩니다. [kind 초기 설치와 공식 차트 설치 조건](platform-argo.md#공식-차트-신규-설치)을 확인합니다. 등록할 때 Git 주소는 YAML에 선언된 `https://github.com/ilil1/GovBiz.git`을 사용하며 다른 origin으로 바꾸지 않습니다.

개인 포크 main의 **같은 최신 SHA에 대한 필수 CI 검증 → GHCR 이미지 → 불변 배포 태그 → Argo 자동 동기화**로 연결합니다.
별도 배포 브랜치나 배포 PR을 만들지 않습니다.
구현 파일과 오프라인 검증을 실제 클러스터 활성화·배포 성공 기록과 구분합니다. 이 문서 추가 시점에는 원격 변수와 기존 Application을 변경하지 않았습니다.

## 실행 경로

```mermaid
flowchart LR
  CI[최신 main SHA · 필수 CI 5개] --> Images[웹 · 백엔드 4개 · 실행기 이미지]
  Images --> Verify[receipt · Git 입력 · Kustomize 정책 검증]
  Verify --> Tag[govbiz-local/v1.RUN.ATTEMPT 태그]
  Tag --> Argo[Argo CD가 태그의 Kustomize 구성 동기화]
  Argo --> Pre[PreSync: 접수 중지 · 진행 실행 확인 · migration]
  Pre --> Sync[웹 · 백엔드 · 실행기 교체]
  Sync --> Post[PostSync: 정상 상태 · 평가 연결 확인 · 접수 복구]
```

| 항목 | 계약 |
|---|---|
| 이미지 발행 | [Local Argo release](../../../.github/workflows/local-release.yml)가 기존 발행기를 사용합니다. 6개 이미지 모두 같은 SHA·실행 attempt의 receipt가 있어야 합니다. 이미 검증한 입력의 이미지는 재사용합니다. |
| 발행 직전 확인 | 개인 포크의 최신 main, 원본 병합, 필수 CI 및 receipt를 다시 확인합니다. 바뀌거나 일부 발행이 실패하면 태그를 만들지 않습니다. |
| Git 배포 입력 | [local_release.py](../scripts/release/local_release.py)가 검증한 [로컬 Kustomize 구성](../applications/overlays/local/)을 렌더링해 `release/`에 묶습니다. 태그에는 이미지 digest·원본 SHA·receipt·CI 근거를 보관하며 기존 태그를 덮어쓰지 않습니다. |
| Argo 추적 | Argo CD **3.5.3**의 `tagPrefix: govbiz-local/`와 `targetRevision: '>=1.0.0 <2.0.0'`으로 최신 배포 태그를 추적합니다. [공식 태그 추적 설명](https://argo-cd.readthedocs.io/en/stable/user-guide/tracking_strategies/) |
| 자동 적용 범위 | 하나의 `govbiz-local` Application이 웹·Core·Catalog·AI·Ops(`ops-sync` 포함)·평가 실행기의 Deployment 6개와 관련 Service·NetworkPolicy·Job을 관리합니다. |
| 데이터·기반 도구 | [MySQL 공통 차트와 Redis·Elasticsearch·RabbitMQ 전용 차트](platform-argo.md)는 `govbiz-data-local/<프로필>/` 태그를 추적합니다. Qdrant·Prefect Server·Langfuse는 Argo CD 등록 시 공식 차트와 `deploy/values/local/<제품>/<차트 버전>`을 사용합니다. 이미 설치한 제품은 중복 등록하지 않습니다. |
| 업무 앱 동기화 설정 | `automated.enabled=true`, `prune=false`, `selfHeal=false`. 새 Git 배포 입력은 자동 적용하며 리소스 자동 삭제와 같은 revision의 무한 복구는 끕니다. 실패한 sync는 30초부터 최대 5분 간격으로 5회 재시도합니다. |
| 개발 반영 | Vite HMR·Expo Fast Refresh는 그대로 사용할 수 있습니다. 클러스터의 같은 Deployment에 `dev.py`와 Argo를 동시에 연결하지 않습니다. |

AWS EKS·Vercel의 CodeBuild 배포는 [별도 운영 경로](../../eks/docs/continuous-deployment.md)이며 이 workflow가 AWS를 변경하지 않습니다.

## 평가·migration 보호

PreSync Job의 `manage.py local_release prepare --release <태그>`는 기존 접수 잠금과 감사 이력을 사용합니다.
접수 중지를 먼저 커밋한 뒤 `REQUESTED·QUEUED·RUNNING·CANCELLING` 실행이 하나라도 남으면 migration과 교체를 막습니다.
기존 평가는 계속 종료·정산할 수 있습니다. 재시도 시 실행이 모두 끝났으면 `bootstrap_ops --migrate`로 DB를 갱신하고
Langfuse에 운영 이력이 없을 때만 기본 프롬프트를 v1으로 등록합니다.
빈 DB 최초 설치는 이 경로의 대상이 아닙니다.

모든 배포 리소스가 Healthy가 된 뒤 PostSync Job이 `check_evaluation_runtime`으로 게시된 자료·Ops DB 결과 테이블·Prefect 등록을 확인합니다.
그다음 해당 태그가 만든 접수 중지 버전이 그대로인 경우에만 이전 접수 상태를 복구합니다.
원래 관리자가 접수를 중지했다면 계속 중지합니다. 예전 PostSync 재전송으로 나중의 관리 중지를 해제하지 않습니다.
Job에는 Kubernetes API 토큰·클러스터 수정 권한을 주지 않으며 모델을 호출하지 않습니다.

실패하면 접수 중지를 유지합니다. 다른 태그가 실패한 태그의 접수 중지를 인수하지 않습니다.
원인·migration 상태·실행 종료를 확인한 뒤 같은 태그를 재시도하거나 기존 `evaluation_admission` 명령으로 운영자가 복구합니다.
이미 접수 복구를 끝낸 태그를 다시 동기화하는 경우에는 새 workflow 실행으로 새 태그를 발행합니다.
DB를 과거 버전으로 되돌리는 자동 rollback은 하지 않습니다.

## 개인 kind에 Argo CD와 대시보드 설치

[로컬 개발 환경](../../../docs/local-fork-development.md)에서 `init`과 `up`을 마친 뒤 Argo CD가 필요할 때만 실행합니다.
기존에 Argo CD가 있는 클러스터는 이 단계를 건너뜁니다. 저장소 루트에서 Python 3.13과 PyYAML, Helm 4.3.0, kubectl을 사용합니다.

```bash
python -B infrastructure/gitops/scripts/local/fork_cluster.py argocd
```

설치 명령은 개발 도구와 같은 잠금을 사용합니다. 전용 kubeconfig의 루프백 주소, 단일 kind 노드, 저장소와 소유권 ID를 확인합니다.
기존에 다른 소유자가 만든 네임스페이스·릴리스나 다른 설치의 Argo CD CRD가 발견되면 중단합니다.
같은 로컬 상태로 생성한 릴리스는 위 명령을 다시 실행해 갱신할 수 있습니다. 기존 수동 설치를 자동 인수하거나 삭제하지 않습니다.

EKS와 같은 [공식 차트 10.9.6](../official-charts/argo-cd/)에 [공통 설정](../official-charts/argo-cd/common.yaml)과
[로컬 설정](../official-charts/argo-cd/local/values.yaml)을 순서대로 적용합니다.
Helm이 Redis 인증 초기화 Job을 실행하고 Argo CD 3.5.3의 컨트롤러 2개, 저장소 서버, Redis, 대시보드를 한 릴리스에 설치합니다.
개발 모드와 기존 DB·PVC를 그대로 유지하며 업무 Application은 등록하지 않습니다. 자동 동기화는 아래 등록 절차에서 시작합니다.

### 로컬 대시보드 열기

기본 상태 경로를 사용한 예시입니다. `--state-dir`을 지정했다면 같은 경로의 kubeconfig를 사용합니다.
아래 명령은 현재 셸에서만 전용 kubeconfig를 선택합니다. 다른 터미널에서 실행하는 명령에도 동일한 설정을 사용합니다.

```bash
export KUBECONFIG="$PWD/infrastructure/gitops/.local/fork/kubeconfig"
kubectl config current-context
helm status argocd -n govbiz-gitops
kubectl -n govbiz-gitops port-forward --address 127.0.0.1 service/argocd-server 18443:8080
```

브라우저에서 [https://localhost:18443/](https://localhost:18443/)를 열고 `admin`으로 로그인합니다.
최초 암호는 개인 터미널에서만 `govbiz-gitops` 네임스페이스의 `argocd-initial-admin-secret`에 있는 `password` 값을 확인하고 변경합니다.
로컬 자체 서명 인증서를 사용하므로 접속 대상과 인증서를 확인합니다. 포트 포워딩은 Ctrl+C로 종료합니다.

Service는 HTTPS 8080 단일 ClusterIP 포트를 사용합니다. EKS의 Gateway, CloudFront, 노드 풀 라벨과 `/argocd` 경로는 사용하지 않습니다.
NetworkPolicy는 서버로 오는 Pod 트래픽을 거부하도록 선언합니다. 실제 차단은 CNI의 정책 지원 여부에 따라 달라지므로 공유 클러스터에는 이 로컬 설정을 사용하지 않습니다.

## 기존 로컬 환경의 최초 전환

현재 도구는 **Kubernetes 이전을 끝낸 무료 평가 환경**을 대상으로 합니다.
활성 유료 평가·정기 실행 설정은 자동으로 바꾸지 않고 입력 검증에서 차단합니다.
이전의 서비스별 수동 Application을 새 Application과 동시에 같은 리소스에 연결하지 않습니다.

1. 로컬 kind의 전용 kubeconfig·context와 대상 namespace를 확인합니다. DB·평가 결과 백업 및 복구 경로를 확보하고 기존 Application YAML도 비공개 경로에 보관합니다.
2. 개인 포크의 6개 GHCR 패키지가 본인 소유·포크 연결·공개 상태인지 확인합니다. workflow는 패키지를 새로 만들거나 공개 범위를 바꾸지 않습니다. `MSA_RELEASE_ENABLED=true`, `LOCAL_ARGO_RELEASE_ENABLED=true`로 발행을 허용합니다. `msa-release` environment에 승인 대기가 설정되어 있다면 해당 보호 정책을 따릅니다.
3. 코드가 기본 브랜치에 반영되고 필수 CI가 통과한 뒤 `Local Argo release`의 성공 및 `govbiz-local/*` 태그를 확인합니다. 최초 배포 태그가 없으면 Application을 적용하지 않습니다. Git 태그의 수정·삭제 제한은 GitHub 저장소 설정에서 별도로 관리하며 이 코드는 원격 보호 규칙을 변경하지 않습니다.
4. 로컬 kind 컨텍스트를 확인하고 현재 Deployment를 비공개 경로로 내보냅니다. `application --print-path`는 Secret 참조와 PVC 연결 등을 확인한 후 Git 디렉터리 경로만 출력합니다. 아래 렌더링은 등록 전 검토용입니다.

```bash
umask 077
mkdir -p infrastructure/gitops/.local/auto-sync
local_context=$(kubectl config current-context)
echo "$local_context"
# 대상이 로컬 kind 클러스터인지 확인한 뒤 진행합니다.
kubectl --context "$local_context" get deployments -A -o json > infrastructure/gitops/.local/auto-sync/runtime.json &&
registration=$(python -B infrastructure/gitops/scripts/release/local_release.py application \
  --runtime infrastructure/gitops/.local/auto-sync/runtime.json --print-path) &&
  kubectl kustomize "$registration"
```

Argo CD는 배포 태그의 `release/kustomization.yaml`을 그대로 동기화합니다.
[서비스별 Base](../applications/base/)의 `deployment.yaml`에 공통 환경변수를 선언합니다.
[로컬 Overlay](../applications/overlays/local/kustomization.yaml)는 각 서비스의 `deployment-patch.yaml`을 적용합니다.
서비스별 패치에서 환경별 변수, Secret 참조, CPU·메모리 요청량과 한도를 관리합니다.
Ops API의 환경변수와 리소스 설정은 `ops-sync`와 배포 전후 Job에도 적용됩니다. 로컬에서는 HPA를 사용하지 않습니다.
기본 로컬 환경은 특정 노드에 고정하지 않습니다. 기존 노드 선택자가 있으면 전환 전에 해당 Deployment에 선언합니다.
[평가 실행기 패치](../applications/overlays/local/evaluation-runner/deployment-patch.yaml)의 `claimName`에 결과 PVC 이름을 지정합니다. Secret과 `restored-results` PVC는 별도로 준비합니다.
AI와 Ops의 `LLMOPS_PROMPT_RELEASES_ENABLED`, AI의 `LANGFUSE_ENABLED`는 검증된 앱 설정을 따릅니다.
Ops API·sync와 배포 전후 두 Job에 같은 설정을 적용합니다. 이미지·명령은 검증된 태그에서 읽습니다.
자원 한도·probe 등 나머지 항목은 앱의 base와 overlay에서 관리합니다.

이미 `govbiz-local`이 등록되어 있으면 다시 생성하지 않습니다. 기존 등록 상태와 배포 태그를 확인합니다.

5. 로컬 watcher를 종료하고 기존 웹·업무 4개·실행기 Application의 자동 sync를 끈 뒤 진행 중인 operation이 없는지 확인합니다. 해당 Application만 **리소스를 남기는 orphan 방식**으로 해제하고 기존 Argo tracking annotation/label도 해당 업무 리소스에서만 정리합니다. Prefect·관측·데이터 Application은 유지합니다. `FailOnSharedResource=true`를 끄거나 강제 동기화로 충돌을 무시하지 않습니다.
6. 확인한 로컬 컨텍스트를 지정해 신규 등록합니다. `register`는 현재 Deployment를 다시 조회해 Secret·PVC 참조와 노드 배치를 확인합니다.
   `kubectl create --dry-run=server -k` 결과에서 AppProject·Application 이름과 순서, Git 저장소, 공유 리소스 보호 설정을 확인한 뒤
   같은 컨텍스트와 디렉터리에 `kubectl create -k`를 실행합니다. 등록 후 새 배포 태그는 자동 동기화됩니다.

   ```bash
   python -B infrastructure/gitops/scripts/release/local_release.py register --context "$local_context"
   ```

   이미 같은 이름이 있으면 덮어쓰지 않습니다. 여러 리소스의 생성은 하나의 트랜잭션이 아니므로 도중에 실패하면 AppProject와 Application의 실제 상태를 먼저 확인합니다.

7. `govbiz-local`의 Synced/Healthy, 두 hook 성공, 실제 digest, Ops 접수 상태, 기존 관리자 로그인·보고서·평가 이력 보존을 확인합니다. 이미지 발행이나 오프라인 렌더링 성공만으로 이 검증을 완료했다고 보고하지 않습니다.

workflow의 실패한 job만 재실행하면 이전 attempt receipt를 사용하지 않으므로 태그 발행이 차단됩니다. **전체 job 재실행** 또는 새 workflow 실행을 사용합니다.
기존 `fork_cluster.py`의 서비스별 Argo 진단·`dev` 전환 도구는 새 단일 Application을 관리하지 않습니다. 자동 환경에서는 `argocd app get govbiz-local`과 Kubernetes 상태를 확인하고, 개발 모드 복귀 전에 같은 orphan 인계 절차를 거칩니다.

## 검증

- Infra CI: 모든 receipt의 소스·정책·플랫폼·digest·attempt·archive checksum 검증, 불완전 발행 차단, 태그 덮어쓰기 금지, Kustomize 렌더링, 기존 환경변수·PVC 연결 및 이미지 갱신을 검사합니다.
- Ops CI: 실제 MySQL 8.4에서 접수 감사 이력·진행 실행 차단·동일 태그 재시도·관리자 중지 보존·다른 태그의 인수 금지를 검증합니다.
- 로컬 단위·오프라인 검사와 원격 CI·실제 Argo 배포 성공은 각각 구분해 기록합니다.
