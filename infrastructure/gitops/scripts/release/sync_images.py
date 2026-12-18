"""Validate image receipts and prepare local settings without writing to the checkout."""

import hashlib
import io
import json
import re
import subprocess
import zipfile
from urllib.parse import quote

import yaml

from infrastructure.gitops.scripts.release.promote_image import SERVICES, UniqueLoader, updated_values, validate_receipt, validate_source

# promote_image initializes the shared release-module path before these imports.
# isort: split
from gate import valid_sha
from outcome import PUBLICATION_REPORTS
from repository import Fork


def api(path, binary=False):
    result = subprocess.check_output(["gh", "api", path], timeout=90, stderr=subprocess.PIPE)
    return result if binary else json.loads(result)


def valid_run(run, sha, path, events, fork):
    return (valid_sha(sha) and run.get("head_sha") == sha and run.get("head_branch") == fork.branch
            and run.get("path") == path and run.get("event") in events
            and run.get("head_repository", {}).get("full_name") == fork.repository
            and run.get("repository", {}).get("full_name") == fork.repository
            and run.get("status") == "completed" and run.get("conclusion") == "success")


def select_release(fork, get=api, run_id=None):
    if run_id is not None:
        if type(run_id) is not int or run_id <= 0:
            raise ValueError("Invalid publisher run id")
        runs = [get(f"repos/{fork.repository}/actions/runs/{run_id}")]
    else:
        runs = get(f"repos/{fork.repository}/actions/workflows/msa-images.yml/runs"
                   f"?branch={quote(fork.branch, safe='')}&per_page=100")["workflow_runs"]
    for run in sorted(runs, key=lambda item: (item["id"], item.get("run_attempt", 1)), reverse=True):
        if run_id is not None and run.get("id") != run_id:
            raise ValueError("Publisher response differs from the selected run")
        if run.get("status") != "completed" or run.get("conclusion") not in {"success", "skipped"}:
            return None
        if run.get("conclusion") == "skipped":
            continue
        sha = run.get("head_sha")
        if not valid_run(run, sha, ".github/workflows/msa-images.yml",
                         {"workflow_run", "workflow_dispatch"}, fork):
            raise ValueError("Unexpected publisher source")
        artifacts = get(f"repos/{fork.repository}/actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
        artifacts = [item for item in artifacts if item.get("name") not in PUBLICATION_REPORTS]
        if not artifacts:  # successful gate-only run; reports are not receipts
            continue
        web_only = len(artifacts) == 1 and artifacts[0].get("name") == "msa-image-web"
        if not web_only and (len(artifacts) != 4 or {a["name"] for a in artifacts} != {"msa-image-" + s for s in SERVICES}):
            raise ValueError("Publisher must provide exactly four image receipts")
        for artifact in artifacts:
            origin = artifact.get("workflow_run", {})
            if (artifact.get("expired") is not False or origin.get("id") != run["id"]
                    or origin.get("head_sha") != sha or origin.get("head_branch") != fork.branch
                    or origin.get("repository_id") != run["repository"]["id"]
                    or origin.get("head_repository_id") != run["repository"]["id"]
                    or not 0 < artifact.get("size_in_bytes", 0) < 16384):
                raise ValueError("Invalid/expired/cross-repository artifact")
        if web_only:
            # The same workflow can manually publish the separate web image.
            # Never promote its v4 receipt as a four-backend deployment bundle.
            if run.get("event") != "workflow_dispatch":
                raise ValueError("Web publication must be explicitly dispatched")
            if run_id is not None:
                raise ValueError("Selected publisher contains a web image, not a backend release")
            continue
        return run, artifacts
    return None


def decode_receipt(payload, artifact, sha, fork):
    if len(payload) > 16384 or "sha256:" + hashlib.sha256(payload).hexdigest() != artifact.get("digest"):
        raise ValueError("Artifact archive checksum/size mismatch")
    service = artifact["name"].removeprefix("msa-image-")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        members = archive.infolist()
        if len(members) != 1 or members[0].filename != service + ".json" or members[0].file_size > 4096:
            raise ValueError("Unexpected receipt archive contents")
        receipt = json.loads(archive.read(members[0]))
    validate_receipt(receipt, fork)
    if receipt["service"] != service or receipt["verifiedRevision"] != sha:
        raise ValueError("Receipt source/service mismatch")
    return receipt


def checked_receipts(sha, release, fork, get=api):
    _, artifacts = release
    tree = get(f"repos/{fork.repository}/git/trees/{sha}?recursive=1")
    if tree.get("truncated"):
        raise ValueError("Cannot verify complete source tree")
    identities = {item["path"]: item["sha"] for item in tree["tree"] if item["type"] == "tree"}
    release_tree = identities["infrastructure/release"]
    receipts = []
    for artifact in artifacts:
        payload = get(f"repos/{fork.repository}/actions/artifacts/{artifact['id']}/zip", binary=True)
        receipt = decode_receipt(payload, artifact, sha, fork)
        validate_source(receipt, identities, release_tree)
        receipts.append(receipt)
    return receipts


def prepare(root, receipts, fork):
    """Preflight all four files before creating the fork environment for the first time."""
    if len(receipts) != 4 or {r["service"] for r in receipts} != set(SERVICES):
        raise ValueError("All four verified receipts are required")
    for receipt in receipts:
        validate_receipt(receipt, fork)
    if len({r.get("visibility", "private") for r in receipts}) != 1:
        raise ValueError("All four receipts must agree on package visibility")
    root = root.resolve()
    destination = root / "bootstrap/environments/fork"
    if destination.resolve() != destination.absolute():
        raise ValueError("Fork environment must not contain symlinks")
    marker = destination / "release.json"
    if marker.resolve() != marker.absolute():
        raise ValueError("Release record must not be a symlink")
    inherited = False
    if marker.exists():
        record = json.loads(marker.read_text())
        previous = Fork(record.get("repository"), record.get("branch"))
        validate_record(record, previous)
        inherited = previous != fork
    changes = {}
    for receipt in receipts:
        validate_receipt(receipt, fork)
        path = destination / (receipt["service"] + ".yaml")
        if path.resolve() != path.absolute() or (path.exists() and not path.is_file()):
            raise ValueError("Fork values must be plain files without symlinks")
        original = path.read_text() if path.exists() else None
        if original is None or inherited:
            # Portfolio templates contain only disabled-paid-API local runtime
            # defaults. Never retain their old registry or illustrative digest.
            template = root / "bootstrap/environments/portfolio" / path.name
            if template.resolve() != template.absolute() or not template.is_file():
                raise ValueError("Missing safe runtime template")
            values = yaml.load(template.read_text(), Loader=UniqueLoader)
            values["image"] = {"repository": fork.image(receipt["service"]), "digest": "",
                               "tag": "", "pullPolicy": "IfNotPresent"}
            values["imagePullSecrets"] = [{"name": "ghcr-pull"}]
            values["localMode"] = False
        else:
            values = yaml.load(original, Loader=UniqueLoader)
        updated = updated_values(values, receipt, values["image"].get("digest", ""), fork)
        if original is None or inherited or values != updated:
            changes[path] = (original, yaml.safe_dump(updated, sort_keys=False, allow_unicode=True))
    return changes


def validate_record(record, fork):
    keys = {"repository", "branch", "verifiedRevision", "runId", "runUrl", "images"}
    if (set(record) not in (keys, keys | {"visibility"})
            or record.get("visibility", "private") not in ("private", "public")
            or record["repository"] != fork.repository or record["branch"] != fork.branch
            or not valid_sha(record["verifiedRevision"])
            or type(record["runId"]) is not int or record["runId"] <= 0
            or record["runUrl"] != f"https://github.com/{fork.repository}/actions/runs/{record['runId']}"
            or not isinstance(record["images"], dict) or set(record["images"]) != set(SERVICES)):
        raise ValueError("Release record does not identify this fork and its verified publisher")
    for service, image in record["images"].items():
        if not isinstance(image, str) or not re.fullmatch(re.escape(fork.image(service)) + r"@sha256:[a-f0-9]{64}", image):
            raise ValueError("Release image does not belong to this fork")
    return record
