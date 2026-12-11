"""기존 평가 산출물을 원본을 지우지 않고 DB에 복사한다."""

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from govbiz_evaluation_contracts.vector_cache import MAX_BYTES as VECTOR_CACHE_MAX_BYTES
from govbiz_evaluation_contracts.vector_cache import validate as validate_vector_cache

from apps.evaluations.artifact_files import MAX_FILE_BYTES, read_file
from apps.evaluations.models import (
    EvaluationAdmission,
    EvaluationArtifact,
    EvaluationArtifactImportProof,
    EvaluationArtifactWriter,
    EvaluationLegacyReportVerification,
    EvaluationRun,
    EvaluationScheduleOccurrence,
)

EXCLUDED = {
    "evaluation/report.html": "html_reports",
    "evaluation/report.html.partial": "html_reports",
}
ACTIVE = {"REQUESTED", "QUEUED", "RUNNING", "CANCELLING"}


@dataclass(frozen=True)
class SourceArtifact:
    run_id: UUID
    name: str
    sha256: str
    byte_size: int


@dataclass(frozen=True)
class HtmlProof:
    run_id: UUID
    manifest_sha256: str
    report_sha256: str


def _uuid(value):
    try:
        identifier = UUID(value)
        return identifier if str(identifier) == value else None
    except ValueError:
        return None


def _read(root, run_id, name):
    try:
        return read_file(root, f"{run_id}/{name}", max_bytes=MAX_FILE_BYTES)
    except (OSError, ValueError) as error:
        raise CommandError(
            "결과 파일을 안전하게 읽을 수 없습니다. 원본 상태를 확인하세요."
        ) from error


def _stored_matches(item, raw, expected_hash):
    content = bytes(item.content)
    return (
        item.byte_size == len(content) == len(raw)
        and item.sha256 == expected_hash == hashlib.sha256(content).hexdigest()
        and content == raw
    )


def _empty_journal(path):
    """Only runtime lock files may remain outside the legacy UUID roots."""
    if path.is_symlink() or not path.is_dir():
        return False
    # Explicit scandir propagates permission and I/O failures rather than
    # silently accepting an unreadable directory as empty.
    with os.scandir(path) as entries:
        for entry in entries:
            if (
                entry.name != ".locks"
                or entry.is_symlink()
                or not entry.is_dir(follow_symlinks=False)
            ):
                return False
            with os.scandir(entry.path) as locks:
                for lock in locks:
                    match = re.fullmatch(r"([0-9a-f-]{36})\.lock", lock.name)
                    if (
                        not match
                        or not _uuid(match.group(1))
                        or lock.is_symlink()
                        or not lock.is_file(follow_symlinks=False)
                        or lock.stat(follow_symlinks=False).st_size != 0
                    ):
                        return False
    return True



def _legacy_vector_cache(root, entry):
    """Recognize retired vector files without changing or importing them."""
    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
        return None
    try:
        with os.scandir(entry.path) as children:
            names = [child.name for child in children]
        if len(names) > 10000:
            return None
        for name in names:
            if not re.fullmatch(r"[a-f0-9]{64}\.json", name):
                return None
            raw = read_file(root, f"vector-cache/{name}", max_bytes=VECTOR_CACHE_MAX_BYTES)
            validate_vector_cache(raw, name.removesuffix(".json"))
        return len(names)
    except (OSError, ValueError, TypeError, KeyError):
        return None

def inventory(root):
    """UUID 폴더 내 파일을 원본 바이트 기준으로 검사하되 이름·본문을 출력하지 않는다."""
    source = Path(root)
    if not source.is_absolute() or source.is_symlink() or not source.is_dir():
        raise CommandError("읽기 가능한 절대 결과 저장소 경로가 필요합니다.")
    source = source.resolve(strict=True)
    db_runs = {
        str(run_id): status for run_id, status in EvaluationRun.objects.values_list("id", "status")
    }
    db_owned = {
        str(run_id) for run_id in EvaluationArtifactWriter.objects.values_list("run_id", flat=True)
    }
    found = set()
    files = []
    excluded = {"html_reports": 0, "legacy_vector_cache": 0}
    unmanaged = 0
    try:
        entries = list(os.scandir(source))
        for entry in entries:
            identifier = _uuid(entry.name)
            if identifier is None:
                if entry.name == "vector-cache":
                    cache_count = _legacy_vector_cache(source, entry)
                    if cache_count is None:
                        unmanaged += 1
                    else:
                        excluded["legacy_vector_cache"] = cache_count
                elif entry.name != ".journal" or not _empty_journal(Path(entry.path)):
                    unmanaged += 1
                continue
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                raise CommandError("결과 저장소에 링크 또는 잘못된 실행 폴더가 있습니다.")
            found.add(entry.name)
            base = Path(entry.path)
            for current, directories, names in os.walk(
                base, followlinks=False, onerror=_walk_error
            ):
                current = Path(current)
                for name in directories:
                    if (current / name).is_symlink():
                        raise CommandError("결과 저장소의 링크는 이관할 수 없습니다.")
                for name in names:
                    path = current / name
                    if path.is_symlink() or not path.is_file():
                        raise CommandError(
                            "결과 저장소에 링크 또는 일반 파일이 아닌 항목이 있습니다."
                        )
                    relative = path.relative_to(base).as_posix()
                    if relative in EXCLUDED:
                        excluded[EXCLUDED[relative]] += 1
                        continue
                    if (
                        len(relative) > 255
                        or "\\" in relative
                        or any(part in {"", ".", ".."} for part in relative.split("/"))
                    ):
                        raise CommandError("DB에 안전하게 저장할 수 없는 결과 파일 이름입니다.")
                    raw = _read(source, identifier, relative)
                    files.append(
                        SourceArtifact(
                            identifier, relative, hashlib.sha256(raw).hexdigest(), len(raw)
                        )
                    )
    except OSError as error:
        raise CommandError("결과 저장소 목록을 읽지 못했습니다.") from error
    files.sort(key=lambda item: (str(item.run_id), item.name))
    missing = set(db_runs) - found
    names = {(str(item.run_id), item.name) for item in files}
    missing_completed = sum(
        status == "COMPLETED"
        and run_id not in db_owned
        and any(
            (run_id, name) not in names
            for name in ("request.json", "evaluation/manifest.json", "evaluation/comparison.json")
        )
        for run_id, status in db_runs.items()
    )
    report = {
        "db_runs": len(db_runs),
        "run_directories": len(found),
        "linked_run_directories": len(found & set(db_runs)),
        "orphan_run_directories": len(found - set(db_runs)),
        "missing_run_directories": len(missing),
        "completed_runs_missing_required_files": missing_completed,
        "unmanaged_root_entries": unmanaged,
        "included_files": len(files),
        "included_bytes": sum(item.byte_size for item in files),
        "excluded_files": excluded,
    }
    proofs = []
    unverified = {"missing": 0, "invalid": 0, "incomplete_or_orphan": 0}
    unverified["missing"] = sum(
        db_runs[run_id] == "COMPLETED" and run_id not in db_owned for run_id in missing
    )
    for run_id in sorted(found):
        identifier = UUID(run_id)
        report_path = source / run_id / "evaluation" / "report.html"
        if run_id in db_owned:
            continue
        if db_runs.get(run_id) != "COMPLETED":
            if report_path.is_file():
                unverified["incomplete_or_orphan"] += 1
            continue
        if not report_path.is_file() or (run_id, "evaluation/manifest.json") not in names:
            unverified["missing"] += 1
            continue
        try:
            manifest_raw = _read(source, identifier, "evaluation/manifest.json")
            report_raw = _read(source, identifier, "evaluation/report.html")
            manifest = json.loads(manifest_raw)
            expected = manifest["artifact_sha256"]["report.html"]
            report_hash = hashlib.sha256(report_raw).hexdigest()
            if manifest["status"] != "completed" or expected != report_hash:
                raise ValueError("manifest mismatch")
        except (CommandError, ValueError, TypeError, KeyError, UnicodeDecodeError):
            unverified["invalid"] += 1
            continue
        proofs.append(HtmlProof(identifier, hashlib.sha256(manifest_raw).hexdigest(), report_hash))
    report.update(html_verified=len(proofs), html_unverified=unverified)
    return source, files, proofs, report


def _walk_error(_error):
    raise CommandError("결과 저장소 하위 폴더를 읽을 수 없습니다.")


def _check_collisions(root, files):
    identical = 0
    for source in files:
        row = EvaluationArtifact.objects.filter(run_id=source.run_id, name=source.name).first()
        if row is None:
            continue
        raw = _read(root, source.run_id, source.name)
        if hashlib.sha256(raw).hexdigest() != source.sha256 or not _stored_matches(
            row, raw, source.sha256
        ):
            raise CommandError("기존 DB 산출물 또는 원본이 달라 이관을 중단했습니다.")
        identical += 1
    return identical


def _check_proofs(proofs):
    identical = 0
    for proof in proofs:
        existing = EvaluationLegacyReportVerification.objects.filter(run_id=proof.run_id).first()
        if existing:
            if (existing.manifest_sha256, existing.report_sha256) != (
                proof.manifest_sha256,
                proof.report_sha256,
            ):
                raise CommandError("기존 HTML 검증 기록이 달라 이관을 중단했습니다.")
            identical += 1
    return identical


def _previous_inventory(proof):
    """Never lose an earlier migration census when a later import sees fewer files."""
    data = proof.inventory
    if not isinstance(data, list) or len(data) > 10000:
        raise CommandError("기존 이관 증명의 목록을 확인할 수 없습니다.")
    if not proof.inventory_sha256:
        if data:
            raise CommandError("기존 이관 증명의 해시가 없습니다.")
        return []
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    if hashlib.sha256(canonical).hexdigest() != proof.inventory_sha256:
        raise CommandError("기존 이관 증명의 해시가 일치하지 않습니다.")
    seen = set()
    for item in data:
        if (
            not isinstance(item, dict)
            or set(item) != {"run_id", "name", "sha256", "byte_size"}
            or not isinstance(item["run_id"], str)
            or not re.fullmatch(r"[0-9a-f]{32}", item["run_id"])
            or not isinstance(item["name"], str)
            or not item["name"]
            or len(item["name"]) > 255
            or item["name"].startswith("/")
            or "\\" in item["name"]
            or any(part in {"", ".", ".."} for part in item["name"].split("/"))
            or not isinstance(item["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
            or type(item["byte_size"]) is not int
            or not 0 <= item["byte_size"] <= MAX_FILE_BYTES
            or (item["run_id"], item["name"]) in seen
        ):
            raise CommandError("기존 이관 증명의 파일 목록이 잘못되었습니다.")
        seen.add((item["run_id"], item["name"]))
    return data


def _require_paused():
    state = EvaluationAdmission.objects.select_for_update().filter(pk=1).first()
    if state is None or state.accepting:
        raise CommandError("이관 적용 전 새 평가 접수를 중지해야 합니다.")
    if EvaluationRun.objects.filter(status__in=ACTIVE).exists():
        raise CommandError("진행 중인 평가가 있어 이관할 수 없습니다.")
    if EvaluationScheduleOccurrence.objects.filter(status="PENDING").exists():
        raise CommandError("대기 중인 정기 접수가 있어 이관할 수 없습니다.")


class Command(BaseCommand):
    help = "Preview or copy existing evaluation artifacts into DB without deleting source files"

    def add_arguments(self, parser):
        parser.add_argument(
            "--source-dir", help="읽기 전용으로 마운트한 기존 결과 저장소의 절대 경로"
        )
        parser.add_argument(
            "--apply", action="store_true", help="검증 후 원본을 유지하며 DB에 복사"
        )

    def handle(self, *args, **options):
        source_dir = options.get("source_dir")
        if not source_dir and settings.LLMOPS_ARTIFACT_URL:
            raise CommandError("원격 결과 저장소는 --source-dir로 원본 마운트를 명시해야 합니다.")
        source_dir = source_dir or settings.LLMOPS_RESULTS_DIR
        try:
            previous_inventory = []
            if options["apply"]:
                # A completed proof is immutable: the original volume may already
                # have been safely retired. Do not invalidate it on a rerun.
                with transaction.atomic():
                    _require_paused()
                    proof, _ = (
                        EvaluationArtifactImportProof.objects.select_for_update().get_or_create(
                            pk=1
                        )
                    )
                    previous_inventory = _previous_inventory(proof)
                    if proof.complete:
                        raise CommandError(
                            "이미 이관 증명이 완료되어 재적용할 수 없습니다. "
                            "미리보기로 상태를 확인하세요."
                        )
                    proof.complete = False
                    proof.save(update_fields=["complete", "updated_at"])
            root, files, proofs, report = inventory(source_dir)
            identical = _check_collisions(root, files)
            proof_identical = _check_proofs(proofs)
            report.update(
                mode="preview",
                identical_files=identical,
                copied_files=0,
                identical_html_proofs=proof_identical,
                created_html_proofs=0,
            )
            if options["apply"]:
                if report["completed_runs_missing_required_files"]:
                    raise CommandError("완료 이력에 필수 파일이 없어 이관 적용을 중단했습니다.")
                for source in files:
                    with transaction.atomic():
                        _require_paused()
                        raw = _read(root, source.run_id, source.name)
                        if (
                            len(raw) != source.byte_size
                            or hashlib.sha256(raw).hexdigest() != source.sha256
                        ):
                            raise CommandError("이관 중 원본이 변경되어 안전하게 중단했습니다.")
                        item = (
                            EvaluationArtifact.objects.select_for_update()
                            .filter(run_id=source.run_id, name=source.name)
                            .first()
                        )
                        if item is not None:
                            if not _stored_matches(item, raw, source.sha256):
                                raise CommandError(
                                    "기존 DB 산출물과 원본이 달라 이관을 중단했습니다."
                                )
                            continue
                        EvaluationArtifact.objects.create(
                            run_id=source.run_id,
                            name=source.name,
                            content=raw,
                            sha256=source.sha256,
                            byte_size=source.byte_size,
                        )
                        report["copied_files"] += 1
                for proof in proofs:
                    with transaction.atomic():
                        _require_paused()
                        run = (
                            EvaluationRun.objects.select_for_update()
                            .filter(pk=proof.run_id)
                            .first()
                        )
                        if run is None or run.status != "COMPLETED":
                            raise CommandError("HTML 검증 중 평가 상태가 변경되었습니다.")
                        manifest = _read(root, proof.run_id, "evaluation/manifest.json")
                        html = _read(root, proof.run_id, "evaluation/report.html")
                        if (
                            hashlib.sha256(manifest).hexdigest(),
                            hashlib.sha256(html).hexdigest(),
                        ) != (proof.manifest_sha256, proof.report_sha256):
                            raise CommandError("HTML 검증 중 원본이 변경되었습니다.")
                        stored = EvaluationArtifact.objects.filter(
                            run_id=proof.run_id, name="evaluation/manifest.json"
                        ).first()
                        if not stored or not _stored_matches(
                            stored, manifest, proof.manifest_sha256
                        ):
                            raise CommandError(
                                "DB에 저장된 manifest의 무결성을 확인하지 못했습니다."
                            )
                        previous = (
                            EvaluationLegacyReportVerification.objects.select_for_update()
                            .filter(run_id=proof.run_id)
                            .first()
                        )
                        if previous:
                            if (previous.manifest_sha256, previous.report_sha256) != (
                                proof.manifest_sha256,
                                proof.report_sha256,
                            ):
                                raise CommandError(
                                    "기존 HTML 검증 기록이 달라 이관을 중단했습니다."
                                )
                        else:
                            EvaluationLegacyReportVerification.objects.create(
                                run_id=proof.run_id,
                                manifest_sha256=proof.manifest_sha256,
                                report_sha256=proof.report_sha256,
                            )
                            report["created_html_proofs"] += 1
                # Only a stable, completely inventoried source can authorize retiring
                # the result volume. Unknown root entries and unverifiable completed
                # HTML deliberately leave the proof incomplete.
                with transaction.atomic():
                    _require_paused()
                    _, final_files, final_proofs, final_report = inventory(root)
                    clean = (
                        final_files == files
                        and final_proofs == proofs
                        and final_report["unmanaged_root_entries"] == 0
                        and final_report["completed_runs_missing_required_files"] == 0
                        and final_report["html_unverified"]["missing"] == 0
                        and final_report["html_unverified"]["invalid"] == 0
                    )
                    proof = EvaluationArtifactImportProof.objects.select_for_update().get(pk=1)
                    if clean and _check_collisions(root, files) == len(files):
                        combined = {
                            (item["run_id"], item["name"]): item for item in previous_inventory
                        }
                        for item in files:
                            key = (item.run_id.hex, item.name)
                            row = {
                                "run_id": key[0],
                                "name": key[1],
                                "sha256": item.sha256,
                                "byte_size": item.byte_size,
                            }
                            if key in combined and combined[key] != row:
                                raise CommandError("기존 이관 증명의 원본이 바뀌었습니다.")
                            combined[key] = row
                        data = [combined[key] for key in sorted(combined)]
                        if len(data) > 10000:
                            raise CommandError("이관 증명의 파일 수가 지원 범위를 초과했습니다.")
                        for item in data:
                            stored = EvaluationArtifact.objects.filter(
                                run_id=UUID(hex=item["run_id"]), name=item["name"]
                            ).first()
                            if (
                                stored is None
                                or stored.byte_size != item["byte_size"]
                                or stored.sha256 != item["sha256"]
                                or hashlib.sha256(bytes(stored.content)).hexdigest()
                                != item["sha256"]
                            ):
                                raise CommandError(
                                    "기존 이관 증명의 DB 결과가 없거나 변경되었습니다."
                                )
                        canonical = json.dumps(
                            data, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                        ).encode()
                        proof.inventory = data
                        proof.inventory_sha256 = hashlib.sha256(canonical).hexdigest()
                        proof.complete = True
                        proof.save(
                            update_fields=[
                                "inventory",
                                "inventory_sha256",
                                "complete",
                                "updated_at",
                            ]
                        )
                    report["migration_proof_complete"] = proof.complete
                report["mode"] = "applied"
            self.stdout.write(json.dumps(report, ensure_ascii=False, sort_keys=True))
        except DatabaseError as error:
            raise CommandError("DB를 확인하거나 이관하지 못했습니다. 원본은 유지됩니다.") from error
