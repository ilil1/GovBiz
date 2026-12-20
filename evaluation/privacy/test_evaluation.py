"""O4의 스냅샷에서 장비 의존 시간은 제외하고 실제 모델 결과와 대조한다."""
import json

from evaluate import HERE, WEB, cases, measure, REVISION


def test_published_metrics_match_the_pinned_local_model():
    samples = list(cases())
    report = json.loads(WEB.read_text())
    assert report["revision"] == REVISION
    assert report["samples"] == len(samples)
    assert report["negatives"] == sum(not expected for _, expected in samples)
    assert not set((HERE / "cases.txt").read_text().splitlines()).intersection(
        (HERE / "development.txt").read_text().splitlines()
    )
    assert [row["method"] for row in report["results"]] == ["regex", "presidio", "komask"]
    for saved in report["results"]:
        computed = measure(saved["method"], samples)
        for key, value in computed.items():
            if key not in ("meanMs", "p95Ms"):
                assert saved[key] == value
