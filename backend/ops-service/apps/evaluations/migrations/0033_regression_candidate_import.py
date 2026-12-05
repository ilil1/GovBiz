import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0032_incremental_budget_tokens")]

    operations = [
        migrations.CreateModel(
            name="RegressionCandidateImport",
            fields=[
                ("candidate_id", models.UUIDField(primary_key=True, serialize=False)),
                ("request_sha256", models.CharField(max_length=64)),
                (
                    "change",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="evaluations.evaluationdatasetchange",
                    ),
                ),
                (
                    "dataset",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="evaluations.evaluationdataset",
                    ),
                ),
            ],
        ),
        migrations.AddField(
            model_name="productionregressioncandidate",
            name="imported_dataset",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="source_candidate",
                to="evaluations.evaluationdataset",
            ),
        ),
    ]
