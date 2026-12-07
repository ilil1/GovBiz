from django.db import migrations


def require_empty_rag_schema(apps, schema_editor):
    for name in ("RagCaseReview", "RagReferenceReview", "ManagedRagPlan"):
        if (
            apps.get_model("evaluations", name)
            .objects.using(schema_editor.connection.alias)
            .exists()
        ):
            raise RuntimeError("Remove RAG evaluation data before applying this migration.")
    baseline = apps.get_model("evaluations", "EvaluationBaseline")
    changes = apps.get_model("evaluations", "EvaluationBaselineChange")
    if (
        baseline.objects.using(schema_editor.connection.alias)
        .filter(rag_assessment__isnull=False)
        .exists()
        or changes.objects.using(schema_editor.connection.alias)
        .filter(rag_assessment__isnull=False)
        .exists()
        or changes.objects.using(schema_editor.connection.alias)
        .filter(previous_rag_assessment__isnull=False)
        .exists()
    ):
        raise RuntimeError("Remove RAG baseline references before applying this migration.")


class Migration(migrations.Migration):
    dependencies = [("evaluations", "0037_evaluation_preserved_usage")]

    operations = [
        migrations.RunPython(require_empty_rag_schema, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="evaluationbaseline", name="baseline_one_review_type"
        ),
        migrations.RemoveConstraint(
            model_name="evaluationbaselinechange",
            name="baseline_change_one_review_type",
        ),
        migrations.RemoveConstraint(
            model_name="evaluationbaselinechange",
            name="baseline_previous_one_review_type",
        ),
        migrations.RemoveField(model_name="evaluationbaseline", name="rag_assessment"),
        migrations.RemoveField(model_name="evaluationbaselinechange", name="rag_assessment"),
        migrations.RemoveField(
            model_name="evaluationbaselinechange", name="previous_rag_assessment"
        ),
        migrations.DeleteModel(name="RagCaseReview"),
        migrations.DeleteModel(name="RagReferenceReview"),
        migrations.DeleteModel(name="ManagedRagPlan"),
    ]
