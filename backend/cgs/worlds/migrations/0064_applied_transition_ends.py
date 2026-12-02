import uuid

from django.db import migrations, models
import django.db.models.deletion
import django.db.models.functions.datetime


def preserve_populated_ends(apps, schema_editor):
    model = apps.get_model("worlds", "WikiAppliedTransitionEnd")
    if model.objects.using(schema_editor.connection.alias).exists():
        raise RuntimeError("Applied temporal boundaries are populated. Pause writes/workers and retain the compatible reader and schema; destructive downgrade is blocked.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0063_temporal_assessment_knowledge")]
    operations = [
        migrations.CreateModel(name="WikiAppliedTransitionEnd", fields=[
            ("created_at", models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
            ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ("source_edit", models.PositiveBigIntegerField()),
            ("profile", models.CharField(max_length=64)),
            ("capture", models.JSONField()),
            ("assertion", models.OneToOneField(on_delete=django.db.models.deletion.RESTRICT, related_name="applied_end", to="worlds.wikiassertion")),
            ("applied_event", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, related_name="derived_effect_ends", to="worlds.wikievent")),
            ("next_producer", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, related_name="preceding_applied_effects", to="worlds.wikiassertion")),
            ("boundary_event", models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, related_name="derived_predecessor_ends", to="worlds.wikievent")),
        ]),
        migrations.RunPython(migrations.RunPython.noop, preserve_populated_ends),
    ]
