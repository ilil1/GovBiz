from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0038_remove_empty_rag_schema")]

    operations = [
        migrations.AddField(
            model_name="evaluationschedulesettings",
            name="live_enabled",
            field=models.BooleanField(default=None, null=True),
        ),
    ]
