# Grafana로 Core·AI Canary 품질 비교하기

EKS에서 Core와 AI가 요청 건수와 누적 처리 시간을 노출하면 [Prometheus](prometheus.md)가 10초마다 수집한다. Grafana와 Prometheus는 모두 `govbiz-observability`에서 실행한다. Grafana는 `http://core-prometheus.govbiz-observability.svc:9090`을 조회한다. Grafana가 중지돼도 Argo Rollouts의 PromQL 판정과 Git 복구 태그 발행에는 영향을 주지 않는다.

Grafana는 Prometheus와 같은 [관측 노드 우선 배치 정책](../../eks/docs/autoscaling.md#관측-노드-우선-배치)을 사용한다. 두 Pod가 서로 다른 노드에 배치돼도 데이터 소스의 Service 주소는 동일하다.

## 설치와 동기화

[공식 Grafana Helm 저장소](https://grafana.com/docs/grafana/latest/setup-grafana/installation/helm/)의 차트 15.5.0과 Grafana 13.4.0을 사용한다. [원본 차트와 체크섬](../official-charts/grafana/chart.lock.yaml)은 오프라인 검증용이다. [Argo CD Application](../argocd/applications/eks/platform/grafana/govbiz-grafana.yaml)은 공식 차트와 Git의 [환경 설정](../official-charts/grafana/eks/values.yaml)을 직접 연결한다. 같은 Git 소스에서 Kustomize가 [대시보드](../official-charts/grafana/eks/canary.json) ConfigMap과 [NetworkPolicy](../official-charts/grafana/eks/networkpolicy.yaml)를 구성한다.

[기존 EKS 설치 절차](../../eks/docs/bootstrap.md)를 사용할 때 설치 도구가 전용 관리자 Secret을 생성하고 별도 Application을 등록한다. 같은 설치를 다시 실행하면 기존 Secret을 재사용한다. 설치 ID가 다른 리소스를 인수하지 않는다. 이전 네임스페이스에 설치된 경우 [기존 설치 전환](prometheus.md#기존-설치-전환)을 먼저 확인한다. 로컬 개발 환경에 자동 설치되지 않는다.

이후 EKS 플랫폼 발행 단계에서 승인된 커밋의 Grafana 디렉터리가 변경되면 `deploy/eks/observability/grafana/15.5.0` 브랜치를 갱신한다. Argo CD가 자동 동기화하며 대시보드 파일 변경은 ConfigMap 반영 후 30초 간격으로 읽는다. 차트 버전을 바꿀 때는 차트 원본, 잠금 파일, 이미지, 발행 브랜치와 Application의 두 리비전을 함께 검토한다. 기존 Application의 사양 변경은 별도 반영해야 한다.

## 접속

현재 kubectl 컨텍스트가 대상 EKS인지 확인한다. 관리자 Secret 읽기와 포트 포워딩 권한이 필요하다. 비밀번호는 개인 터미널에서만 확인한다.

```sh
kubectl config current-context
kubectl -n govbiz-gitops get application govbiz-grafana
kubectl -n govbiz-observability get secret govbiz-grafana-admin -o jsonpath='{.data.admin-password}' | openssl base64 -d -A
echo
kubectl -n govbiz-observability port-forward --address 127.0.0.1 service/govbiz-grafana 3000:80
```

[Grafana 홈](http://127.0.0.1:3000/)에 `admin`으로 로그인한다. HTTP Ingress와 익명 접속은 끄고 서비스는 ClusterIP로 제한했다. Grafana Pod는 Kubernetes API 토큰을 마운트하지 않는다. NetworkPolicy를 적용하는 클러스터에서 Pod의 송신은 Prometheus와 클러스터 DNS로 제한된다.

## 대시보드 읽기

1. 배포 전후를 포함하도록 시간 범위를 잡는다. 기본은 최근 30분이다. 각 점은 직전 150초의 요청을 기준으로 계산한다.
2. 아래 명령으로 현재 안정 버전과 최신 버전의 Pod 템플릿 해시를 조회한다. 배포 중 두 해시가 다르면 패널의 범례에서 해당 해시를 선택해 비교한다. 해시는 Git SHA와 다르다. 승격이 끝나면 두 값이 같아질 수 있으므로 이전 해시는 ReplicaSet과 AnalysisRun 기록에서 확인한다.

```sh
kubectl -n govbiz-msa get rollouts core-service ai-service -o custom-columns='SERVICE:.metadata.name,STABLE:.status.stableRS,LATEST:.status.currentPodHash,PHASE:.status.phase'
kubectl -n govbiz-msa get rs -L rollouts-pod-template-hash
kubectl -n govbiz-msa get analysisruns
```

| 패널 | 비교 기준 |
| --- | --- |
| 오류율 | 5xx 또는 응답 완료 전 예외 건수 ÷ 요청 수 |
| 지연율 | [요청별 지연 기준](../../eks/docs/reliability.md#요청별-지연-기준)을 초과한 비율. Core는 2초, AI는 경로에 따라 25·45·65초 |
| 평균 응답 시간 | 누적 처리 시간 증가량 ÷ 요청 증가량. 실패 요청 포함 |
| 요청 수 | 리비전별 요청 증가량 추정치. 표본 20건 미만이면 승격 조건 미충족 |

오류율과 지연율의 점선은 각각 5%다. 평균 시간은 관찰용이다. 요청이 없을 때 비율과 평균을 0으로 채우지 않는다. 누적 처리 시간 지표가 없는 이전 버전은 평균 시간만 표시되지 않는다. 승격·중단 결과는 실제 AnalysisRun에서 확인한다.

기존 Prometheus는 최대 6시간의 지표를 임시 볼륨에 보관하므로 Pod 교체 시 이력이 사라질 수 있다. Grafana도 임시 저장소를 사용하며 대시보드와 데이터 소스는 Git 설정으로 다시 생성한다. UI에서 바꾼 계정과 개인 설정은 Pod 교체 시 유지되지 않는다.

## 검증

저장소 루트에서 아래 명령을 실행한다. 마지막 검사는 외부 포트를 열지 않는 임시 Docker 네트워크에 실제 Grafana와 Prometheus를 실행한다. 두 리비전의 합성 시계열을 만들어 대시보드 등록과 8개 패널의 쿼리 결과를 확인한다. AWS 권한, EKS 네트워크 정책 적용과 실제 운영 트래픽은 별도 확인한다.

```sh
cd infrastructure/gitops
helm lint official-charts/grafana/*.tgz --strict -n govbiz-observability -f official-charts/grafana/eks/values.yaml
PYTHONPATH=../..:tests python3 -B -m unittest test_grafana
python3 -B tests/eks-grafana.py
```
