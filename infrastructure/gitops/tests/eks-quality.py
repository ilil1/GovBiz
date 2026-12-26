"""Use the production PromQL and Prometheus version with deterministic time series."""
from pathlib import Path
import subprocess
import sys
import tempfile

import yaml

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parents[1]))
from infrastructure.gitops.scripts.helm import prometheus_chart

objects = prometheus_chart.render()
metrics = next(row["data"]["prometheus.yml"] for row in objects if row["kind"] == "ConfigMap")
image = next(row["spec"]["template"]["spec"]["containers"][0]["image"]
             for row in objects if row["kind"] == "Deployment")


def example(job, requests, errors, slow, up, expected):
    analysis = yaml.safe_load((root / f"applications/overlays/eks/{job}-service/analysis.yaml").read_text())
    query = analysis["spec"]["metrics"][0]["provider"]["prometheus"]["query"].replace("{{args.hash}}", "candidate")
    series = []
    other = "ai" if job == "core" else "core"
    for service, revision in ((job, "candidate"), (job, "stable"), (other, "candidate")):
        labels = f'job="{service}",revision="{revision}"'
        for metric, value in (("requests", requests), ("errors", errors), ("slow", slow)):
            signal = '' if metric == "requests" else ',signal="' + metric + '"'
            if revision == "stable" or service != job:
                value = 100 if metric == "requests" else 0
            if value is None:
                continue
            series.append({"series": f"govbiz_{service}_{metric}_total{{{labels}{signal}}}", "values": f"0+{value}x16"})
        series.append({"series": f"up{{{labels}}}", "values": f"{up}+0x16"})
    return {"interval": "10s", "input_series": series, "promql_expr_test": [
        {"expr": query, "eval_time": "150s", "exp_samples": [{"labels": "{}", "value": expected}]}]}


def core_drill(errors=0, slow=0, *, missing=None, up=1, expected):
    """The kind proxy injects faults, while the real Core only handles excluded health calls."""
    analysis = yaml.safe_load((root / "scripts/smoke/core_canary/analysis.yaml").read_text())
    query = analysis["spec"]["metrics"][0]["provider"]["prometheus"]["query"].replace("{{args.scenario}}", "trial")
    series = [{"series": 'up{job="core"}', "values": str(up)}]
    for name, value in (("samples", 100), ("errors", errors), ("slow", slow)):
        series.append({"series": f'core_probe_{name}{{scenario="trial"}}', "values": str(value)})
    for name in ("requests", "errors", "slow", "duration_seconds"):
        if name != missing:
            series.append({"series": f'govbiz_core_{name}_total{{job="core"}}', "values": "0"})
    return {"input_series": series, "promql_expr_test": [
        {"expr": query, "eval_time": "0s", "exp_samples": [{"labels": "{}", "value": expected}]}]}


with tempfile.TemporaryDirectory() as tmp:
    cases = [(20, 1, 0, 1, 0.05), (10, 1, 0, 1, 0.1), (10, 0, 2, 1, 0.2),
             (1, 0, 0, 1, -1), (10, 0, 0, 0, -1)]
    tests = [example(job, *case) for job in ("core", "ai") for case in cases]
    tests.append(example("ai", 10, None, 0, 1, -1))
    tests.extend([core_drill(expected=0), core_drill(errors=100, expected=1), core_drill(slow=100, expected=1),
                  core_drill(missing="duration_seconds", expected=-1), core_drill(up=0, expected=-1)])
    (Path(tmp) / "tests.yml").write_text(yaml.safe_dump({"tests": tests}))
    (Path(tmp) / "prometheus.yml").write_text(metrics)
    command = ["docker", "run", "--rm", "--network", "none", "--user", "0", "-v", tmp + ":/work:ro",
               "--entrypoint", "/bin/promtool", image]
    subprocess.run([*command, "check", "config", "/work/prometheus.yml"], check=True)
    subprocess.run([*command, "test", "rules", "/work/tests.yml"], check=True)
