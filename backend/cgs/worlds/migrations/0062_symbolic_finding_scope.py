from django.db import migrations, models


def prevent_populated_downgrade(apps, schema_editor):
    alias = schema_editor.connection.alias
    names = ("WikiAssertionAnchor", "WikiAssertionEventBoundary", "WikiEventOrderEvidence", "WikiSlotHistoryCoverage")
    populated = any(apps.get_model("worlds", name)._base_manager.using(alias).exists() for name in names)
    populated = populated or apps.get_model("worlds", "WikiAssertion")._base_manager.using(alias).filter(from_tick__isnull=True).exists()
    populated = populated or apps.get_model("worlds", "WikiRuleEvaluation")._base_manager.using(alias).filter(tick__isnull=True).exists()
    populated = populated or apps.get_model("worlds", "WikiEvent")._base_manager.using(alias).filter(requires_exact_date=True).exists()
    populated = populated or apps.get_model("worlds", "WikiFinding")._base_manager.using(alias).filter(from_tick__isnull=True).exists()
    if populated:
        raise RuntimeError("Temporal evidence is populated. Pause writes/workers and retain the compatible reader and data; destructive downgrade is blocked.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0061_temporal_initial_inventory")]
    operations = [
        migrations.AlterField(model_name="wikifinding", name="from_tick", field=models.PositiveBigIntegerField(null=True)),
        migrations.AddConstraint(model_name="wikifinding", constraint=models.CheckConstraint(
            condition=models.Q(from_tick__isnull=False) | (
                models.Q(details__has_key="kind") & models.Q(details__kind="temporal_finding_scope") &
                models.Q(details__has_key="version") & models.Q(details__version=1)), name="wiki_finding_position")),
        migrations.RunPython(migrations.RunPython.noop, prevent_populated_downgrade),
    ]
