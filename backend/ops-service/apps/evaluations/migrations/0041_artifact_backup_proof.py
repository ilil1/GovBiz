from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0040_evaluation_artifacts")]

    operations = [
        migrations.AddField(
            model_name="evaluationartifactwriter",
            name="journal_synced",
            field=models.BooleanField(default=False),
        ),
        migrations.CreateModel(
            name="EvaluationArtifactImportProof",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("complete", models.BooleanField(default=False)),
                ("inventory", models.JSONField(default=list)),
                ("inventory_sha256", models.CharField(blank=True, max_length=64)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(id=1), name="single_artifact_import_proof"
                    )
                ]
            },
        ),
    ]
