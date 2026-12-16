"""종료된 예약의 한도와 사용량을 유지하고 토큰 예약 방식 표시만 제거한다."""

from django.db import migrations


def require_settled_reservations(apps, schema_editor):
    reservation = apps.get_model("evaluations", "EvaluationBudgetReservation")
    if (
        reservation.objects.using(schema_editor.connection.alias)
        .filter(incremental_tokens=True, closed_at__isnull=True)
        .exists()
    ):
        raise RuntimeError(
            "미종료 호출별 토큰 예약이 있습니다. 기존 Ops에서 종료·정산 후 다시 적용하세요."
        )


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0044_remove_daily_budget")]

    operations = [
        migrations.RunPython(require_settled_reservations, migrations.RunPython.noop),
        migrations.RemoveField(model_name="evaluationbudgetreservation", name="incremental_tokens"),
    ]
