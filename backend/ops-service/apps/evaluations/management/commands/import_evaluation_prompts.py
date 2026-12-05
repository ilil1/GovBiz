"""명시적으로 이전 평가 프롬프트를 Langfuse에 복사한다."""

from contextlib import contextmanager
from hashlib import sha256

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection
from django.utils.dateparse import parse_datetime

from apps.evaluations import langfuse_prompts
from apps.evaluations.models import EvaluationPrompt

LOCK_NAME = "govbiz-evaluation-prompt-import"


@contextmanager
def import_lock():
    """Do not hold a database transaction during Langfuse requests."""
    if connection.vendor != "mysql":
        raise CommandError("프롬프트 이관에는 MySQL 연결이 필요합니다.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, 0)", [LOCK_NAME])
        if cursor.fetchone()[0] != 1:
            raise CommandError("다른 프롬프트 이관이 진행 중입니다.")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [LOCK_NAME])


def legacy_snapshot(prompt):
    text = prompt.text
    if sha256(text.encode("utf-8")).hexdigest() != prompt.sha256:
        raise CommandError(f"기존 프롬프트 {prompt.pk}의 본문과 해시가 일치하지 않습니다.")
    return {
        "id": str(prompt.pk),
        "name": prompt.name,
        "text": text,
        "sha256": prompt.sha256,
        "created_at": prompt.created_at.isoformat(),
    }


def index_versions(versions):
    indexed = {}
    for version in versions:
        identifier = version["id"]
        if identifier in indexed:
            raise CommandError(f"Langfuse에 중복된 프롬프트 식별자가 있습니다: {identifier}")
        indexed[identifier] = version
    return indexed


def matches(existing, expected):
    if any(existing.get(key) != expected[key] for key in ("id", "name", "text", "sha256")):
        return False
    created_at = existing.get("created_at")
    if not isinstance(created_at, str):
        return False
    actual_time = parse_datetime(created_at)
    expected_time = parse_datetime(expected["created_at"])
    return (
        actual_time is not None
        and expected_time is not None
        and actual_time.utcoffset() is not None
        and expected_time.utcoffset() is not None
        and actual_time == expected_time
    )


def checked_existing(indexed, expected):
    existing = indexed.get(expected["id"])
    if existing is not None and not matches(existing, expected):
        raise CommandError(f"기존 프롬프트 {expected['id']}와 Langfuse 버전의 내용이 다릅니다.")
    return existing


class Command(BaseCommand):
    help = "기존 Ops 평가 프롬프트를 Langfuse로 복사합니다. 기본 동작은 읽기 전용 미리보기입니다."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true", help="Langfuse에 없는 버전을 생성합니다."
        )

    def handle(self, *args, **options):
        try:
            if options["apply"]:
                with import_lock():
                    self._import(apply=True)
            else:
                self._import(apply=False)
        except langfuse_prompts.PromptUnavailable:
            raise CommandError(
                "Langfuse 프롬프트를 확인할 수 없습니다. 이관을 중단했습니다."
            ) from None
        except DatabaseError:
            raise CommandError("프롬프트 이관 잠금 또는 원본 DB를 확인할 수 없습니다.") from None

    def _import(self, *, apply):
        # Validate the entire local set and all existing markers before any remote write.
        legacy = [
            legacy_snapshot(prompt)
            for prompt in EvaluationPrompt.objects.all().order_by("created_at", "id")
        ]
        indexed = index_versions(langfuse_prompts.list_versions())
        missing = [item for item in legacy if checked_existing(indexed, item) is None]
        if not apply:
            self.stdout.write(
                f"미리보기: 기존 {len(legacy)}건, 이미 이관 {len(legacy) - len(missing)}건, "
                f"이관 대상 {len(missing)}건"
            )
            return

        imported = 0
        for item in missing:
            try:
                created = langfuse_prompts.create_version(**item)
            except langfuse_prompts.PromptUnavailable:
                # A timeout can follow a successful write. Never blindly retry a create.
                try:
                    after = index_versions(langfuse_prompts.list_versions())
                except langfuse_prompts.PromptUnavailable:
                    raise CommandError(
                        f"프롬프트 {item['id']}의 생성 결과를 확인할 수 없습니다. "
                        "Langfuse에서 해당 식별자를 확인한 뒤 다시 실행하세요."
                    ) from None
                if checked_existing(after, item) is None:
                    raise CommandError(
                        f"프롬프트 {item['id']}의 생성 결과가 불확실합니다. "
                        "Langfuse에서 해당 식별자를 확인한 뒤 다시 실행하세요."
                    ) from None
            else:
                if not matches(created, item):
                    raise CommandError(f"프롬프트 {item['id']}의 생성 결과가 일치하지 않습니다.")
            imported += 1
        self.stdout.write(
            f"이관 확인: 기존 {len(legacy)}건, 새로 이관 {imported}건. 원본 DB는 유지됩니다."
        )
