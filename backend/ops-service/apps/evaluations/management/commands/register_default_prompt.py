"""현재 서비스 기본 프롬프트를 동일 환경의 첫 운영 버전으로 고정한다."""

from django.core.management.base import BaseCommand, CommandError

from ...prompt_releases import PromptUnavailable, ReleaseConflict, register_default_prompt


class Command(BaseCommand):
    help = "운영 이력이 없는 환경에 서비스 기본 프롬프트를 v1으로 등록합니다."

    def add_arguments(self, parser):
        parser.add_argument("--environment", required=True)
        parser.add_argument("--expected-sha256", required=True)
        parser.add_argument("--actor", required=True)

    def handle(self, **options):
        try:
            entry = register_default_prompt(
                environment=options["environment"],
                expected_sha256=options["expected_sha256"],
                actor=options["actor"],
            )
        except ReleaseConflict:
            raise CommandError(
                "기존 운영 이력, 적용 환경, 활성화 설정, 기본 본문 해시와 작업자를 확인하세요."
            ) from None
        except (PromptUnavailable, OSError, KeyError, ValueError, TypeError):
            raise CommandError(
                "등록 결과가 불확실합니다. 재시도 전에 Langfuse 운영 이력을 확인하세요."
            ) from None
        self.stdout.write(
            f"{options['environment']} 운영 v{entry['version']} 등록 완료 · {entry['sha256']}"
        )
