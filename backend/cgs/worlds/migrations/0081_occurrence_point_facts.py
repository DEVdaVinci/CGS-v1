import uuid

from django.db import migrations, models
from django.db.models.deletion import RESTRICT
from django.db.models.functions import Now


def require_compatible_point_history_reader(apps, schema_editor):
    anchor = apps.get_model("worlds", "WikiAssertionAnchor")
    step = apps.get_model("worlds", "WikiEventStep")
    alias = schema_editor.connection.alias
    if anchor.objects.using(alias).filter(persistence="instant").exists() or step.objects.using(alias).exists():
        raise RuntimeError("Occurrence positions need their compatible reader. Retain the recorded history and use a documented restore.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0080_draft_record_identity")]

    operations = [
        migrations.CreateModel(
            name="WikiEventStep",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("event", models.ForeignKey(on_delete=RESTRICT, related_name="ordered_steps", to="worlds.wikievent")),
                ("name", models.CharField(max_length=100)),
                ("ordinal", models.PositiveSmallIntegerField()),
                ("source", models.ForeignKey(on_delete=RESTRICT, related_name="canonical_event_steps", to="worlds.wikientry")),
                ("basis", models.CharField(max_length=24, choices=[("world_authored_canon", "Explicit world-authored canonical account")])),
                ("source_edit", models.PositiveBigIntegerField()),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=["event", "ordinal"], name="wiki_event_step_order"),
                models.CheckConstraint(condition=models.Q(ordinal__range=(1, 64)), name="wiki_event_step_ordinal"),
                models.CheckConstraint(condition=models.Q(basis="world_authored_canon"), name="wiki_event_step_basis"),
            ]},
        ),
        migrations.AddField(
            model_name="wikiassertionanchor", name="step",
            field=models.ForeignKey(null=True, on_delete=RESTRICT, related_name="anchors", to="worlds.wikieventstep"),
        ),
        migrations.AddField(
            model_name="wikiassertioneventboundary", name="step",
            field=models.ForeignKey(null=True, on_delete=RESTRICT, related_name="boundaries", to="worlds.wikieventstep"),
        ),
        migrations.AddField(
            model_name="wikislothistorycoverage", name="from_step",
            field=models.ForeignKey(null=True, on_delete=RESTRICT, related_name="coverage_started", to="worlds.wikieventstep"),
        ),
        migrations.AddField(
            model_name="wikislothistorycoverage", name="through_step",
            field=models.ForeignKey(null=True, on_delete=RESTRICT, related_name="coverage_through", to="worlds.wikieventstep"),
        ),
        migrations.RemoveConstraint(
            model_name="wikiassertionanchor", name="wiki_anchor_persistence",
        ),
        migrations.AlterField(
            model_name="wikiassertionanchor", name="persistence",
            field=models.CharField(choices=[
                ("standing", "Standing until an explicit end"), ("instant", "At the recorded instant only"),
            ], max_length=8),
        ),
        migrations.AddConstraint(
            model_name="wikiassertionanchor",
            constraint=models.CheckConstraint(
                condition=models.Q(persistence__in=("standing", "instant")), name="wiki_anchor_persistence",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, require_compatible_point_history_reader),
    ]
