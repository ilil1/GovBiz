# GovBiz

**정부지원사업 공고 검색부터 신청 준비까지 지원하는 AI 에이전트 플랫폼**

이 저장소는 [SKN34-4th-1Team 팀 프로젝트](https://github.com/ilil1/SKN34-4th-1Team)를 기반으로 **김건우가 AI 답변의 품질 평가, 보안 검토, 배포 자동화를 개선한 후속 프로젝트**입니다.

원본에서 구현한 공고 검색·추천, 원문 기반 질의응답, 신청 문서 작성 기능을 바탕으로, 운영자가 실제 답변을 추적하고 프롬프트 변경 효과를 검증한 뒤 운영에 반영할 수 있도록 개선했습니다.

[주요 개선점](#improvements) · [서비스 구조](#서비스-구성) · [LLMOps](#llmops-평가운영) · [AI 보안](#security) · [배포](#gitops) · [관측성 도입 계획](#observability-roadmap) · [화면 시연](#demos) · [로컬 실행](#로컬-시작)

<a id="improvements"></a>

## 원본 프로젝트에서 개선한 점

| 영역 | 원본 프로젝트 | 현재 GovBiz |
|---|---|---|
| 평가 결과 | Evidently HTML 보고서로 지표 비교 | 문항별 점수·기준 답변·후보 답변을 관리자 화면에서 비교하고 최종 결과를 하나의 트랜잭션으로 저장 |
| 평가 실행 | Prefect로 공고 답변 평가 실행 | 채점 엔진과 실행 흐름을 분리하고, Ops가 Prefect에 정기 일정을 직접 등록 |
| 프롬프트 관리 | 같은 평가 자료로 답변 결과 비교 | 실제 공고에서 평가 문항을 만들고 변경 전후 답변을 익명으로 교차 판정. 운영 버전 비교·적용·복원 지원 |
| AI 보안 | 서비스 내부 규칙으로 입력·출력 검사 | NeMo Guardrails·Presidio 검사 통계와 차단 사유를 관리자 화면에서 검토 |
| Kubernetes 배포 | 업무 서비스를 Helm 차트로 구성해 Argo CD로 동기화 | 직접 개발한 앱은 Kustomize, 데이터 저장소와 외부 솔루션은 Helm으로 관리. 서비스별 변경 사항을 Git에서 확인 |

<a id="프로젝트-개요"></a>
<a id="주요-기능"></a>
<a id="서비스-구성"></a>

## 서비스 구조

기업마당, K-Startup, 과학기술정보통신부, 충남 온라인수출지원시스템의 공고를 모아 제공합니다. 사용자는 대화나 필터로 공고를 찾고, 지원 조건과 인용 근거를 확인한 뒤 관심 공고 저장, 신청 문서 작성, 진행 단계 관리로 이어갈 수 있습니다.

```mermaid
flowchart LR
    User["웹 · 모바일"] --> Core["Core<br/>계정 · 기업 · 신청 업무"]
    Core -->|공고 스냅샷 요청| Catalog["Catalog<br/>공고 수집 · 색인 관리"]
    Core -->|검색 · 공고 질문 · 문서 작성| AI["AI<br/>검색 · 답변 생성 · 보안 검사"]
    Core -->|키워드 검색| Elastic["Elasticsearch"]
    Catalog -->|키워드 색인| Elastic
    Catalog -->|벡터 색인 요청| AI
    AI -->|벡터 저장 · 검색| Qdrant["Qdrant"]
    AI --> Model["OpenAI"]
    Admin["관리자 웹"] -->|운영 지표 · 보안 검토| Core
    Admin -->|평가 · 프롬프트 관리| Ops["Ops<br/>평가 자료 · 예산 · 이력"]
    Ops -->|평가 요청 · 일정 등록| Prefect["Prefect Server"]
    Runner["평가 실행기"] -->|실행할 작업 조회| Prefect
    Runner -->|결과 · 사용량 저장| Ops
    Runner -->|문항별 점수 등록| Langfuse["Langfuse"]
    Runner -->|답변 생성 · AI 판정| Model
```

<a id="erd"></a>
<a id="데이터-준비"></a>
<a id="ai-처리-흐름"></a>
<a id="공고-상세의-근거-기반-답변rag"></a>

| 서비스 | 책임과 데이터 소유권 |
|---|---|
| [Core](backend/core-service/) | 사용자·기업·관심 공고·신청 문서를 Core MySQL에 저장합니다. Catalog의 공고 스냅샷으로 목록과 상세 정보를 제공하고 [키워드·의미 검색 순위를 RRF로 결합](backend/core-service/src/main/kotlin/ai/govbiz/core/supportprogram/facade/AiSupportProgramRetrievalFacade.kt)합니다. |
| [Catalog](backend/catalog-service/) | 제공처별 공고 원본과 수집 상태를 Catalog MySQL에서 관리합니다. 키워드·벡터 검색에 필요한 색인을 준비합니다. |
| [AI](backend/ai-service/) | Qdrant에서 의미가 비슷한 공고를 찾고 추천 후보의 관련도와 지원 자격을 평가합니다. 공고 상세 질문에는 원문을 근거로 답변하고 인용 구간을 반환합니다. |
| [Ops](backend/ops-service/) | 평가 자료·실행 조건·예산·검토 결과를 Ops MySQL에 저장하고 운영 프롬프트의 변경 이력을 관리합니다. |

[서비스 간 호출 흐름](docs/architecture.md) · [신청 문서 작성](docs/application-document-mcp-architecture.md) · [중복 지원 검토](docs/duplicate-support-review-design.md)

<a id="llmops-평가운영"></a>

## LLMOps · 운영 답변에서 프롬프트 개선까지

예를 들어 공고에 **소재지와 업력 조건**이 모두 있는데 답변이 소재지만 안내했다면, 운영자는 누락된 조건을 원문과 대조하고 같은 질문으로 수정한 프롬프트를 검증할 수 있습니다.

1. **운영 답변 검토** — 실행 추적에서 요청의 입력·출력, 지연 시간, 토큰 사용량을 확인합니다. 검토한 공고 질문과 근거를 평가 자료로 등록합니다.
2. **답변 평가** — 저장 답변은 모델을 다시 호출하지 않고 답변 상태와 필수 근거 인용 여부를 채점합니다. 새 답변은 서비스와 공유하는 [AI 실행 코드](packages/govbiz-ai-runtime/)로 생성하고 DeepEval로 근거 충실도와 질문 관련성을 측정합니다.
3. **프롬프트 비교** — [자동 비교](frontend/web/src/presentation/features/ops/PromptExperimentPage.tsx)에서는 공고별로 질문 4개와 기대 답변을 생성·검증해 두 버전에 똑같이 사용합니다. 모델과 버전 이름을 가리고 답변 순서를 바꿔 두 번 판정합니다. 두 판정이 같은 답변을 선택해야 우세로 집계합니다.
4. **운영 반영** — 관리자가 문항별 결과와 원문을 검토하고 승인한 프롬프트를 운영에 적용합니다. 운영 버전별 본문을 비교하고 이전 버전으로 복원할 수 있습니다.

### 평가 실행과 결과 저장

| 구성 요소 | 실행 과정 |
|---|---|
| [Ops Service](backend/ops-service/apps/evaluations/) | 수동 평가를 요청하거나 정기 계획을 Prefect에 등록합니다. 정기 회차마다 실행 조건과 예산을 확인합니다. |
| [실행기](llm-evaluation-pipelines/serve.py) | 시작할 때 평가 작업을 등록하고 Prefect에서 실행할 작업을 조회합니다. |
| [Orchestration](llm-evaluation-pipelines/orchestration/) | 답변 준비, 채점, 기준·후보 비교 순서를 제어하고 문항별 점수를 Langfuse에 등록합니다. |
| [Evaluation Engine](llm-evaluation-pipelines/engine/) | 답변 상태·인용·AI 판정을 채점합니다. 저장 답변 채점은 Prefect 없이도 실행할 수 있습니다. |

평가 중 생성한 답변과 호출별 사용량은 중간에 저장합니다. 실행기가 문항별 결과·비교 결과·실행 기록을 한 번에 보내면 Ops가 검증하고 **하나의 트랜잭션으로 최종 저장**합니다.

[평가 파이프라인 상세](llm-evaluation-pipelines/README.md) · [답변 교차 판정](llm-evaluation-pipelines/engine/prompt_comparison/pair_judge.py) · [운영 프롬프트 관리](frontend/web/src/presentation/features/ops/ProductionPromptPanel.tsx)

<a id="security"></a>

## AI 보안 · 개인정보 보호와 차단 이력 검토

| 구성 요소 | 검사 대상과 처리 방식 |
|---|---|
| NeMo Guardrails | 입력·출력 패턴, 도구 호출 인자와 응답 연결을 검사하고 정책 위반을 차단합니다. |
| Microsoft Presidio | KoMask와 문맥·형식 규칙으로 질문, 대화 이력, 검색 조건, 도구 결과에서 개인정보 7종을 찾아 가립니다. 주요 답변에 식별정보가 남아 있으면 차단합니다. |
| GovBiz 자체 규칙 | 인증정보 노출, 도구 호출 ID 누락과 중복을 확인합니다. |

관리자는 O4에서 차단 사유와 식별정보를 가린 질문·답변을 확인하고 정상 차단, 오탐, 판단 보류로 분류합니다. 두 엔진이 함께 검사해도 전체 검사 건수에는 한 번만 반영합니다.

[AI 검사 구현](backend/ai-service/app/ai_security.py) · [Core 보안 통계](backend/core-service/src/main/kotlin/ai/govbiz/core/aisecurity/) · [관리자 검토 화면](frontend/web/src/presentation/features/ops/AiSecurityEvents.tsx)

<a id="gitops"></a>

## CI/CD · Kubernetes 배포 구성 관리

[보안 검증](docs/merge-protection.md#보안-검증)에는 CodeQL의 소스 분석, Trivy의 의존성·인프라 설정 검사, Gitleaks의 비밀정보 탐지, Promptfoo의 AI 보안 정책 회귀 테스트가 포함됩니다.

작업 브랜치에서 [PR을 열거나 갱신](docs/merge-protection.md)하면 GitHub Actions가 변경 범위에 맞게 테스트와 빌드를 실행합니다. Codex에서는 [`$gstack-ship`](.agents/skills/gstack-ship/SKILL.md)으로 변경 검토부터 한국어 커밋과 PR 제출까지 진행할 수 있습니다.

`main`에 병합하면 PR에서 테스트한 임시 병합 커밋과 최종 커밋의 Git 트리를 비교합니다. 파일이 동일하고 검증 기록이 유효하면 PR 결과를 재사용합니다. 차이가 있거나 동일성을 확인할 수 없으면 전체 검사를 실행합니다. 배포 조건을 충족하면 GitHub Actions가 배포 설정을 Git에 발행하고 Argo CD가 각 Application의 태그 또는 브랜치에서 설정을 읽어 Kubernetes에 동기화합니다.

| 배포 대상 | 구성 방식 | 관리 단위 |
|---|---|---|
| [AWS 기반 인프라](infrastructure/eks/terraform/) | Terraform | 시드니 VPC·EKS·노드·IAM·ECR·CodeBuild·백업 S3·CloudFront의 변경 계획을 검토 후 적용 |
| [Argo CD와 대시보드](infrastructure/eks/terraform/argocd/) | Terraform·공식 Helm 차트 | EKS에 배포 관리 도구를 설치하고 서비스별 Application은 Argo CD가 동기화 |
| [EKS 업무 서비스와 평가 실행기](infrastructure/gitops/applications/overlays/eks/) | Kustomize | [Application 5개](infrastructure/gitops/argocd/applications/eks/services/)가 각자의 태그에서 서비스별 Overlay를 직접 읽어 변경된 서비스만 배포 |
| [로컬 업무 서비스와 웹](infrastructure/gitops/applications/overlays/local/) | Kustomize | 웹을 포함한 6개 Deployment를 한 Application으로 관리 |
| [EKS API Gateway](infrastructure/gitops/applications/overlays/eks/api-gateway/) | Kustomize | 독립 Application에서 Core·Ops 라우팅 검증 후 배포하고 실패 시 [직전 정상 버전으로 복구](infrastructure/eks/docs/continuous-deployment.md#api-gateway-자동-롤백) |
| [MySQL·Redis·Elasticsearch·RabbitMQ](infrastructure/gitops/charts/) | 자체 Helm 차트 | MySQL 3개는 공통 차트와 각자의 설정을 사용하고 나머지 제품은 독립 차트로 관리 |
| [Qdrant·Prefect Server·Langfuse](infrastructure/gitops/official-charts/) | 공식 Helm 차트 | Argo CD Multiple Sources로 공식 차트와 Git의 환경별 values 파일을 연결 |

EKS의 Langfuse는 [공식 차트의 단일 설정 파일](infrastructure/gitops/official-charts/langfuse/eks/values.yaml)을 사용합니다. Argo CD가 네트워크 정책과 Service, 저장소 4개, MinIO 버킷 생성 Job, Web·Worker를 순서대로 동기화합니다.

공통 환경변수는 Kustomize Base에 두고 환경별 리소스·HPA·노드 배치·Secret 참조·PVC 이름은 Overlay에서 관리합니다. 로컬 [kind](infrastructure/gitops/kind/local.yaml) 초기 구성과 격리 검증에서도 서비스 Base와 데이터 차트를 재사용합니다. [평가 배포 안내](infrastructure/gitops/docs/evaluation-kubernetes.md)에서 기존 PVC 연결 방법을 확인할 수 있습니다.

EKS의 DB·외부 솔루션은 CPU·메모리, 노드 선택, 헬스체크 시간·횟수만 변경된 경우에 [실패한 Application의 설정을 자동 복구](infrastructure/eks/docs/continuous-deployment.md#helm-설정의-조건부-자동-롤백)합니다. 이미지, 차트, Secret 참조, PVC 연결이 함께 바뀌면 자동 복구 대상에서 제외합니다. 저장된 데이터는 되돌리지 않습니다.

Core·Catalog에서 공고를 실수로 삭제했다면 [삭제 시각과 건수](infrastructure/eks/docs/reliability.md#공고-삭제-시각과-건수로-선택하기)로 트랜잭션을 선택합니다. `--select-deletion`이 삭제 직전까지 별도 DB에 복원하고 공고 ID를 추출합니다. [일괄 복구](infrastructure/eks/docs/reliability.md#선택한-삭제-트랜잭션-일괄-복구)에서는 `--transaction`으로 해당 삭제 건만 대조합니다. 150건 중 2건이 이미 돌아왔다면 운영자가 나머지 148건을 한 번에 검토·승인할 수 있습니다. [개별 복구](infrastructure/eks/docs/reliability.md#삭제된-공고만-선택-복구)에서는 `--list-candidates`로 제목과 ID를 조회해 원하는 공고만 고릅니다. 두 방식 모두 운영 DB 연결과 이후 등록·수정된 데이터를 유지합니다.

EKS에서 업무 서비스나 평가 실행기 배포 실패가 확인되면 직전 정상 이미지와 설정으로 [자동 롤백](infrastructure/eks/docs/continuous-deployment.md#서비스별-자동-롤백)을 시도합니다. Core·Catalog·Ops는 [DB 하위 호환성 검사](infrastructure/eks/docs/continuous-deployment.md#db-하위-호환성-검사)를 거칩니다. Ops와 평가 실행기가 함께 변경됐다면 Ops부터 복구하고 실행기까지 정상임을 확인한 뒤 평가 접수를 이전 상태로 복원합니다. 복구에 성공해도 해당 실행의 웹 전환은 중단합니다.

[GitOps 구성과 배포 단위](infrastructure/gitops/README.md) · [EKS 배포 절차](infrastructure/eks/docs/argo-cd.md) · [GitHub Actions](.github/workflows/)

<a id="observability-roadmap"></a>

## 향후 도입 계획 · 서비스 관측성 확장

현재 EKS 배포 구성에서는 [Prometheus](infrastructure/gitops/docs/prometheus.md)가 Core·AI의 오류율과 응답 지연을 수집하고, [Grafana](infrastructure/gitops/docs/grafana.md)에서 Canary 버전과 기존 버전의 지표를 비교합니다. [Langfuse](#llmops-평가운영)는 AI 요청별 모델 입출력, 토큰 사용량, 비용과 평가 점수를 추적합니다.

앞으로는 AI 답변이 늦거나 실패했을 때 **같은 요청의 로그와 처리 시간을 서비스별로 확인**할 수 있도록 다음 순서로 확장할 예정입니다.

| 순서 | 도입 예정 기술 | 활용 목적 |
|---|---|---|
| 1 | Grafana Alloy · Loki | Alloy로 Gateway와 각 서비스의 로그를 수집하고 민감정보를 가린 뒤 Loki에 저장해 Grafana에서 요청 ID로 검색 |
| 2 | Node Exporter · kube-state-metrics | 노드의 CPU·메모리 사용량과 Pod의 준비 상태·재시작 횟수를 Prometheus로 수집해 장애 시점의 인프라 상태 확인 |
| 3 | Tempo · OpenTelemetry 계측 확대 | Core와 AI 사이의 기존 추적 정보를 활용해 Gateway부터 DB·검색·모델 호출까지 구간별 지연을 분석하고, 모델 입출력은 Langfuse에서 확인 |
| 4 | Alertmanager | Prometheus의 오류율·지연 경보를 서비스별로 묶고 중복 알림을 줄여 운영자에게 전달 |

**추가 검토 대상**은 Pyroscope와 Mimir입니다. 부하 테스트에서 함수별 CPU·메모리 사용량 분석이 필요해지면 Pyroscope를, 여러 클러스터의 메트릭을 장기간 통합 보관해야 할 때는 Mimir를 검토합니다.

<a id="demos"></a>
<a id="웹-수행-결과"></a>
<a id="모바일-앱-수행-결과"></a>
<a id="llmops-운영-화면-시연"></a>

## 화면 시연

아래 영상은 2026년 10월 14~15일에 촬영한 팀 프로젝트 화면입니다. 이후 추가한 보안 검토와 프롬프트 자동 비교 기능은 위의 구현 링크에서 확인할 수 있습니다.

| 공고 원문 질문과 인용 근거 | LLMOps 성능 대시보드 |
|---|---|
| ![웹에서 공고 근거 확인](docs/assets/demos/web/2026-10-14/web-source-qa.gif) | ![저장된 평가 결과 조회](docs/assets/demos/llmops/2026-10-15/ops-dashboard.gif) |

[웹 시연 전체](docs/assets/demos/web/2026-10-14/) · [모바일 시연 전체](docs/assets/demos/mobile/2026-10-15/) · [LLMOps 운영 화면 시연](docs/assets/demos/llmops/2026-10-15/)

<a id="기술-스택"></a>
<a id="저장소-구성"></a>
<a id="문서-안내"></a>

## 기술 스택과 저장소 구성

| 경로 | 주요 기술 |
|---|---|
| [웹](frontend/web/) · [모바일](frontend/mobile/) · [공통 API 계약](frontend/packages/shared/) | TypeScript, React, Vite, React Native, Expo |
| [Core](backend/core-service/) · [Catalog](backend/catalog-service/) | Kotlin, Spring Boot, MyBatis, Flyway, MySQL |
| [AI](backend/ai-service/) · [Ops](backend/ops-service/) | Python, FastAPI, Django REST Framework, OpenAI, LangChain, LangGraph |
| [평가](llm-evaluation-pipelines/) · [운영 환경](infrastructure/llmops/) | Prefect, DeepEval, Langfuse |
| [인프라](infrastructure/) | Docker Compose, Kubernetes, Kustomize, Helm, GitHub Actions, Argo CD |

<a id="로컬-시작"></a>

## 로컬 실행

[통합 Compose 개발 안내](docs/ops-monorepo-migration.md#로컬-개발-시작)에 따라 `.env`, `backend/ops-service/.env`, `.env.compose`를 준비한 후 저장소 루트에서 실행합니다. Core와 Catalog에는 동일한 32자 이상의 `CATALOG_INTERNAL_TOKEN`을 설정하고 [AI·Ops의 Langfuse 설정](docs/local-start.md#선택적-통합-compose-개발)을 맞춥니다. 자동 색인과 AI 기능을 활성화하면 외부 API 사용료가 발생할 수 있습니다.

```bash
python3 infrastructure/scripts/check-compose.py
docker compose --env-file .env.compose config --quiet
docker compose --env-file .env.compose up -d --build
```

기본 접속 주소는 웹 `http://localhost:5173`, Core API `http://localhost:8080`입니다.

[웹·모바일 개발](docs/local-start.md#웹모바일-개발) · [LLMOps 실행 환경](infrastructure/llmops/README.md) · [로컬 GitOps 설정](infrastructure/gitops/docs/local-auto-sync.md) · [전체 문서](docs/README.md)

<a id="팀-소개"></a>

## 프로젝트 출처

- **원본 팀 프로젝트** · [SKN34-4th-1Team](https://github.com/ilil1/SKN34-4th-1Team) — [김건우(PM)](https://github.com/ilil1), [김동섭](https://github.com/20220348-kim), [이성민](https://github.com/lsm15111)
- **후속 개선** · [김건우](https://github.com/ilil1) — LLMOps, 프롬프트 관리, AI 보안, Kubernetes 배포 구성
- **이전 기록** · [기존 README의 상세 구성도·ERD·시연·팀 회고](https://github.com/ilil1/GovBiz/blob/5417c98525dbf60a1e74740abe311b4242413c91/README.md)
