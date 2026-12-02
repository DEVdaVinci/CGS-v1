import uuid

from django.db import migrations, models
import django.db.models.deletion
import django.db.models.functions.datetime


def preserve_populated_proofs(apps, schema_editor):
    proof = apps.get_model("worlds", "WikiResponseTemporalProof")
    if proof._base_manager.using(schema_editor.connection.alias).exists():
        raise RuntimeError("Response temporal proofs are populated. Pause writes/workers and retain the compatible reader and schema; destructive downgrade is blocked.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0065_grant_temporal_proofs")]
    operations = [
        migrations.CreateModel(name="WikiResponseTemporalProof", fields=[
            ("created_at", models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
            ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ("source_edit", models.PositiveBigIntegerField()),
            ("profile", models.CharField(max_length=64)),
            ("snapshot", models.JSONField()),
            ("evaluation", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, related_name="temporal_proofs", to="worlds.wikiresponseevaluation")),
            ("publication", models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, related_name="+", to="worlds.wikirulework")),
        ], options={"base_manager_name": "all_objects", "default_manager_name": "objects",
            "indexes": [models.Index(fields=["evaluation", "-source_edit"], name="wiki_response_temporal_hist")],
            "constraints": [models.UniqueConstraint(fields=("evaluation",), condition=models.Q(publication__isnull=True), name="wiki_unique_response_temporal_proof"),
                models.UniqueConstraint(fields=("evaluation", "publication"), condition=models.Q(publication__isnull=False), name="wiki_unique_response_temporal_proof_private")]},
            managers=[("objects", models.Manager()), ("all_objects", models.Manager())]),
        migrations.RunPython(migrations.RunPython.noop, preserve_populated_proofs),
    ]
