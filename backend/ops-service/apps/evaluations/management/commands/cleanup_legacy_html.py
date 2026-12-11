"""Guarded in-container cleanup using verified backup and live DB evidence."""

import base64
import hashlib
import json
import sys
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from apps.evaluations import legacy_html_cleanup_files as files
from apps.evaluations.management.commands.inspect_legacy_html_cleanup import collect_evidence

MAX_PAYLOAD = 4 * 1024 * 1024


def _snapshot():
    value = collect_evidence()
    artifacts = {}
    for item in value["artifacts"]:
        key = (item["run_id"], item["name"])
        if key in artifacts:
            raise ValueError("Duplicate DB artifact")
        artifacts[key] = {
            "content": base64.b64decode(item["content_base64"], validate=True),
            "sha256": item["sha256"],
            "byte_size": item["byte_size"],
        }
    value["artifacts"] = artifacts
    files.verify_inventory(value["proof"], artifacts)
    return value


def _source_reports(root):
    found = set()
    root = Path(root)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid cleanup source")
    for directory in root.iterdir():
        try:
            run_id = str(UUID(directory.name))
        except ValueError:
            continue
        if directory.name != run_id:
            continue
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("Invalid run directory")
        evaluation = directory / "evaluation"
        if evaluation.is_symlink():
            raise ValueError("Invalid evaluation directory")
        if evaluation.is_dir() and any(
            child.name.startswith(".html-quarantine-") for child in evaluation.iterdir()
        ):
            raise ValueError("An incomplete HTML quarantine requires review")
        report = evaluation / "report.html"
        if report.exists() or report.is_symlink():
            found.add(run_id)
    return found


def cleanup(root, payload):
    """Run only in an independently verified, stopped-writer window."""
    if not files.IMAGE_CLEANUP_VERIFIED:
        raise ValueError("HTML cleanup is disabled until maintenance is verified")
    if (
        not isinstance(payload, dict)
        or set(payload) != {"version", "plan", "plan_sha256", "html_evidence"}
        or payload["version"] != 1
    ):
        raise ValueError("Invalid cleanup payload")
    plan, archive = payload["plan"], payload["html_evidence"]
    if (
        not isinstance(plan, dict)
        or set(plan) != {"eligible", "excluded", "deletion_supported"}
        or not isinstance(plan["eligible"], list)
        or len(plan["eligible"]) > 10000
        or type(plan["excluded"]) is not int
        or plan["excluded"] != 0
        or plan["deletion_supported"] is not False
        or not isinstance(archive, dict)
    ):
        raise ValueError("Invalid cleanup plan")
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != payload["plan_sha256"]:
        raise ValueError("Reviewed cleanup plan changed")
    candidates = plan["eligible"]
    for item in candidates:
        if (
            not isinstance(item, dict)
            or set(item) != {"run_id", "sha256", "size", "category"}
            or not isinstance(item["run_id"], str)
            or not files._digest(item["sha256"])
            or type(item["size"]) is not int
            or not 0 <= item["size"] <= files.MAX_FILE_BYTES
            or item["category"] not in {"completed_verified", "incomplete", "orphan"}
        ):
            raise ValueError("Invalid cleanup candidate")
        try:
            if str(UUID(item["run_id"])) != item["run_id"]:
                raise ValueError
        except ValueError:
            raise ValueError("Invalid cleanup candidate") from None
    identities = [item["run_id"] for item in candidates]
    if len(set(identities)) != len(identities) or _source_reports(root) != set(identities):
        raise ValueError("Cleanup source differs from reviewed plan")
    first = _snapshot()
    version = first["admission_version"]
    for item in candidates:
        saved = archive.get(item["run_id"] + "/evaluation/report.html")
        if not files.db_allows(first, item, saved):
            raise ValueError("DB or backup evidence differs")
        if files.html_hash(root, item["run_id"]) != (item["sha256"], item["size"]):
            raise ValueError("Original report differs")
    for item in candidates:
        saved = archive.get(item["run_id"] + "/evaluation/report.html")

        def recheck(candidate, evidence=saved):
            current = _snapshot()
            return current["admission_version"] == version and files.db_allows(
                current, candidate, evidence
            )

        files.quarantine_and_remove(root, item, recheck=recheck, verified_window=True)
    return {"status": "VERIFIED", "deleted": len(candidates)}


def _mounted_results(*, writable):
    """Require the fixed results mount, writable only for guarded cleanup."""
    target = Path("/results")
    if target.is_symlink() or not target.is_dir():
        raise ValueError("Results mount is unavailable")
    entries = []
    for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
        left = line.split(" - ", 1)[0].split()
        if len(left) >= 6 and left[4] == "/results":
            entries.append(left[5].split(","))
    if len(entries) != 1 or (writable and "rw" not in entries[0]):
        raise ValueError("The expected results mount is required")
    return target


class Command(BaseCommand):
    help = "Guarded internal legacy HTML cleanup from a reviewed backup plan"

    def add_arguments(self, parser):
        parser.add_argument("--preview", action="store_true")

    def handle(self, *args, **options):
        if not options["preview"] and not files.IMAGE_CLEANUP_VERIFIED:
            raise CommandError("HTML 정리 실행은 검증 완료 전까지 차단됩니다.")
        try:
            raw = sys.stdin.buffer.read(MAX_PAYLOAD + 1)
            if len(raw) > MAX_PAYLOAD:
                raise ValueError("Cleanup payload exceeds size limit")
            payload = json.loads(raw)
            if options["preview"]:
                if not isinstance(payload, dict) or set(payload) != {"version", "html_evidence"}:
                    raise ValueError("Invalid cleanup preview payload")
                if payload["version"] != 1 or not isinstance(payload["html_evidence"], dict):
                    raise ValueError("Invalid cleanup preview payload")
                snapshot = _snapshot()
                result = files.preview(
                    _mounted_results(writable=False),
                    proof=snapshot["proof"],
                    artifacts=snapshot["artifacts"],
                    runs=snapshot["runs"],
                    certificates=snapshot["certificates"],
                    verified_archive_entries=payload["html_evidence"],
                )
            else:
                result = cleanup(_mounted_results(writable=True), payload)
        except (OSError, ValueError, TypeError, KeyError):
            raise CommandError(
                "HTML 정리를 확인하지 못했습니다. 격리 파일과 백업을 보존하세요."
            ) from None
        self.stdout.write(json.dumps(result, separators=(",", ":")))
