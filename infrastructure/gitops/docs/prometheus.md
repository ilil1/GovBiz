# Prometheus 설치와 수집 설정 관리

EKS의 [govbiz-prometheus Application](../argocd/applications/eks/platform/prometheus/govbiz-prometheus.yaml)이 두 소스를 자동 동기화한다. [AppProject](../argocd/projects/eks/prometheus/govbiz-prometheus.yaml)은 서버를 `govbiz-observability`에 배포한다. `govbiz-msa`에는 수집 대상 Pod를 찾기 위한 Role과 RoleBinding만 배치한다.

| 소스 | 관리 대상 |
| --- | --- |
| [Prometheus Community 공식 차트](https://github.com/prometheus-community/helm-charts/tree/main/charts/prometheus) 31.3.1 | [values.yaml](../official-charts/prometheus/eks/values.yaml)을 적용한 서버 Deployment와 수집 ConfigMap |
| Git의 `deploy/eks/observability/prometheus/31.3.1` 브랜치 | 같은 values 파일과 [Kustomize](../official-charts/prometheus/eks/kustomization.yaml)로 구성한 조회 권한, Service, NetworkPolicy |

차트의 기본 앱 버전은 v3.17.0이다. 실제 실행 이미지는 기존 `prom/prometheus:v3.5.0`으로 고정한다. 차트의 기본 수집 대상, ClusterRole, Alertmanager, node-exporter, kube-state-metrics, Pushgateway와 설정 갱신용 사이드카는 끈다. 서버 한 개에 기존 CPU·메모리 설정과 1Gi emptyDir, 6시간 보관 상한을 유지한다. Pod 교체 시 지표 이력은 이전되지 않는다.

## 노드 배치

Prometheus와 Grafana는 모두 `govbiz.io/workload-pool=observability` 라벨이 붙은 노드에서만 실행한다. 현재 EKS 설정은 이 그룹을 노드 1대로 고정하므로 두 서비스가 같은 노드에서 실행된다. 이 노드에 장애가 발생하면 지표 수집과 대시보드 조회가 함께 중단될 수 있다. 해당 라벨이 있는 노드에 여유가 없으면 새 Pod는 다른 그룹으로 이동하지 않고 대기한다.

배포 전에는 노드의 Ready 상태와 여유 자원을 확인한다. 배포 후에는 새 Pod의 배치와 Core·AI 지표 수집을 확인한 뒤 Canary 배포를 진행한다.

```sh
kubectl get nodes -l govbiz.io/workload-pool=observability
kubectl -n govbiz-observability get pods -l app=govbiz-prometheus -o wide
```

CI에서는 공식 차트의 배치 조건을 [EKS 노드 그룹](../../eks/cluster/cluster.yaml) 및 Grafana와 대조한다. AI Canary 실험에서는 일회용 kind 노드에만 같은 라벨을 붙여 EKS 차트로 서버가 준비되는지 확인한다. 개인 개발용 kind 설정은 변경하지 않는다.

## 신규 설치와 설정 변경

1. [EKS 설치 도구](../../eks/scripts/bootstrap.py)는 플랫폼과 Gateway 정상화 및 최초 배포 리비전 확인 후 AppProject와 Application을 등록한다. 설치 도구가 직접 Prometheus 리소스를 생성하거나 패치하지 않는다.
2. Argo CD는 동기화 단계 -1에서 [ServiceAccount·Role·RoleBinding](../official-charts/prometheus/eks/rbac.yaml)을 적용한다. `govbiz-observability`의 `core-prometheus` 계정에 `govbiz-msa`의 Pod 조회 권한(get·list·watch)만 부여한다. ClusterRole은 생성하지 않는다.
3. 단계 0에서 ConfigMap과 `govbiz-prometheus` Deployment를 적용한다. 서버가 준비되면 단계 1에서 [Service](../official-charts/prometheus/eks/service.yaml)가 새 Pod를 선택한다. Argo CD가 두 리비전을 반영하고 Succeeded·Synced·Healthy 상태가 되면 업무 서비스를 등록한다.
4. 이후 EKS 플랫폼 발행 시 [발행 스크립트](../scripts/release/platform_release.py)가 필수 CI를 통과한 커밋에서 Prometheus 디렉터리가 바뀐 경우에만 전용 브랜치를 갱신한다. 자동 동기화 재시도는 최대 5회이며 prune과 selfHeal은 끈다. 기존 웹 전환 필수 대상 15개는 그대로 유지한다.

수집 설정이 변경되면 Kubernetes가 ConfigMap을 마운트 경로에 반영한다. Prometheus가 30초마다 파일 변경을 확인한다. 관리용 HTTP 재시작·갱신 API는 열지 않는다. 유효하지 않은 설정이거나 반영 여부가 의심되면 아래 방법으로 실제 적용 상태를 확인한다. 차트 업그레이드 시 원본 패키지, [버전과 체크섬](../official-charts/prometheus/chart.lock.yaml), 발행 브랜치와 Application의 두 리비전을 함께 검토한다. 기존 Application 사양 변경은 별도 반영해야 한다.

## 통신 경로

Langfuse의 기본 차단 정책은 유지한다. [Prometheus 정책](../official-charts/prometheus/eks/networkpolicy.yaml)은 같은 네임스페이스의 Grafana와 `govbiz-gitops`의 Argo Rollouts 컨트롤러에서 들어오는 TCP 9090 요청을 허용한다. 두 클라이언트는 `http://core-prometheus.govbiz-observability.svc:9090`을 조회한다.

- Core(8080)와 AI(8000) 수집 대상은 계속 `govbiz-msa`의 준비된 Pod다. 두 서비스의 Rollout과 AnalysisTemplate도 그대로 둔다.
- DNS는 kube-system의 CoreDNS로 보낸다. Pod 탐색을 위한 Kubernetes API 통신은 [EKS VPC](../../eks/cluster/cluster.yaml) 내부 대역 `10.80.0.0/16`의 TCP 443을 허용한다. 이는 API 서버 단일 IP 제한보다 넓다. 네트워크 정책을 적용하는 환경에서는 Service 주소 변환 후 실제 API 엔드포인트까지 연결되는지 점검한다.

## 기존 설치 전환

신규 설치는 위 절차만 따른다. 기존 Application이 `govbiz-msa`를 가리키면 설치 도구가 등록을 중단한다. 신규 관측 브랜치를 분리해 이전 Application에 새 설정이 섞이지 않도록 했다. 설치 도구를 재실행해도 기존 Application의 배포 대상은 바뀌지 않는다.

1. 진행 중인 Canary가 끝난 후 업무 배포를 멈춘다. 기존 두 Application과 AppProject의 소유권을 확인하고 설정과 이전 리비전을 기록한다. 승인된 플랫폼 발행으로 새 관측 브랜치 두 개를 준비한다.
2. 기존 관리자 계정을 유지하려면 새 네임스페이스에 같은 설치 ID의 `govbiz-grafana-admin` Secret을 안전하게 준비한다. 값은 Git에 저장하지 않는다. 신규 설치는 설치 도구가 Secret을 생성한다.
3. [Prometheus 등록 설정](../argocd/applications/eks/platform/prometheus/)의 AppProject와 Application 변경을 검토하고 순서대로 반영한다. 기존 RoleBinding이 새 계정을 가리키면 이전 서버의 Pod 탐색이 중단될 수 있다. 아래 명령으로 새 서버와 두 수집 대상을 확인한다.
4. [Grafana 등록 설정](../argocd/applications/eks/platform/grafana/)도 같은 순서로 반영하고 [패널](grafana.md)을 확인한다. Core·AI의 AnalysisTemplate 주소를 새 주소로 배포한 후 Canary 판정 결과를 확인한다. 실패하면 이전 리비전과 RoleBinding, 조회 주소를 함께 되돌린다.
5. 기존 네임스페이스의 리소스는 자동 삭제하지 않는다. 이전 지표 보존 필요성과 연결 상태를 확인한 후 별도로 정리한다.

## 반영 확인

```sh
kubectl -n govbiz-gitops get application govbiz-prometheus
kubectl auth can-i list pods -n govbiz-msa --as=system:serviceaccount:govbiz-observability:core-prometheus
kubectl -n govbiz-observability get deployment govbiz-prometheus
kubectl -n govbiz-observability get endpointslice -l kubernetes.io/service-name=core-prometheus
kubectl -n govbiz-observability port-forward --address 127.0.0.1 service/core-prometheus 9090:9090
```

[수집 대상](http://127.0.0.1:9090/targets)에서 준비된 Core·AI Pod와 revision 라벨을 확인한다. [현재 설정](http://127.0.0.1:9090/api/v1/status/config)에서 수집 간격 10초, 제한 시간 5초를 확인한다. `prometheus_config_last_reload_successful`은 기본 자체 수집을 끈 상태이므로 [서버 지표](http://127.0.0.1:9090/metrics)에서 직접 확인한다. 후보의 실제 요청 수와 판정은 [Canary 기준](../../eks/docs/reliability.md)을 따른다.

## CI와 로컬 검증

원본 차트 패키지는 오프라인 검증과 격리된 AI kind 실험에 사용한다. 격리된 AI 실험은 두 네임스페이스와 같은 조회 주소를 사용하며, EKS VPC 대신 해당 kind 클러스터의 Kubernetes API EndpointSlice에서 읽은 IP와 포트만 허용한다. 기존 로컬 개발 환경에는 설치하지 않는다. 저장소 루트에서 아래 명령으로 검사한다.

```sh
cd infrastructure/gitops
helm lint official-charts/prometheus/*.tgz --strict -n govbiz-observability -f official-charts/prometheus/eks/values.yaml
PYTHONPATH=../..:tests python3 -B -m unittest test_prometheus test_eks_reliability test_grafana
python3 -B tests/eks-quality.py
python3 -B tests/eks-grafana.py
```
