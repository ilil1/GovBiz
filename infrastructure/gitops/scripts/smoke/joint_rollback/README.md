# Ops·평가 실행기 공동 롤백 중단 실증

별도의 비공개 저장소와 일회성 Self-hosted Runner 세 대를 사용한다. 운영 워크플로에는 장애 주입 분기가 없다. GovBiz의 인프라 CI는 템플릿, 권한, 격리 조건, 장애 위치와 판정 로직을 오프라인으로 검증한다.

## 실험 범위

1. 격리된 kind에 MySQL, Prefect와 Argo CD Core를 올린다. 정상 태그로 Ops와 실행기를 동기화하고 평가 접수가 열렸는지 확인한다.
2. 후보 태그를 발행한다. Ops의 실제 `argo_release prepare`가 평가 접수를 중지한다. 실행기 후보의 PostSync Job을 종료 코드 42로 실패시킨다. Argo CD의 재시도가 끝난 뒤 실패 리비전을 확인한다.
3. [gitops.py](../../../../eks/scripts/gitops.py)의 `rollback_service`가 Ops를 복구한다. 실행기 복구 태그를 발행하기 직전 접수 중지를 확인한 뒤 호스트의 `interrupt.py`가 배포 러너 컨테이너 전체에 SIGKILL을 보낸다. 첫 시도의 구조화된 롤백 로그 출력을 차단해 로그 유실을 재현한다. Docker 소켓은 호스트에서만 사용한다. GitHub는 첫 번째 시도를 실패로 기록한다.
4. 별도 감시 러너에서 [rollback_watch.py](../../../../eks/scripts/rollback_watch.py)가 공동 복구 로그가 없는 상태에서 Git 진행 태그·서비스별 태그·시도 번호를 대조하고 해당 Job의 재실행 API를 호출한다. 자동 재실행은 최대 두 번이다. 두 번째 중단도 시험하려면 추가 러너가 필요하다.
5. 새 러너가 같은 실행 ID와 자동 실행 주체를 확인한 뒤 `resume_joint_rollback`으로 원격 태그와 Argo CD 상태를 재조회한다. Ops 복구 리비전이 유지되고 실행기 복구와 실제 PostSync 검증이 끝나 접수가 한 번만 복원돼야 통과한다. 운영 코드가 실패한 배포의 승격을 거부한 결과를 실험에서만 복구 성공으로 판정한다.

실제 GitHub 이벤트·로그·태그·재실행 API, 두 Application의 동기화 및 Hook, MySQL의 접수 상태를 사용한다. 실험용 배포 명세와 CI·이미지 검증 어댑터를 사용하며 ECR, AWS 권한, 운영 CI 통과 여부, EKS 스토리지와 네트워크는 검증 범위에서 제외한다. 후보 이미지는 같은 코드에 라벨만 추가한다. 클러스터에 GitHub 인증 정보를 넣지 않도록 GitHub에 발행한 커밋을 전용 Git 미러에도 푸시한다. 타이밍 파일은 실험 증거 대조에만 쓰이며 운영 복구 단계는 원격 태그로 판단한다. GitHub의 전체 로그 삭제나 Docker 호스트·클러스터 동시 손실은 실험 범위에 포함하지 않는다.

## 재현

신뢰할 수 있는 전용 linux/amd64 Docker 엔진, kind, kubectl, gh, Git, Python 3, curl, shasum이 필요하다. 다른 워크플로와 협업자가 없는 새 비공개 저장소만 사용한다. 아래 명령은 GovBiz 저장소 루트에서 Bash로 실행한다. 감시 러너에는 kubeconfig와 미러를 연결하지 않는다. 모든 러너에서 호스트 Docker 소켓과 AWS 자격 증명을 제외한다.

```bash
set -euo pipefail
P=infrastructure/gitops/scripts/smoke/joint_rollback
suffix=$(python3 -c 'import secrets; print(secrets.token_hex(5))')
export LAB_NAME=joint-proof-$suffix LAB_DIR=/tmp/joint-proof-$suffix
R=ilil1/govbiz-joint-lab-$suffix
bash "$P/setup.sh"
gh repo create "$R" --private
test "$(gh api "repos/$R" --jq .private)" = true
B="$LAB_DIR/private"
git init -b main "$B"
mkdir -p "$B/.github/workflows"
cp "$P"/{proof,observe,prepare}.py "$B/"
for f in release watch; do cp "$P/$f.yml.in" "$B/.github/workflows/$f.yml"; done
git -C "$B" add .github/workflows proof.py observe.py prepare.py
git -C "$B" commit -m '격리된 공동 롤백 복구 실증'
git -C "$B" remote add origin "https://github.com/$R.git"
git -C "$B" push origin main
for role in deploy watch deploy; do
  bash "$P/worker.sh" "$role" >"$LAB_DIR/$role-$RANDOM.log" 2>&1 &
done
gh workflow run release.yml -R "$R" --ref main | tee "$LAB_DIR/dispatched"
id=$(sed -n 's@.*/runs/\([0-9]*\)$@\1@p' "$LAB_DIR/dispatched")
KUBECONFIG="$LAB_DIR/kubeconfig" python3 -Bu "$P/interrupt.py" "$id"
gh run list -R "$R" --json databaseId,attempt,status,conclusion,name
```

호스트는 실행 ID, 컨테이너 ID, 이미지, 네트워크, 전용 레이블 및 자동 삭제 설정을 확인한다. 대기 지점에 도달하지 못하거나 일치하지 않으면 종료 명령을 보내지 않는다. 자동 재시도의 두 번째 러너는 다른 컨테이너에서만 증거를 생성한다. 실험용 Application은 재시도 5회, 간격 3초를 사용한다. 운영 재시도 정책에는 영향이 없다.

첫 시도 직후에는 실패로 표시되므로 감시 작업과 같은 ID의 후속 시도까지 확인한다. 수동 재실행은 성공 증거로 인정하지 않는다. 첫 실행부터 전용 러너 로그는 외부에 공개하지 않는다.

```bash
KUBECONFIG="$LAB_DIR/kubeconfig" python3 -B "$P/verify.py"
KUBECONFIG="$LAB_DIR/kubeconfig" kubectl -n govbiz-gitops get applications
gh api "repos/$R/actions/runners" --jq .total_count
```

동일 Docker 호스트의 초 단위 시각으로 계산한다. `failureToVerified`는 Argo CD 최종 실패 감지부터, `interruptToVerified`는 호스트가 SIGKILL을 요청한 시점부터 두 서비스와 접수 복원 확인까지다. `interruptToResume`은 감시 작업과 배정 대기를 포함해 새 프로세스가 복구를 시작하기까지 걸린 시간이다. 배포 시작부터 실패 확정까지의 재시도 시간은 포함하지 않는다.

증거를 별도 보관한 뒤 전용 러너가 모두 해제됐는지 확인한다. 남은 대기 러너가 있다면 해당 저장소의 Settings → Actions → Runners에서 등록을 해제하고 전용 컨테이너만 종료한다. 실험 전용 클러스터·미러·볼륨·네트워크를 정리하고 임시 디렉터리의 kubeconfig와 로그도 폐기한다. 기존 개발용 컨텍스트나 공용 Docker 리소스를 일괄 정리하지 않는다.

## 러너 컨테이너 강제 종료 실측 기록

[측정 원본](runner-measurement.json) · 비공개 실험 실행 `51106879997` · 감시 실행 `51110121336`

정상 배포와 후보 배포를 거쳐 평가 접수가 중지됐다. 최초 Job `157816542507`이 Ops 복구를 마친 직후 호스트가 러너 `208fa23aab0a`를 SIGKILL로 종료했다. 종료 코드는 137이었다. 감시 작업은 공동 롤백 로그 없이 Git 진행 태그로 중단을 확인하고 같은 실행의 재시도를 요청했다. 두 번째 Job `157828274885`는 러너 `b740d75292e0`에서 실행됐다. 첫 시도의 Ops 복구 커밋 `561c53a`을 유지하고 실행기 복구 커밋 `8334422`을 배포했다. 두 Application의 동기화와 정상 상태, 두 번째 시도의 완료 태그, MySQL 접수 버전 2 → 3 → 4를 확인했다.

| 구간 | 관측 시간 |
| --- | ---: |
| SIGKILL 요청 → GitHub의 첫 Job 실패 확정 | 약 590초 |
| 첫 Job 실패 확정 → 새 러너 복구 코드 시작 | 약 39초 |
| 복구 코드 시작 → 복구 검증 완료 | 67.764초 |
| SIGKILL 요청 → 복구 검증 완료 | **697.197초** |
| 후보 동기화 최종 실패 감지 → 복구 검증 완료 | 744.045초 |

GitHub의 `completed_at`은 초 단위이고 호스트와 시계가 다를 수 있다. 이 값은 한 번의 kind 관측치다. 러너 오프라인과 작업 실패 확정 사이에는 자동 재실행이 시작되지 않는다. 운영 EKS의 복구 시간이나 사용자 요청 중단 시간은 측정하지 않았다.

## 이전 Python 프로세스 종료 실측 기록

[측정 원본](measurement.json)은 GovBiz `ba451c1`의 배포·감시 코드와 갱신한 평가 실행 명세를 사용한 단일 실험이다. GitHub 실행 `51098743062`에서 첫 Job `157787922722`가 중단됐다. 감시 실행 `51101080707`이 재실행을 요청했고 다른 러너의 두 번째 Job `157796424451`이 성공했다. 이후 감시 Job은 건너뛰었다.

| 측정 구간 | 소요 시간 |
| --- | ---: |
| Argo CD 최종 실패 감지 → 복구 검증 완료 | 155.870초 |
| 프로세스 중단 → 새 러너에서 복구 재개 | 47.699초 |
| 프로세스 중단 → 복구 검증 완료 | 110.855초 |

초기 접수 버전 2에서 중지 시 3, 복원 후 4를 확인했다. 두 Application 모두 복구 리비전과 일치하고 Synced·Healthy·Succeeded였다. Ops 복구 커밋은 재발행하지 않았다. 초기 등록과 복구 시 Prefect 등록 완료 전에 실행된 PostSync 검사는 Argo CD 재시도로 통과했다. 후보의 의도적 실패는 Argo CD 재시도 5회를 소진한 후 확정됐다. 실측 당시 360초였던 실험 대기 상한은 느린 환경에서 재시도 도중 종료되는 것을 막기 위해 600초로 늘렸다. 이 측정에는 미리 대기하던 러너를 사용했다. EKS에서의 복구 시간이나 사용자 요청 중단 시간을 추정하는 수치로 사용할 수 없다.
