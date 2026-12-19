from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def preserve_named_position_lessons(apps, schema_editor):
    model = apps.get_model("worlds", "WikiArtifactObservation")
    if model.objects.using(schema_editor.connection.alias).filter(format_version=8).exists():
        raise IrreversibleError("This database contains captured named-position lessons. Preserve their compatible schema.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0084_ordered_unit_rate_compatibility")]
    operations = [
        migrations.RemoveConstraint(model_name="wikiartifactobservation", name="wiki_artifact_one_source"),
        migrations.AddConstraint(model_name="wikiartifactobservation", constraint=models.CheckConstraint(condition=(
            (models.Q(unit_conversion_revision__isnull=True) & ~models.Q(format_version__in=(7, 8)) & (
                models.Q(definition_revision__isnull=False, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)
                | models.Q(definition_revision__isnull=True, quest_award__isnull=False, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)
                | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=False, property_value__isnull=True, temporal_evaluation__isnull=True)
                | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=False, temporal_evaluation__isnull=True)
                | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=False)
            )) | models.Q(format_version=7, unit_conversion_revision__isnull=False,
                definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True,
                temporal_evaluation__isnull=True) | models.Q(format_version=8, snapshot__kind="temporal_assessment",
                snapshot__profile="cgs.captured-temporal-state-lesson.v2", snapshot__has_key="_audit",
                snapshot___audit__has_keys=("work", "source_edit", "question", "disclosure_digest", "visibility_refs"),
                unit_conversion_revision__isnull=True, definition_revision__isnull=True, quest_award__isnull=True,
                ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)), name="wiki_artifact_one_source")),
        migrations.RunPython(migrations.RunPython.noop, preserve_named_position_lessons),
    ]
