"""Exercise the rendered provisioning files and all dashboard queries without EKS or public ports."""
import base64
import hashlib
import json
import math
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

import yaml

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parents[1]))
from infrastructure.gitops.scripts.helm import prometheus_chart

chart = root / "official-charts/grafana"
values = chart / "eks"
lock = yaml.safe_load((chart / "chart.lock.yaml").read_text())
archive = chart / f"grafana-{lock['version']}.tgz"


def run(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.PIPE if "wget" in args else None).strip()


if hashlib.sha256(archive.read_bytes()).hexdigest() != lock["sha256"]:
    raise ValueError("Grafana chart checksum mismatch")
config, service, deployment = yaml.safe_load_all(run(
    "helm", "template", "govbiz-grafana", archive, "-n", "govbiz-observability", "-f", values / "values.yaml"))
dashboard = next(row for row in yaml.safe_load_all(run("kubectl", "kustomize", values)) if row["kind"] == "ConfigMap")
grafana = deployment["spec"]["template"]["spec"]["containers"][0]["image"]
prometheus = next(row["spec"]["template"]["spec"]["containers"][0]["image"]
                  for row in prometheus_chart.render()
                  if row["kind"] == "Deployment")
name = "grafana-check-" + secrets.token_hex(6)
password = secrets.token_urlsafe(24)
auth = base64.b64encode(("admin:" + password).encode()).decode()


def api(path):
    return json.loads(run("docker", "exec", name + "-prom", "wget", "-qO-", "-T", "5",
                          "--header", "Authorization: Basic " + auth, "http://grafana:3000/api/" + path))


def check():
    for _ in range(75):
        try:
            actual = api("dashboards/uid/govbiz-canary")["dashboard"]
            if api("datasources/uid/govbiz-prometheus/health")["status"] == "OK":
                # Allow two rule evaluations even on a warm Grafana start.
                time.sleep(2)
                break
        except subprocess.CalledProcessError:
            if run("docker", "inspect", "--format", "{{.State.Running}}", containers[-1]) != "true":
                raise RuntimeError("Grafana stopped before provisioning") from None
        time.sleep(2)
    else:
        raise RuntimeError("Grafana failed to load the dashboard or reach Prometheus")
    panels = [p for p in actual["panels"] if p["type"] == "timeseries"]
    assert len(panels) == 8
    for panel in panels:
        query = panel["targets"][0]["expr"]
        samples = api("datasources/proxy/uid/govbiz-prometheus/api/v1/query?query=" + quote(query, safe=""))
        observed = {s["metric"]["revision"]: float(s["value"][1]) for s in samples["data"]["result"]}
        assert set(observed) == {"stable", "candidate"}, (panel["title"], observed)
        for revision, multiplier in (("stable", 1), ("candidate", 2)):
            if panel["title"].startswith("AI"):
                multiplier *= 3
            if "requests_total" in query and " / " not in query:
                assert observed[revision] > 0
            else:
                expected = (0.01 if "errors_total" in query else 0.03 if "slow_total" in query else 0.5)
                assert math.isclose(observed[revision], expected * multiplier, rel_tol=1e-5), observed
    print("PASS: Grafana dashboard, Prometheus connection and eight panels with two revisions")


with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp)
    # Recording rules create monotone synthetic counters with known ratios.
    rules = []
    for job in ("core", "ai"):
        for rev, factor in (("stable", 1), ("candidate", 2)):
            if job == "ai":
                factor *= 3
            for key, rate in (("requests", 100), ("errors", factor), ("slow", 3 * factor),
                              ("duration_seconds", 50 * factor)):
                rules.append({"record": f"govbiz_{job}_{key}_total", "expr": f"vector(time() * {rate})",
                              "labels": {"job": job, "revision": rev}})
    (folder / "rules.yml").write_text(yaml.safe_dump({"groups": [{"name": "fixture", "rules": rules}]}))
    (folder / "prom.yml").write_text("global: {evaluation_interval: 1s}\nrule_files: [/fixture/rules.yml]\n")
    mounts = []
    for path, content in {
        "/etc/grafana/grafana.ini": config["data"]["grafana.ini"],
        "/etc/grafana/provisioning/datasources/prom.yaml": config["data"]["datasources.yaml"],
        "/etc/grafana/provisioning/dashboards/provider.yaml": config["data"]["dashboardproviders.yaml"],
        "/var/lib/grafana/dashboards/govbiz/canary.json": dashboard["data"]["canary.json"],
    }.items():
        source = folder / Path(path).name
        source.write_text(content)
        mounts.extend(["-v", f"{source}:{path}:ro"])
    folder.chmod(0o755)
    run("docker", "network", "create", "--internal", name)
    containers = []
    try:
        containers.append(run("docker", "run", "-d", "--network", name, "--name", name + "-prom",
                              "--network-alias", "core-prometheus.govbiz-observability.svc", "-v", f"{tmp}:/fixture:ro",
                              prometheus, "--config.file=/fixture/prom.yml"))
        containers.append(run("docker", "run", "-d", "--network", name, "--network-alias", "grafana",
                              "--tmpfs", "/var/lib/grafana-search:uid=472,gid=472", *mounts,
                              "-e", "GF_SECURITY_ADMIN_PASSWORD=" + password, grafana))
        check()
    except Exception:
        if len(containers) == 2:
            subprocess.run(["docker", "logs", "--tail", "8", containers[-1]], check=False)
        raise
    finally:
        for container in containers:
            subprocess.run(["docker", "rm", "-fv", container], check=False)
        run("docker", "network", "rm", name)
