"""O4의 스냅샷에서 장비 의존 시간은 제외하고 실제 모델 결과와 대조한다."""
import json

from evaluate import HERE, WEB, cases, detect, measure, REVISION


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


def test_joint_applicant_names_and_boundaries():
    samples = list(cases("joint_regression.txt"))
    assert len(samples) == 20
    assert sum(len(expected) for _, expected in samples) == 25
    for text, expected in samples:
        assert detect("komask", text) == expected


def test_joint_applicant_evaluation_is_separate_and_preserves_recall():
    samples = list(cases("joint_applicants.txt"))
    used = {text for file in ("cases.txt", "development.txt", "joint_regression.txt") for text, _ in cases(file)}
    assert len({text for text, _ in samples} - used) == len(samples) == 20
    result = measure("komask", samples)
    assert result["tp"] == 25
    assert result["fn"] == 0
    assert result["fp"] == 0


def test_cost_sharing_preserves_exact_personal_data_spans():
    samples = list(cases("cost_regression.txt"))
    assert len(samples) == 40
    for text, expected in samples:
        assert detect("komask", text) == expected


def test_cost_sharing_evaluation_is_separate_and_preserves_personal_data():
    samples = list(cases("cost_sharing.txt"))
    sources = ("cases.txt", "development.txt", "joint_regression.txt", "joint_applicants.txt", "cost_regression.txt")
    used = {text for file in sources for text, _ in cases(file)}
    assert len({text for text, _ in samples} - used) == len(samples) == 20
    assert sum(len(expected) for _, expected in samples) == 11
    for text, expected in samples:
        assert detect("komask", text) == expected
