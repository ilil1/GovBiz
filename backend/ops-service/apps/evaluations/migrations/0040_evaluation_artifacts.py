from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0039_schedule_live_permission")]

    operations = [
        migrations.CreateModel(
            name="EvaluationArtifact",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("run_id", models.UUIDField()),
                ("name", models.CharField(db_collation="utf8mb4_bin", max_length=255)),
                ("content", models.BinaryField()),
                ("sha256", models.CharField(max_length=64)),
                ("byte_size", models.PositiveBigIntegerField()),
                ("version", models.PositiveBigIntegerField(default=1)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("run_id", "name"), name="evaluation_artifact_unique"
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="EvaluationArtifactWriter",
            fields=[
                ("run_id", models.UUIDField(primary_key=True, serialize=False)),
                ("worker_id", models.UUIDField()),
                ("flow_id", models.UUIDField()),
                ("spec_hash", models.CharField(blank=True, max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name="EvaluationLegacyReportVerification",
            fields=[
                ("run_id", models.UUIDField(primary_key=True, serialize=False)),
                ("manifest_sha256", models.CharField(max_length=64)),
                ("report_sha256", models.CharField(max_length=64)),
                ("verified_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
    ]
