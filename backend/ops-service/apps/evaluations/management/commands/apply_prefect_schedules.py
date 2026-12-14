"""Prefect 복원 후 현재 승인된 계획을 한 번 다시 반영한다."""

from django.core.management.base import BaseCommand, CommandError

from apps.evaluations.prefect_client import PrefectUnavailable
from apps.evaluations.prefect_schedules import apply_schedules


class Command(BaseCommand):
    help = "저장된 정기 평가 계획을 Prefect에 다시 반영합니다. 승인 기간 내 회차가 예약됩니다."

    def handle(self, *args, **options):
        try:
            apply_schedules()
        except PrefectUnavailable:
            raise CommandError("Prefect와 정기 평가 Deployment 상태를 확인하세요.") from None
        self.stdout.write("정기 평가 일정 반영을 완료했습니다.")
