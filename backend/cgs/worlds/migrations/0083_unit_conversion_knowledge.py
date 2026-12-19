from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def preserve_captured_unit_learning(apps, schema_editor):
    observation = apps.get_model("worlds", "WikiArtifactObservation")
    if observation.objects.using(schema_editor.connection.alias).filter(unit_conversion_revision__isnull=False).exists():
        raise IrreversibleError("This schema contains captured unit conversion lessons. Preserve them with the compatible schema.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0082_wiki_historical_units")]
    operations = [
        migrations.AddField(model_name="wikiartifactobservation", name="unit_conversion_revision",
            field=models.ForeignKey(null=True, on_delete=models.RESTRICT, related_name="+", to="worlds.wikiunitconversionrevision")),
        migrations.RemoveConstraint(model_name="wikiartifactobservation", name="wiki_artifact_one_source"),
        migrations.AddConstraint(model_name="wikiartifactobservation", constraint=models.CheckConstraint(condition=(
            (models.Q(unit_conversion_revision__isnull=True) & ~models.Q(format_version=7) & (
                models.Q(definition_revision__isnull=False, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)
                | models.Q(definition_revision__isnull=True, quest_award__isnull=False, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)
                | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=False, property_value__isnull=True, temporal_evaluation__isnull=True)
                | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=False, temporal_evaluation__isnull=True)
                | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=False)
            )) | models.Q(format_version=7, unit_conversion_revision__isnull=False, definition_revision__isnull=True,
                quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)
        ), name="wiki_artifact_one_source")),
        migrations.RunPython(migrations.RunPython.noop, preserve_captured_unit_learning),
    ]
