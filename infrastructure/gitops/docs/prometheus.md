# Prometheus 설치와 수집 설정 관리

EKS의 [govbiz-prometheus Application](../argocd/applications/eks/platform/prometheus/govbiz-prometheus.yaml)이 두 소스를 자동 동기화한다. [AppProject](../argocd/projects/eks/prometheus/govbiz-prometheus.yaml)의 배포 대상은 `govbiz-msa` 네임스페이스다.

| 소스 | 관리 대상 |
| --- | --- |
| [Prometheus Community 공식 차트](https://github.com/prometheus-community/helm-charts/tree/main/charts/prometheus) 31.3.1 | [values.yaml](../official-charts/prometheus/eks/values.yaml)을 적용한 서버 Deployment와 수집 ConfigMap |
| Git의 `deploy/eks/prometheus/31.3.1` 브랜치 | 같은 values 파일과 [Kustomize](../official-charts/prometheus/eks/kustomization.yaml)로 구성한 조회 권한 및 Service |

차트의 기본 앱 버전은 v3.17.0이다. 실제 실행 이미지는 기존 `prom/prometheus:v3.5.0`으로 고정한다. 차트의 기본 수집 대상, ClusterRole, Alertmanager, node-exporter, kube-state-metrics, Pushgateway와 설정 갱신용 사이드카는 끈다. 서버 한 개에 기존 CPU·메모리 설정과 1Gi emptyDir, 6시간 보관 상한을 유지한다. Pod 교체 시 지표 이력은 이전되지 않는다.

## 신규 설치와 설정 변경

1. [EKS 설치 도구](../../eks/scripts/bootstrap.py)는 플랫폼과 Gateway 정상화 및 최초 배포 리비전 확인 후 AppProject와 Application을 등록한다. 설치 도구가 직접 Prometheus 리소스를 생성하거나 패치하지 않는다.
2. Argo CD는 동기화 단계 -1에서 [ServiceAccount·Role·RoleBinding](../official-charts/prometheus/eks/rbac.yaml)을 적용한다. `core-prometheus` 계정은 해당 네임스페이스의 Pod만 get·list·watch 할 수 있다.
3. 단계 0에서 ConfigMap과 `govbiz-prometheus` Deployment를 적용한다. 서버가 준비되면 단계 1에서 [Service](../official-charts/prometheus/eks/service.yaml)가 새 Pod를 선택한다. Argo CD가 두 리비전을 반영하고 Succeeded·Synced·Healthy 상태가 되면 업무 서비스를 등록한다.
4. 이후 EKS 플랫폼 발행 시 [발행 스크립트](../scripts/release/platform_release.py)가 필수 CI를 통과한 커밋에서 Prometheus 디렉터리가 바뀐 경우에만 전용 브랜치를 갱신한다. 자동 동기화 재시도는 최대 5회이며 prune과 selfHeal은 끈다. 기존 웹 전환 필수 대상 15개는 그대로 유지한다.

수집 설정이 변경되면 Kubernetes가 ConfigMap을 마운트 경로에 반영한다. Prometheus가 30초마다 파일 변경을 확인한다. 관리용 HTTP 재시작·갱신 API는 열지 않는다. 유효하지 않은 설정이거나 반영 여부가 의심되면 아래 방법으로 실제 적용 상태를 확인한다. 차트 업그레이드 시 원본 패키지, [버전과 체크섬](../official-charts/prometheus/chart.lock.yaml), 발행 브랜치와 Application의 두 리비전을 함께 검토한다. 기존 Application 사양 변경은 별도 반영해야 한다.

## 기존 설치 전환

진행 중인 Canary가 없을 때 같은 설치 입력으로 [설치 명령](../../eks/docs/bootstrap.md)을 재실행한다. 기존 업무 환경이 준비된 경우 Grafana의 송신 정책을 먼저 갱신해 기존 Pod와 새 Pod 모두 허용한다. 기존 Service와 조회 권한은 같은 설치가 생성한 리소스만 인계한다. 다른 소유자나 새 서버와 이름이 겹치는 리소스가 있으면 등록을 중단한다.

기존 Deployment의 선택자를 유지하기 위해 새 서버는 별도 이름을 사용한다. `http://core-prometheus.govbiz-msa.svc:9090` 주소는 그대로다. 이전 `deployment/core-prometheus`와 해시가 붙은 ConfigMap은 자동 삭제하지 않는다. 기존 서버가 있으면 전환 후에도 계속 수집하므로 새 서버의 수집 상태와 [Grafana](grafana.md) 연결을 확인한 뒤 보존할 이력을 검토하고 이전 서버만 별도로 정리한다. 같은 이름의 Service와 RBAC는 계속 사용한다.

## 반영 확인

```sh
kubectl -n argocd get application govbiz-prometheus
kubectl -n govbiz-msa get deployment govbiz-prometheus
kubectl -n govbiz-msa get endpointslice -l kubernetes.io/service-name=core-prometheus
kubectl -n govbiz-msa port-forward --address 127.0.0.1 service/core-prometheus 9090:9090
```

[수집 대상](http://127.0.0.1:9090/targets)에서 준비된 Core·AI Pod와 revision 라벨을 확인한다. [현재 설정](http://127.0.0.1:9090/api/v1/status/config)에서 수집 간격 10초, 제한 시간 5초를 확인한다. `prometheus_config_last_reload_successful`은 기본 자체 수집을 끈 상태이므로 [서버 지표](http://127.0.0.1:9090/metrics)에서 직접 확인한다. 후보의 실제 요청 수와 판정은 [Canary 기준](../../eks/docs/reliability.md)을 따른다.

## CI와 로컬 검증

원본 차트 패키지는 오프라인 검증과 격리된 AI kind 실험에 사용한다. 기존 로컬 개발 환경에는 설치하지 않는다. 저장소 루트에서 아래 명령으로 검사한다.

```sh
cd infrastructure/gitops
helm lint official-charts/prometheus/*.tgz --strict -n govbiz-msa -f official-charts/prometheus/eks/values.yaml
PYTHONPATH=../..:tests python3 -B -m unittest test_prometheus test_eks_reliability test_grafana
python3 -B tests/eks-quality.py
python3 -B tests/eks-grafana.py
```
