import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0036_managed_rag_plan")]

    operations = [
        migrations.CreateModel(
            name="EvaluationPreservedUsage",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("usage_date", models.DateField()),
                ("calls", models.PositiveBigIntegerField()),
                ("input_tokens", models.PositiveBigIntegerField()),
                ("output_tokens", models.PositiveBigIntegerField()),
                (
                    "budget",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="evaluations.evaluationbudget",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("budget", "usage_date"), name="preserved_usage_day"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(calls__gt=0), name="preserved_usage_calls"
                    ),
                ],
            },
        ),
    ]
