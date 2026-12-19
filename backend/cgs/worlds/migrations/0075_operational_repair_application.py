import uuid

from django.db import migrations, models
from django.db.models.functions import Now


def retain_saved_repairs(apps, schema_editor):
    application = apps.get_model("worlds", "WikiOperationalRepairApplication")
    if application.objects.using(schema_editor.connection.alias).exists():
        raise RuntimeError("Saved operational repair evidence requires schema 0075 or later.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0074_association_review_reason")]
    operations = [
        migrations.CreateModel(name="WikiOperationalRepairApplication", fields=[
            ("created_at", models.DateTimeField(db_default=Now())),
            ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ("source_edit", models.PositiveBigIntegerField()),
            ("evidence", models.JSONField()),
            ("base_evaluation", models.ForeignKey(on_delete=models.RESTRICT, related_name="reviewed_repairs", to="worlds.wikiruleevaluation")),
            ("successor_evaluation", models.ForeignKey(null=True, on_delete=models.RESTRICT, related_name="reviewed_repair_sources", to="worlds.wikiruleevaluation")),
            ("source", models.ForeignKey(on_delete=models.RESTRICT, related_name="operational_repair_citations", to="worlds.wikientry")),
            ("receipt", models.OneToOneField(null=True, on_delete=models.RESTRICT, to="worlds.mutationreceipt")),
        ]),
        migrations.RunPython(migrations.RunPython.noop, retain_saved_repairs),
    ]
