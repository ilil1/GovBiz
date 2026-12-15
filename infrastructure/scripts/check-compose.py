"""Validate the combined model and optionally smoke-test Django in an isolated project."""

import argparse
import json
import os
import re
import socket
import subprocess
import tempfile
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT
DJANGO = ROOT / "backend" / "ops-service"
EXISTING_VOLUMES = {
    "elasticsearch-data": "govbiz_elasticsearch-data",
    "rabbitmq-data": "govbiz_rabbitmq-data",
    "redis-data": "govbiz_redis-data",
    "mysql-data": "govbiz_mysql-data",
    "qdrant-data": "govbiz_qdrant-data",
    "ops-mysql-data": "govbiz4-django_mysql-data",
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def unused_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def write_env(path, values):
    path.write_text(
        "".join(f"{key}={value}\n" for key, value in values.items()),
        encoding="utf-8",
    )


def run(command, environment, *, capture=False):
    return subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        check=True,
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )


def validate(model, project):
    services = model["services"]
    require(
        {
            "web",
            "core-service",
            "catalog-service",
            "catalog-mysql",
            "ai-service",
            "mysql",
            "elasticsearch",
            "qdrant",
            "redis",
            "rabbitmq",
            "demo-seed",
            "ops-service",
            "ops-bootstrap",
            "ops-mysql",
        }
        <= services.keys(),
        "A required service is missing.",
    )
    require(
        not {"db", "core-api", "django-api", "django-mysql"}.intersection(services),
        "A retired runtime service name leaked into the model."
    )
    require(
        set(services["ops-service"]["depends_on"]) == {"ops-mysql", "ops-bootstrap"}
        and services["ops-service"]["depends_on"]["ops-bootstrap"]["condition"]
        == "service_completed_successfully",
        "Django must wait for its database and local review bootstrap.",
    )
    bootstrap = services["ops-bootstrap"]
    for name in ("ai-service", "ops-service", "ops-bootstrap"):
        require(
            services[name]["environment"]["LLMOPS_PROMPT_RELEASES_ENABLED"] == "true",
            f"Operational prompts must be enabled by default for {name}.",
        )
    require(
        services["ai-service"]["environment"]["LANGFUSE_ENABLED"] == "true",
        "AI must enable Langfuse for operational prompts.",
    )
    require(
        bootstrap["command"]
        == ["python", "manage.py", "bootstrap_ops", "--local-reviews"]
        and bootstrap["environment"]["LLMOPS_LOCAL_SEED_ENABLED"] == "false"
        and set(bootstrap["depends_on"]) == {"ops-mysql"}
        and bootstrap["depends_on"]["ops-mysql"]["condition"] == "service_healthy"
        and not bootstrap.get("ports")
        and not bootstrap.get("profiles"),
        "Default Compose must initialize the schema without importing historical evaluations.",
    )
    require(
        services["ops-service"]["environment"]["DB_HOST"] == "ops-mysql",
        "Django database DNS is incorrect.",
    )
    require(
        "ops-service"
        in services["ops-service"]["environment"]["DJANGO_ALLOWED_HOSTS"].split(","),
        "The integrated Django hostname must be allowed.",
    )
    require(
        services["web"]["environment"]["VITE_DEV_PROXY_TARGET"]
        == "http://core-service:8080",
        "The existing frontend proxy changed.",
    )
    require(
        services["web"]["environment"]["OPS_DEV_PROXY_TARGET"] == "http://ops-service:8000"
        and services["ops-service"]["environment"]["CORE_API_URL"] == "http://core-service:8080",
        "The web and Ops must use the same Core authentication server.",
    )
    # Distinct fixture values catch accidental environment leakage between includes.
    for service, expected in (
        ("mysql", "app-root-fixture"),
        ("ops-mysql", "django-root-fixture"),
    ):
        require(
            services[service]["environment"]["MYSQL_ROOT_PASSWORD"] == expected,
            f"Environment isolation failed for {service}.",
        )
    require(
        services["ops-service"]["environment"]["DB_PASSWORD"] == "django-user-fixture",
        "Django did not receive its selected environment file.",
    )
    require(
        bootstrap["environment"]["DB_PASSWORD"] == "django-user-fixture"
        and bootstrap["environment"]["CORE_API_URL"] == "http://core-service:8080",
        "Bootstrap must inherit the same database and Core environment as Ops.",
    )
    require(
        services["core-service"]["environment"]["SPRING_DATASOURCE_PASSWORD"]
        == "app-user-fixture",
        "The Core API did not receive its selected environment file.",
    )
    core = services["core-service"]["environment"]
    catalog = services["catalog-service"]["environment"]
    require(core["CATALOG_PROJECTION_ENABLED"] == "true", "Default Core must use Catalog projection.")
    require(core["CATALOG_SERVICE_URL"] == "http://catalog-service:8081", "Incorrect Catalog DNS.")
    require(core["CATALOG_INTERNAL_TOKEN"] == catalog["CATALOG_INTERNAL_TOKEN"]
            == "root-compose-catalog-fixture-token-never-use", "Catalog token isolation failed.")
    for flag in ("BIZINFO_SYNC_ENABLED", "KSTARTUP_SYNC_ENABLED", "MSIT_SYNC_ENABLED",
                 "CNTRADE_NOTICE_SYNC_ENABLED", "SUPPORT_PROGRAM_INDEX_ENABLED"):
        require(core[flag] == "false", "Default Core must not own source/index writes: " + flag)
        require(catalog[flag] == "false", "Fixture must not activate paid source/index work: " + flag)
    for key in ("DATA_GO_KR_SERVICE_KEY", "KSTARTUP_API_KEY", "MSIT_API_KEY", "CNTRADE_NOTICE_API_KEY"):
        require(core[key] == "", "Source credentials must not reach Core: " + key)
    require(catalog["SPRING_DATASOURCE_URL"].startswith("jdbc:mysql://catalog-mysql:3306/"),
            "Catalog must use its own database.")
    for key in ("SPRING_DATASOURCE_URL", "SPRING_DATASOURCE_USERNAME", "SPRING_DATASOURCE_PASSWORD"):
        require(core[key] != catalog[key], "Database credentials must not be shared: " + key)
    require(not services["catalog-mysql"].get("ports"), "Do not expose Catalog DB on the host.")

    for name, path in {
        "web": APP,
        "core-service": APP / "backend/core-service",
        "catalog-service": APP / "backend/catalog-service",
        "ai-service": APP,
        "elasticsearch": APP / "infrastructure/elasticsearch",
        "ops-service": APP,
        "ops-bootstrap": APP,
    }.items():
        build = services[name]["build"]
        require(
            Path(build["context"]).resolve() == path.resolve(),
            f"Wrong build path: {name}",
        )
        require(
            (path / build.get("dockerfile", "Dockerfile")).is_file(),
            f"Missing Dockerfile: {name}",
        )
    for name, service in services.items():
        for mount in service.get("volumes", []):
            if mount["type"] == "bind":
                require(Path(mount["source"]).exists(), f"Missing bind source: {name}")
        for port in service.get("ports", []):
            require(
                port.get("host_ip") == "127.0.0.1", f"Non-local published port: {name}"
            )

    web_mounts = {v["target"]: v for v in services["web"]["volumes"]}
    require(
        services["web"]["working_dir"] == "/app/frontend/web",
        "The web development server must run in its workspace.",
    )
    for target, source in (
        ("/app/frontend/web", APP / "frontend/web"),
        ("/app/frontend/mobile/package.json", APP / "frontend/mobile/package.json"),
        ("/app/frontend/packages/shared", APP / "frontend/packages/shared"),
        ("/app/pnpm-lock.yaml", APP / "pnpm-lock.yaml"),
    ):
        require(
            Path(web_mounts[target]["source"]).resolve() == source.resolve(),
            f"Incorrect web workspace mount: {target}",
        )
    require(
        web_mounts["/app/node_modules"]["source"] == "web-workspace-node-modules",
        "The old single-app dependency cache must not be reused as the workspace root.",
    )

    django_mounts = {v["target"]: v for v in services["ops-service"]["volumes"]}
    require(
        Path(django_mounts["/app/config"]["source"]).resolve()
        == (DJANGO / "config").resolve(),
        "Django source mount points outside backend/ops-service.",
    )
    evidence_mount = django_mounts.get("/evaluation-data", {})
    for name in ("ops-service", "ops-bootstrap"):
        contracts = next(
            (v for v in services[name]["volumes"] if v["target"] == "/app/govbiz_evaluation_contracts"),
            {},
        )
        require(
            contracts.get("type") == "bind"
            and contracts.get("read_only") is True
            and Path(contracts["source"]).resolve()
            == (ROOT / "packages/govbiz-evaluation-contracts/src/govbiz_evaluation_contracts").resolve(),
            f"{name} must load the read-only evaluation contracts from the same checkout as Django.",
        )
        results_mount = next(v for v in services[name]["volumes"] if v["target"] == "/results")
        require(
            services[name]["environment"]["LLMOPS_RESULTS_DIR"] == "/results"
            and results_mount["type"] == "volume"
            and results_mount["source"] == "ops-results"
            and bool(results_mount.get("read_only")) == (name == "ops-service"),
            "Only the bootstrap may populate the shared result volume.",
        )
    require(
        services["ops-service"]["environment"].get("LLMOPS_EVIDENCE_DIR")
        == "/evaluation-data"
        and evidence_mount.get("type") == "bind"
        and evidence_mount.get("read_only") is True
        and Path(evidence_mount.get("source", "")).resolve()
        == (ROOT / "evaluation/answer-history").resolve(),
        "Django review fixtures must be mounted read-only at LLMOPS_EVIDENCE_DIR.",
    )
    for name, volume in (
        ("mysql", "mysql-data"),
        ("ops-mysql", "ops-mysql-data"),
    ):
        mounts = {v["target"]: v for v in services[name]["volumes"]}
        require(
            mounts["/var/lib/mysql"]["source"] == volume,
            f"Database storage is not separated: {name}",
        )
    db_mounts = {v["target"]: v for v in services["ops-mysql"]["volumes"]}
    sql = "/docker-entrypoint-initdb.d/01-development-test-database.sql"
    require(
        Path(db_mounts[sql]["source"]).resolve()
        == (DJANGO / "infrastructure/mysql/01-development-test-database.sql").resolve(),
        "Django database initialization SQL was lost.",
    )
    require(model["name"] == project, "Unexpected test project name.")
    for key, value in model["volumes"].items():
        require(
            not value.get("external"), "A smoke test must never mount existing data."
        )
        require(value["name"] == f"{project}_{key}", "A test volume is not isolated.")
    for value in model["networks"].values():
        require(
            not value.get("external"), "A smoke test must not join an existing network."
        )
        require(
            value["name"].startswith(project + "_"), "A test network is not isolated."
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--smoke", action="store_true", help="Build and test only Django/MySQL."
    )
    parser.add_argument(
        "--bootstrap-only", action="store_true",
        help="With --smoke, verify automatic bootstrap/restart without repeating the full test suite.",
    )
    args = parser.parse_args()
    if args.bootstrap_only and not args.smoke:
        parser.error("--bootstrap-only requires --smoke")
    require(
        (APP / "infrastructure/compose.yaml").is_file()
        and (DJANGO / "compose.yaml").is_file(),
        "Missing application Compose or backend/ops-service source; use the GovBiz monorepo.",
    )
    project = "govbiz-infra-check-" + uuid.uuid4().hex[:12]
    # Static validation does not bind sockets or require the Docker engine.
    api_port, mysql_port = (unused_port(), unused_port()) if args.smoke else (18001, 13308)
    while api_port == mysql_port:
        mysql_port = unused_port()

    with tempfile.TemporaryDirectory(prefix="govbiz-infra-check-") as directory:
        temp = Path(directory)
        app_env = {
            "OPENAI_API_KEY": "infra-config-only-never-sent",
            "CATALOG_INTERNAL_TOKEN": "root-compose-catalog-fixture-token-never-use",
            "MYSQL_ROOT_PASSWORD": "app-root-fixture",
            "MYSQL_PASSWORD": "app-user-fixture",
            "MYSQL_HOST_PORT": "3307",
            "BIZINFO_SYNC_ENABLED": "false",
            "KSTARTUP_SYNC_ENABLED": "false",
            "MSIT_SYNC_ENABLED": "false",
            "CNTRADE_NOTICE_SYNC_ENABLED": "false",
            "SUPPORT_PROGRAM_INDEX_ENABLED": "false",
            "DEMO_SEED_ENABLED": "false",
        }
        django_env = {
            "DJANGO_SECRET_KEY": "infra-test-only-django-key-not-for-deployment-2026",
            "DJANGO_DEBUG": "false",
            "DJANGO_ALLOWED_HOSTS": "localhost,127.0.0.1",
            "DB_NAME": "govbiz4",
            "DB_USER": "govbiz4",
            "DB_PASSWORD": "django-user-fixture",
            "DB_HOST": "127.0.0.1",
            "DB_PORT": str(mysql_port),
            "MYSQL_ROOT_PASSWORD": "django-root-fixture",
            "API_PORT": str(api_port),
            "MYSQL_PORT": str(mysql_port),
        }
        write_env(temp / "app.env", app_env)
        write_env(temp / "django.env", django_env)
        write_env(
            temp / "infra.env",
            {
                "GOVBIZ_APP_ENV_FILE": (temp / "app.env").as_posix(),
                "GOVBIZ_DJANGO_ENV_FILE": (temp / "django.env").as_posix(),
                "GOVBIZ_CATALOG_TRANSITION_REVIEWED": "1",
            },
        )
        # Clear every interpolation variable used by the models, not just fixture keys.
        # Local developer environment files and shell-provided API keys are not used.
        compose_paths = [
            ROOT / "compose.yaml",
            ROOT / "compose.ops.yaml",
            ROOT / "compose.existing-data.yaml",
            APP / "infrastructure/compose.yaml",
            APP / "infrastructure/compose.catalog.yaml",
            DJANGO / "compose.yaml",
        ]
        variables = set(app_env) | set(django_env)
        for path in compose_paths:
            variables.update(
                re.findall(
                    r"\$\{([A-Za-z_][A-Za-z0-9_]*)", path.read_text(encoding="utf-8")
                )
            )
        environment = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("COMPOSE_", "GOVBIZ_")) and k not in variables
        }
        base = [
            "docker",
            "compose",
            "--project-name",
            project,
            "--env-file",
            str(temp / "infra.env"),
            "--file",
            str(ROOT / "compose.yaml"),
        ]
        model = json.loads(
            run(base + ["config", "--format", "json"], environment, capture=True).stdout
        )
        validate(model, project)
        existing = json.loads(
            run(
                base
                + [
                    "--file",
                    str(ROOT / "compose.existing-data.yaml"),
                    "config",
                    "--format",
                    "json",
                ],
                environment,
                capture=True,
            ).stdout
        )
        for key, name in EXISTING_VOLUMES.items():
            value = existing["volumes"][key]
            require(
                value.get("external") is True and value["name"] == name,
                f"Existing volume mapping is incorrect: {key}",
            )
        require(
            "web-node-modules" not in existing["volumes"],
            "The old single-app cache leaked into the data-volume override.",
        )
        for key in (
            "web-workspace-node-modules",
            "web-frontend-node-modules",
            "web-shared-node-modules",
        ):
            value = existing["volumes"][key]
            require(
                not value.get("external") and value["name"] == f"{project}_{key}",
                f"Node dependencies must use new, project-local volumes: {key}",
            )
        print(
            "PASS: paths, service names, environment isolation, dependencies and volume mappings.",
            flush=True,
        )
        if not args.smoke:
            return

        # Exercise the opt-in review import and restart checks on this disposable project.
        environment["LLMOPS_LOCAL_SEED_ENABLED"] = "true"
        # This isolated DB/restart smoke has no Langfuse server or project credentials.
        environment["LLMOPS_PROMPT_RELEASES_ENABLED"] = "false"
        run(base + ["build", "ops-service", "ops-bootstrap"], environment)
        started = False
        try:
            started = True
            run(
                base
                + [
                    "up",
                    "--detach",
                    "--no-build",
                    "--wait",
                    "--wait-timeout",
                    "180",
                    "ops-service",
                ],
                environment,
            )
            with urllib.request.urlopen(
                f"http://127.0.0.1:{api_port}/api/v1/health/ready", timeout=10
            ) as response:
                require(
                    response.status == 200 and json.load(response)["status"] == "UP",
                    "Django readiness failed.",
                )
            for arguments in (
                ["check"],
                ["makemigrations", "--check", "--dry-run"],
            ):
                run(
                    base + ["exec", "-T", "ops-service", "python", "manage.py"] + arguments,
                    environment,
                )
            # Run on the first normal `up`; no manual migration or bootstrap command before it.
            verify_seed = """
from apps.evaluations.models import EvaluationBaseline, EvaluationCaseReview, EvaluationRun
from apps.evaluations.quality import quality_pass, quality_state
from apps.evaluations.review_eligibility import current_approval
from apps.evaluations.reviews import baseline_choices, review_material
baseline = EvaluationBaseline.objects.select_related('review__run').get()
run = baseline.review.run
assert str(run.pk) == '628ae52a-f417-4b53-b400-d90405e6a7d8'
assert EvaluationRun.objects.count() == 2 and EvaluationCaseReview.objects.count() == 12
assert current_approval(baseline.review, run)
assert not quality_pass(run)
assert quality_state(run, review_material(run))['status'] == 'NEEDS_REVIEW'
assert run.dataset_id not in baseline_choices()
assert len(review_material(run)['cases']) == 6
baseline.review = None
baseline.version += 1
baseline.save()
print('PASS: Compose imported shared history; current quality reassessment is required.')
"""
            run(base + ["exec", "-T", "ops-service", "python", "manage.py", "shell",
                        "-c", verify_seed], environment)
            # Recreate only disposable API/bootstrap containers; retain the same DB/result volumes.
            run(base + ["up", "--detach", "--no-build", "--force-recreate", "--wait",
                        "--wait-timeout", "180", "ops-bootstrap", "ops-service"], environment)
            bootstrap_log = run(base + ["logs", "--no-color", "ops-bootstrap"],
                                environment, capture=True).stdout
            require("EXISTING_DATA_PRESERVED" in bootstrap_log,
                    "Normal restart must preserve existing Ops history.")
            verify_preserved = """
from apps.evaluations.models import EvaluationBaseline, EvaluationRun
from apps.evaluations.services import read_result
assert EvaluationRun.objects.count() == 2
assert EvaluationBaseline.objects.get().review_id is None
for run in EvaluationRun.objects.all():
    read_result(run)
print('PASS: ordinary Compose restart preserved local revocation and result files.')
"""
            run(base + ["exec", "-T", "ops-service", "python", "manage.py", "shell",
                        "-c", verify_preserved], environment)
            if not args.bootstrap_only:
                # Only the disposable Ops test container reads the backup verifier and runner modules.
                verifier = Path("infrastructure/gitops/scripts/ops_state_links.py")
                require((ROOT / verifier).is_file(), f"Missing backup verifier: {verifier}")
                test_inputs = ["--volume", f"{ROOT / verifier}:/{verifier}:ro"]
                for variable, relative in (
                    ("OPS_TEST_BUDGET_CLIENT_PATH", "engine/integrations/budget_client.py"),
                    ("OPS_TEST_ARTIFACT_CLIENT_PATH", "engine/integrations/artifact_client.py"),
                    ("OPS_TEST_MEMORY_RESULTS_PATH", "orchestration/memory_results.py"),
                ):
                    source = ROOT / "llm-evaluation-pipelines" / relative
                    require(source.is_file(), f"Missing evaluation runner test input: {relative}")
                    target = f"/test-inputs/{source.name}"
                    test_inputs.extend(["--volume", f"{source}:{target}:ro", "--env", f"{variable}={target}"])
                # Compose overrides CMD with runserver; inspect the built image's
                # default CMD to retain the deployment concurrency regression test.
                container = run(base + ["ps", "--quiet", "ops-service"],
                                environment, capture=True).stdout.strip()
                image = run(["docker", "inspect", "--format", "{{.Image}}", container],
                            environment, capture=True).stdout.strip()
                gunicorn_command = run(
                    ["docker", "image", "inspect", "--format", "{{json .Config.Cmd}}", image],
                    environment, capture=True,
                ).stdout.strip()
                run(
                    base + ["run", "--rm", "--no-deps", "-T", *test_inputs,
                            "--env", "OPS_TEST_GUNICORN_COMMAND=" + gunicorn_command,
                            "ops-service", "python", "manage.py", "test", "--noinput"],
                    environment,
                )
            probe = (
                "import json,urllib.request; "
                "r=urllib.request.urlopen('http://ops-service:8000/api/v1/health/ready',timeout=10); "
                "assert r.status == 200 and json.load(r)['status'] == 'UP'; "
                "print('PASS: Django service DNS and database readiness.')"
            )
            run(
                base
                + ["run", "--rm", "--no-deps", "ops-service", "python", "-c", probe],
                environment,
            )
        finally:
            if started:
                # base explicitly selects only compose.yaml and a random, verified project.
                # External-volume overrides are never used for runtime tests.
                run(base + ["down", "--volumes"], environment)
        print(
            "PASS: isolated Compose bootstrap/restart, HTTP and service DNS; "
            + ("full test suite deferred to CI." if args.bootstrap_only else "full MySQL tests."),
            flush=True,
        )


if __name__ == "__main__":
    main()
