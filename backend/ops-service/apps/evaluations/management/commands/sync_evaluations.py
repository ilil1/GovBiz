"""화면 조회와 독립적으로 Prefect 실행 상태를 Ops DB에 반영한다."""

import signal
from threading import Event

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections

from apps.evaluations.prefect_client import PrefectUnavailable
from apps.evaluations.prefect_schedules import sync_schedules
from apps.evaluations.production_quality import process_pending_samples, prune_expired_samples
from apps.evaluations.services import sync_pending_runs


class Command(BaseCommand):
    help = "평가 상태·정기 계획 동기화와 운영 표본의 무료 검사·보존 기간 정리를 수행합니다."

    def add_arguments(self, parser):
        parser.add_argument("--watch", action="store_true")
        parser.add_argument("--interval", type=int, default=10)
        parser.add_argument("--batch-size", type=int, default=25)

    def handle(self, *args, **options):
        interval, batch_size = options["interval"], options["batch_size"]
        if not 2 <= interval <= 300 or not 1 <= batch_size <= 100:
            raise CommandError("interval은 2~300초, batch-size는 1~100이어야 합니다.")
        stopped = Event()
        previous = {}
        schedule_revision = None
        if options["watch"]:
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous[signum] = signal.signal(signum, lambda *_: stopped.set())
        try:
            while not stopped.is_set():
                close_old_connections()
                try:
                    prune_expired_samples()
                    checked = process_pending_samples(batch_size=batch_size)
                    count = sync_pending_runs(batch_size=batch_size, interval_seconds=interval)
                    try:
                        schedule_revision = sync_schedules(schedule_revision)
                    except PrefectUnavailable:
                        schedule_revision = None
                        self.stderr.write(
                            "Prefect 정기 일정 동기화 실패. 다음 동기화에서 재시도합니다."
                        )
                except DatabaseError:
                    raise CommandError("상태 동기화 DB 연결·migration을 확인하세요.") from None
                finally:
                    close_old_connections()
                if count or not options["watch"]:
                    self.stdout.write(f"평가 상태 {count}건 확인")
                if checked:
                    self.stdout.write(f"운영 표본 {checked}건 무료 구조 검사")
                if not options["watch"]:
                    break
                stopped.wait(interval)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
