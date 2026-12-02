import uuid

from django.db import migrations, models
import django.db.models.deletion
import django.db.models.functions.datetime


def preserve_populated_proofs(apps, schema_editor):
    proof = apps.get_model("worlds", "WikiGrantTemporalProof")
    if proof._base_manager.using(schema_editor.connection.alias).exists():
        raise RuntimeError("Grant temporal proofs are populated. Pause writes/workers and retain the compatible reader and schema; destructive downgrade is blocked.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0064_applied_transition_ends")]
    operations = [
        migrations.CreateModel(name="WikiGrantTemporalProof", fields=[
            ("created_at", models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
            ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ("phase", models.CharField(max_length=16)),
            ("source_edit", models.PositiveBigIntegerField()),
            ("profile", models.CharField(max_length=64)),
            ("snapshot", models.JSONField()),
            ("grant", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, related_name="temporal_proofs", to="worlds.wikilearnedability")),
            ("publication", models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, related_name="+", to="worlds.wikirulework")),
        ], options={"base_manager_name": "all_objects", "default_manager_name": "objects",
            "indexes": [models.Index(fields=["grant", "-source_edit"], name="wiki_grant_temporal_history")],
            "constraints": [models.UniqueConstraint(fields=("grant", "phase", "source_edit"), condition=models.Q(publication__isnull=True), name="wiki_unique_grant_phase_proof"),
                models.UniqueConstraint(fields=("grant", "phase", "source_edit", "publication"), condition=models.Q(publication__isnull=False), name="wiki_unique_grant_phase_proof_private")]},
            managers=[("objects", models.Manager()), ("all_objects", models.Manager())]),
        migrations.AddField(model_name="wikigrantevaluation", name="temporal_proof", field=models.ForeignKey(null=True,
            on_delete=django.db.models.deletion.RESTRICT, related_name="acquisition_evaluations", to="worlds.wikigranttemporalproof")),
        migrations.AddField(model_name="wikiretentionevaluation", name="temporal_proof", field=models.ForeignKey(null=True,
            on_delete=django.db.models.deletion.RESTRICT, related_name="retention_evaluations", to="worlds.wikigranttemporalproof")),
        migrations.RunPython(migrations.RunPython.noop, preserve_populated_proofs),
    ]
