"""Prepare deployment-specific Helm manifests for the offline configuration check."""
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from infrastructure.gitops.scripts.helm import argocd

GITOPS = ROOT / "infrastructure/gitops"
OFFICIAL = GITOPS / "official-charts"


def deployments():
    for env in ("local", "eks"):
        yield f"{env}-argo-cd", argocd.chart_args(env), argocd.helm_env()
        platform = GITOPS / "argocd/applications" / env / "platform"
        for file in sorted(platform.rglob("*.yaml")):
            app = yaml.safe_load(file.read_text())
            if not app or app.get("kind") != "Application":
                continue
            spec = app["spec"]
            namespace = spec["destination"]["namespace"]
            sources = spec.get("sources") or [spec["source"]]
            for source in sources:
                if "helm" not in source:
                    continue
                config = source["helm"]
                name = config["releaseName"]
                if "chart" in source:
                    values = ROOT / config["valueFiles"][0].removeprefix("$values/")
                    chart = values.parent.parent / f"{source['chart']}-{source['targetRevision']}.tgz"
                else:
                    chart = ROOT / source["path"]
                args = [name, chart, "-n", namespace]
                for value in config["valueFiles"]:
                    path = ROOT / value.removeprefix("$values/") if value.startswith("$values/") else chart / value
                    args.extend(["-f", path])
                yield f"{env}-{name}", args, None
                if env == "local" and "chart" not in source:
                    profile = name.removeprefix("govbiz-data-")
                    yield f"integration-test-{profile}", [
                        f"smoke-{profile}", *args[1:], "-f", chart / "environments/integration-test/values.yaml"
                    ], None
            for source in sources:
                if "path" in source and (ROOT / source["path"] / "Chart.yaml").is_file() and "helm" not in source:
                    yield f"{env}-{app['metadata']['name']}-pdb", [
                        sources[0]["helm"]["releaseName"], ROOT / source["path"], "-n", namespace
                    ], None
    for product, namespace in (("langfuse", "govbiz-observability"), ("prefect", "govbiz-evaluation"),
                               ("qdrant", "govbiz-msa")):
        folder = OFFICIAL / product
        archive, = folder.glob("*.tgz")
        yield f"integration-test-{product}", [
            product, archive, "-n", namespace, "-f", folder / "integration-test/values.yaml"
        ], None


def render(output):
    output.mkdir(mode=0o700)
    charts = set()
    for name, args, env in deployments():
        if not name or Path(name).name != name:
            raise ValueError("Invalid Helm release filename")
        print(f"Rendering {name}", flush=True)
        raw = subprocess.check_output(["helm", "template", *args, "--skip-tests", "--include-crds"],
                                      env=env, timeout=60)
        if not raw.strip():
            raise ValueError(f"Empty release: {name}")
        with (output / f"{name}.yaml").open("xb") as file:
            file.write(raw)
        charts.add(Path(args[1]))
    expected = {p.parent for p in GITOPS.rglob("Chart.yaml")} | set(OFFICIAL.glob("*/*.tgz"))
    if expected - charts:
        raise ValueError(f"Unrendered charts: {expected - charts}")


if __name__ == "__main__":
    render(Path(sys.argv[1]))
