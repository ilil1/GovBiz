"""Shared command and Secret helpers for fork bootstrap and isolated smoke tests."""

import base64
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess

from infrastructure.gitops.scripts.validation.check_msa import NAMESPACE

RUNTIME_SECRETS = {"core-mysql-runtime", "catalog-mysql-runtime", "ops-mysql-runtime",
                   "core-runtime", "catalog-runtime", "ai-runtime", "ops-runtime"}


def run(command, data=None, capture=False, timeout=600):
    return subprocess.run([str(p) for p in command], input=data, check=True, text=True,
                          capture_output=capture, timeout=timeout).stdout


def read_token(path):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
        raise ValueError("Token must be your regular non-symlink file with mode 0600")
    token = path.read_text().strip()
    if not token or len(token) > 512 or any(c.isspace() for c in token):
        raise ValueError("Malformed token")
    return token


def pull_secret(login, token):
    auth = base64.b64encode((login + ":" + token).encode()).decode()
    return {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "ghcr-pull", "namespace": NAMESPACE},
            "type": "kubernetes.io/dockerconfigjson", "stringData": {".dockerconfigjson":
                json.dumps({"auths": {"ghcr.io": {"auth": auth}}})}}


def runtime_secrets():
    passwords = {owner: secrets.token_urlsafe(30) for owner in ("core", "catalog", "ops")}
    catalog, document, assistant = (secrets.token_hex(32) for _ in range(3))
    values = {owner + "-mysql-runtime": {"MYSQL_PASSWORD": password, "MYSQL_ROOT_PASSWORD": secrets.token_urlsafe(30)}
              for owner, password in passwords.items()}
    values.update({
        "core-runtime": {"SPRING_DATASOURCE_PASSWORD": passwords["core"], "ACCOUNT_JWT_SECRET": secrets.token_hex(32),
                         "CATALOG_INTERNAL_TOKEN": catalog, "DOCUMENT_INTERNAL_TOKEN": document, "ASSISTANT_TOOLS_TOKEN": assistant},
        "catalog-runtime": {"SPRING_DATASOURCE_PASSWORD": passwords["catalog"], "CATALOG_INTERNAL_TOKEN": catalog,
                            "DATA_GO_KR_SERVICE_KEY": "disabled", "KSTARTUP_API_KEY": "disabled",
                            "MSIT_API_KEY": "disabled", "CNTRADE_NOTICE_API_KEY": "disabled"},
        "ai-runtime": {"OPENAI_API_KEY": "disabled-no-paid-api", "DOCUMENT_INTERNAL_TOKEN": document, "ASSISTANT_TOOLS_TOKEN": assistant},
        "ops-runtime": {"DJANGO_SECRET_KEY": secrets.token_hex(32), "DB_PASSWORD": passwords["ops"]},
    })
    return [{"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": NAMESPACE},
             "type": "Opaque", "stringData": data} for name, data in values.items()]
