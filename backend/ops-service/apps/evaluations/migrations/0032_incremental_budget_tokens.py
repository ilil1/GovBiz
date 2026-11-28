from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0031_managed_datasets")]

    operations = [
        migrations.AddField(
            model_name="evaluationbudgetreservation",
            name="incremental_tokens",
            field=models.BooleanField(default=False),
        ),
    ]
