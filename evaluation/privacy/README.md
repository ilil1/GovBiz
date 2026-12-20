# 한국어 개인정보 탐지 평가

지원사업 질의와 답변을 본뜬 가상 문장으로 평가한다. 개발 중 오탐을 확인한 48문장(development.txt)은 보고 수치에서 제외한다. cases.txt의 별도 50문장은 개인정보 없는 문장 15개와 개인정보 39개가 포함된 문장 35개로 구성했다. 실제 사용자 기록이나 외부 API를 사용하지 않는다.

유형과 문자 구간이 모두 같을 때만 정탐이다. 잘못된 구간은 오탐과 누락에 모두 포함한다. 이메일·전화번호·주민등록번호·사업자등록번호에 동일한 규칙을 사용하고 마지막 방식에서 이름·상세 주소·계좌번호를 추가한다. 따라서 F1 차이는 탐지 대상 확장 효과를 포함한다. 동일 유형에서 NER만의 개선 폭이나 운영 정확도로 해석하지 않는다.

모델을 미리 로드하고 문장별로 세 번 실행해 로컬 CPU 평균과 P95를 구한다. 파일 읽기, 마스킹, 네트워크 시간은 제외한다. 하드웨어나 동시 작업에 따라 시간은 달라진다. 평가 결과는 [O4에 포함되는 스냅샷](../../frontend/web/src/presentation/features/ops/privacyBenchmark.json)으로 저장한다. O4의 기간별 운영 집계와는 별개다.

저장소 루트에서 다음 명령을 실행한다. 결과만 보려면 --write-web 옵션을 생략한다.

```bash
cd backend/ai-service
uv run --locked --extra dev python -m app.komask_assets
PYTHONPATH=. uv run --locked --extra dev python ../../evaluation/privacy/evaluate.py --write-web
uv run --locked --extra dev python -m pytest ../../evaluation/privacy
```

이번 평가에서 누락된 항목은 공동 신청인 중 두 번째 이름, 배송 문구에 들어간 주소, 계좌번호 두 건이다. 표본 수가 작으며 새 규칙을 이 문장으로 조정하면 독립 평가용 표본을 다시 준비해야 한다.
