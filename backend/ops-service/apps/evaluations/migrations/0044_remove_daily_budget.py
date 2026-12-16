"""하루 한도와 그 변경 이력만 삭제한다. 역방향 이관은 빈 테이블만 복원한다."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0043_artifact_result_verified")]

    operations = [
        migrations.DeleteModel(name="EvaluationDailyBudgetChange"),
        migrations.DeleteModel(name="EvaluationDailyBudget"),
    ]
