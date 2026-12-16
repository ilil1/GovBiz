"""종료한 판정 전용 작업의 중복 접수 방지 테이블만 제거한다."""

from django.db import migrations
from django.db.models import Q


def check_retired_jobs(apps, schema_editor):
    db = schema_editor.connection.alias
    links = apps.get_model("evaluations", "EvaluationJudgeResume").objects.using(db)
    if links.exists():
        raise RuntimeError(
            "판정 재개 접수 기록이 남아 있습니다. 원본 연결과 백업을 확인한 뒤 이관하세요."
        )
    runs = apps.get_model("evaluations", "EvaluationRun").objects.using(db)
    retired = runs.filter(
        Q(execution_mode__in=["judge", "recovery"])
        | Q(execution_spec__evaluation_scope="source-chunks-retrieval-answer")
    )
    reservations = apps.get_model("evaluations", "EvaluationBudgetReservation").objects.using(db)
    if (
        retired.filter(status__in=["REQUESTED", "QUEUED", "RUNNING", "CANCELLING"]).exists()
        or reservations.filter(run__in=retired, closed_at__isnull=True).exists()
    ):
        raise RuntimeError(
            "기존 평가의 진행 중인 작업과 열린 예약을 이전 버전에서 먼저 종료하세요."
        )


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0045_remove_incremental_tokens")]

    operations = [
        migrations.RunPython(check_retired_jobs, migrations.RunPython.noop),
        migrations.DeleteModel(name="EvaluationJudgeResume"),
    ]
