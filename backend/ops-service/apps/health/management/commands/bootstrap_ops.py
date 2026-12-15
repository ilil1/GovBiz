"""Ops 시작에 필요한 DB 준비가 끝난 뒤 환경별 운영 프롬프트를 확인한다."""

from django.conf import settings
from django.core.management import BaseCommand, CommandError, call_command

from apps.evaluations.prompt_releases import (
    PromptUnavailable,
    ReleaseConflict,
    ensure_default_prompt,
)


class Command(BaseCommand):
    help = "Ops 시작 시 Langfuse 운영 이력이 비어 있으면 기본 프롬프트를 v1으로 등록합니다."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--local-reviews", action="store_true", help="로컬 DB와 검토 이력 준비")
        group.add_argument("--migrate", action="store_true", help="배포용 DB 마이그레이션 실행")

    def handle(self, *args, **options):
        output = {"stdout": self.stdout, "verbosity": options["verbosity"]}
        if options["local_reviews"]:
            call_command("bootstrap_local_reviews", "--allow-schema-only", **output)
        elif options["migrate"]:
            call_command("migrate_deployment", **output)

        try:
            entry, created = ensure_default_prompt()
        except ReleaseConflict:
            raise CommandError("운영 프롬프트 변경 잠금을 확보하지 못했습니다.") from None
        except (PromptUnavailable, OSError, KeyError, TypeError, ValueError):
            raise CommandError(
                "프롬프트 초기화 실패. Langfuse 연결과 production 라벨, 운영 이력을 확인하세요."
            ) from None
        if entry is None:
            self.stdout.write("운영 프롬프트 기능이 꺼져 있어 초기화를 건너뜁니다.")
            return
        result = "최초 등록" if created else "유지"
        self.stdout.write(
            f"{settings.LANGFUSE_ENVIRONMENT} 운영 프롬프트 v{entry['version']} {result}"
        )
