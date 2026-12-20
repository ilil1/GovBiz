# 한국어 개인정보 탐지 평가

지원사업 질의와 답변을 본뜬 가상 문장으로 평가한다. 실제 사용자 기록이나 외부 API를 사용하지 않는다.

- `cases.txt`는 O4에 표시하는 고정 비교용 50문장이다. 개인정보가 없는 문장 15개와 개인정보 39개가 포함된 문장 35개로 구성했다. 공동 신청인 문항에서 발견한 오류를 수정했으므로 이 결과는 회귀 비교에 사용한다.
- `development.txt` 48문장과 `joint_regression.txt` 20문장은 개발과 회귀 테스트에 사용한다.
- `joint_applicants.txt`는 수정 후 별도로 작성한 공동 신청 평가용 20문장이다. 이름 25개를 포함한 12문장과 이름이 없는 8문장으로 구성했다. 이 표본으로 규칙을 다시 조정하면 독립 평가용 문장을 새로 준비한다.

유형과 문자 구간이 모두 같을 때만 정탐이다. 잘못된 구간은 오탐과 누락에 모두 포함한다. 이메일·전화번호·주민등록번호·사업자등록번호에 동일한 규칙을 사용하고 마지막 방식에서 이름·상세 주소·계좌번호를 추가한다. 따라서 F1 차이는 탐지 대상 확장 효과를 포함한다. 동일 유형에서 NER만의 개선 폭이나 운영 정확도로 해석하지 않는다.

모델을 미리 로드하고 문장별로 세 번 실행해 로컬 CPU 평균과 P95를 구한다. 파일 읽기, 마스킹, 네트워크 시간은 제외한다. 하드웨어나 동시 작업에 따라 시간은 달라진다. 평가 결과는 [O4에 포함되는 스냅샷](../../frontend/web/src/presentation/features/ops/privacyBenchmark.json)으로 저장한다. O4의 기간별 운영 집계와는 별개다.

저장소 루트에서 다음 명령을 실행한다. 결과만 보려면 --write-web 옵션을 생략한다.

```bash
cd backend/ai-service
uv run --locked --extra dev python -m app.komask_assets
PYTHONPATH=. uv run --locked --extra dev python ../../evaluation/privacy/evaluate.py --write-web
PYTHONPATH=. uv run --locked --extra dev python ../../evaluation/privacy/evaluate.py --joint-applicants
uv run --locked --extra dev python -m pytest ../../evaluation/privacy
```

공동 신청인 이름과 조사를 구분하도록 수정한 전후를 같은 표본으로 비교했다. 아래 수치는 합성 문장에 한정된다.

| 평가 표본 | 정탐 | 오탐 | 누락 | F1 |
| --- | ---: | ---: | ---: | ---: |
| O4 고정 50문장, 7종 | 35 → 36 | 0 → 0 | 4 → 3 | 94.6% → 96.0% |
| 공동 신청 별도 20문장, 이름 | 18 → 25 | 1 → 1 | 7 → 0 | 81.8% → 98.0% |

O4 표본에는 배송 주소 1건과 계좌번호 2건의 누락이 남았다. 별도 표본에서는 '자부담'을 이름으로 오인했다. `--joint-applicants`는 현재 코드로 별도 표본만 평가하며 O4 파일은 변경하지 않는다.
