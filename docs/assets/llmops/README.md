# LLMOps README 구조도

[메인 README](../../../README.md#llmops-평가운영)의 **평가·운영 기능을 설명하던 이미지 원본**입니다.
현재 메인 README는 시스템 아키텍처와 스타일을 통일한 Mermaid 흐름도를 사용하며, 해당 Markdown에서 직접 수정합니다.
아래 PNG·SVG는 기존 그림을 참고할 수 있도록 보존합니다.
배포 네트워크나 모든 서비스의 HTTP 호출 관계를 나타내는 그림은 아닙니다.

- [PNG](llmops-evaluation-flow.png): 기존 이미지, 2880 × 2864px.
- [SVG](llmops-evaluation-flow.svg): 문구·색상·배치를 편집할 수 있는 원본, 1440 × 1432 viewBox.
- 구성 근거: [Ops 기능·API](../../../backend/ops-service/README.md),
  [실행 환경](../../../infrastructure/llmops/README.md),
  [공유 검토 기록](../../ops-local-review-copy.md).

첨부 예시의 연한 녹색·파란색 영역, 둥근 카드와 위에서 아래로 이어지는 구성을 참고해 새로 작성했습니다.
예시 이미지의 LangGraph 흐름이나 로고를 복제하지 않았습니다.

## 그림을 읽는 순서

1. **접수** 단계에서 Ops는 Core로 관리자 세션을 확인하고 Prefect에 평가를 요청합니다. 새 모델을 호출할 때는 예산을 예약합니다.
2. **실행** 단계에서 상시 실행기는 저장 답변을 재평가하거나 고정된 근거로 새 답변을 만듭니다.
3. **분석** 단계에서 평가 엔진이 후보·기준의 점수를 비교합니다. 실행기는 문항별 점수를 Langfuse에 등록하고 최종 결과를 Ops에 전송합니다.
4. **검토** 단계에서 관리자는 React에서 Ops에 저장된 비교 결과를 확인하고 다음 평가에 사용할 기준을 지정합니다.

## 수정·렌더링

SVG는 외부 이미지·스크립트·네트워크 참조 없이 텍스트와 벡터 도형으로 구성합니다.
PNG의 한글은 저장소의 [NanumGothic](../../../backend/core-service/src/main/resources/fonts/NanumGothic-Regular.ttf)으로
렌더링했습니다. 글꼴 라이선스는 [SIL OFL](../../../backend/core-service/src/main/resources/fonts/OFL-NanumGothic.txt)입니다.
SVG 자체에는 글꼴을 포함하지 않으므로 보는 환경에 따라 대체 글꼴이 사용될 수 있습니다.
이 PNG·SVG를 수정해도 현재 메인 README의 Mermaid 흐름도에는 반영되지 않습니다.

SVG를 수정한 뒤 NanumGothic을 사용할 수 있는 문서 도구 환경에서 Sharp로 PNG를 다시 렌더링합니다.
아래는 저장소 루트를 기준으로 한 예시입니다. Sharp는 그림 제작 도구이며 애플리케이션 의존성을
추가할 필요가 없습니다. `NODE_PATH`는 Sharp가 설치된 별도 도구의 `node_modules` 경로를 가리킵니다.

```bash
NODE_PATH=/path/to/document-tools/node_modules node <<'JS'
const sharp = require('sharp');
sharp('docs/assets/llmops/llmops-evaluation-flow.svg', { density: 144 })
  .png()
  .toFile('docs/assets/llmops/llmops-evaluation-flow.png');
JS
```

한글과 줄바꿈, 카드 안의 글자 잘림, 화살표·문구의 겹침을 PNG에서 확인한 후 SVG와 함께 반영합니다.
