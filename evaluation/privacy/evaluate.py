"""합성 문장에서 유형과 시작·끝 위치가 모두 일치해야 정탐으로 계산한다."""
import argparse
import json
import math
import re
from pathlib import Path
from statistics import mean
from time import perf_counter_ns

from app.ai_guardrails import _entities, _recognizers, personal_data
from app.komask_assets import REVISION

HERE = Path(__file__).resolve().parent
WEB = HERE.parents[1] / "frontend/web/src/presentation/features/ops/privacyBenchmark.json"


def cases(filename="cases.txt"):
    for line in (HERE / filename).read_text().splitlines():
        text, expected, last = "", set(), 0
        for match in re.finditer(r"\[([A-Z_]+)\|([^]]+)\]", line):
            text += line[last:match.start()]
            expected.add((match[1], len(text), len(text) + len(match[2])))
            text += match[2]
            last = match.end()
        text += line[last:]
        if not text or "[" in text or "]" in text:
            raise ValueError("잘못된 평가 문항")
        yield text, expected


def detect(method, text):
    if method == "regex":
        return {(k, m.start(), m.end()) for k, (pattern, _) in _entities.items()
                for m in re.finditer(pattern, text, re.I)}
    if method == "presidio":
        hits = [h for r in _recognizers for h in r.analyze(text, r.supported_entities)]
    else:
        hits = personal_data(text)
    return {(h.entity_type, h.start, h.end) for h in hits}


def measure(method, samples):
    tp = fp = fn = 0
    elapsed = []
    detect(method, "검사 준비")
    for text, expected in samples:
        for _ in range(3):
            start = perf_counter_ns()
            found = detect(method, text)
            elapsed.append((perf_counter_ns() - start) / 1e6)
        tp += len(expected & found)
        fp += len(found - expected)
        fn += len(expected - found)
    return dict(method=method, tp=tp, fp=fp, fn=fn, meanMs=round(mean(elapsed), 3),
                p95Ms=round(sorted(elapsed)[math.ceil(len(elapsed) * .95) - 1], 3),
                precision=round(100*tp/max(1, tp+fp), 1), recall=round(100*tp/max(1, tp+fn), 1),
                f1=round(200*tp/max(1, 2*tp+fp+fn), 1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--write-web", action="store_true")
    options.add_argument("--joint-applicants", dest="sample_file", action="store_const", const="joint_applicants.txt")
    options.add_argument("--cost-sharing", dest="sample_file", action="store_const", const="cost_sharing.txt")
    args = parser.parse_args()
    samples = list(cases(args.sample_file or "cases.txt"))
    methods = ("komask",) if args.sample_file else ("regex", "presidio", "komask")
    report = dict(revision=REVISION, samples=len(samples), negatives=sum(not exp for _, exp in samples),
                  results=[measure(method, samples) for method in methods])
    output = json.dumps(report, indent=2)
    print(output)
    if args.write_web:
        WEB.write_text(output + "\n")
