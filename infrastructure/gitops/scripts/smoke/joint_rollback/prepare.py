"""Create disposable, synthetic dependencies in an empty, uniquely named kind cluster."""
import json
import os
import re
import secrets
import subprocess


def kubectl(*args, body=None):
    return subprocess.check_output(["kubectl", *args], input=json.dumps(body).encode() if body else None,
                                   timeout=180).decode().strip()


def guard():
    name = os.environ["LAB_NAME"]
    if not re.fullmatch(r"joint-proof-[a-f0-9]{7,12}", name) or kubectl("config", "current-context") != "kind-" + name:
        raise SystemExit("Refusing non-lab context")
    return name


def create(ns, kind, name, **fields):
    kubectl("-n", ns, "create", "-f", "-", body=dict(apiVersion="v1", kind=kind, metadata={"name": name}, **fields))


def main():
    guard()
    password = secrets.token_hex(24)
    for ns in ("govbiz-msa", "govbiz-evaluation"):
        kubectl("create", "namespace", ns)
        create(ns, "Secret", "lab-runtime", stringData={
            "DJANGO_SECRET_KEY": secrets.token_hex(40), "DB_PASSWORD": password,
            "DB_NAME": "ops", "DB_USER": "ops", "DB_PORT": "3306", "DB_HOST": "mysql.govbiz-msa.svc",
            "PREFECT_API_URL": "http://prefect.govbiz-evaluation.svc:4200/api",
            "LLMOPS_LIVE_FORCE_DISABLED": "true", "LLMOPS_LIVE_ENABLED": "false",
            "PREFECT_SERVER_ALLOW_EPHEMERAL_MODE": "false", "PREFECT_SERVER_ANALYTICS_ENABLED": "false",
        })
    for ns, name, image, port, env, args in [
        ("govbiz-msa", "mysql", "mysql:8.4", 3306, {
            "MYSQL_ROOT_PASSWORD": secrets.token_hex(24), "MYSQL_USER": "ops",
            "MYSQL_DATABASE": "ops", "MYSQL_PASSWORD": password,
        }, ["--innodb-buffer-pool-size=64M", "--performance-schema=OFF"]),
        ("govbiz-evaluation", "prefect", "prefecthq/prefect:3.8.6-python3.12", 4200,
         {"PREFECT_SERVER_ANALYTICS_ENABLED": "false", "PREFECT_SERVER_API_HOST": "0.0.0.0"},
         ["prefect", "server", "start", "--host", "0.0.0.0", "--no-ui", "--no-services"]),
    ]:
        create(ns, "Secret", name, stringData=env)
        container = dict(name=name, image=image, imagePullPolicy="IfNotPresent",
                         envFrom=[{"secretRef": {"name": name}}],
                         readinessProbe={"tcpSocket": {"port": port}, "periodSeconds": 3})
        container["args" if name == "mysql" else "command"] = args
        create(ns, "Pod", name, spec=dict(automountServiceAccountToken=False, containers=[container]))
        kubectl("-n", ns, "label", "pod", name, "lab=" + name)
        create(ns, "Service", name, spec=dict(selector={"lab": name}, ports=[{"port": port}]))


if __name__ == "__main__":
    main()
