from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0042_evaluation_judge_resume")]

    operations = [
        migrations.AddField(
            model_name="evaluationartifactwriter",
            name="result_verified",
            field=models.BooleanField(null=True),
        ),
    ]
