from django.db import migrations, models


def require_single_application(apps, schema_editor):
    association = apps.get_model("worlds", "WikiEventRuleAssociation")
    rows = association.objects.using(schema_editor.connection.alias)
    if rows.values("event_id", "family_id").annotate(total=models.Count("pk")).filter(total__gt=1).exists():
        raise RuntimeError("Multiple rule applications require a compatible reader. Keep schema 0073 or later.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0072_signal_delivery")]
    operations = [
        migrations.AddConstraint("wikieventruleassociation", models.UniqueConstraint(
            fields=["event", "family", "bindings"], condition=models.Q(active=True),
            name="wiki_active_rule_tuple")),
        migrations.RemoveConstraint("wikieventruleassociation", "wiki_event_rule_family"),
        migrations.RunPython(migrations.RunPython.noop, require_single_application),
    ]
