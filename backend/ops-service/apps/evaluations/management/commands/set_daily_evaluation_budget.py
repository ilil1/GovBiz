from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "하루 평가 한도 설정은 더 이상 지원하지 않습니다."

    def add_arguments(self, parser):
        parser.add_argument("--calls", type=int)
        parser.add_argument("--input-tokens", type=int)
        parser.add_argument("--output-tokens", type=int)
        parser.add_argument("--disable", action="store_true")
        parser.add_argument("--actor", required=True)
        parser.add_argument("--reason", required=True)
        parser.add_argument("--request-id", required=True)

    def handle(self, **options):
        raise CommandError(
            "하루 평가 한도는 더 이상 사용하지 않습니다. 전체 사용 한도를 확인하세요."
        )
