import django.db.models.deletion
from django.db import migrations, models


def restore_temporal_lessons(apps, schema_editor):
    model = apps.get_model("worlds", "WikiArtifactObservation")
    table, quote = model._meta.db_table, schema_editor.quote_name
    archive = table + "_temporal_archive_v4"
    if archive not in schema_editor.connection.introspection.table_names():
        return
    columns = ", ".join(quote(field.column) for field in model._meta.local_fields)
    work = quote(apps.get_model("worlds", "WikiRuleWork")._meta.db_table)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"INSERT INTO {quote(table)} ({columns}) SELECT {columns} FROM {quote(archive)}")
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(f"DROP TABLE {quote(archive)}")
        cursor.execute(f"""UPDATE {work} SET kind = 'preview_actor',
            state = CASE WHEN payload->'temporal_rollback'->>'state' = 'running' THEN 'pending' ELSE payload->'temporal_rollback'->>'state' END,
            result = payload->'temporal_rollback'->'result', payload = payload - 'temporal_rollback', lease_until = NULL
            WHERE kind = 'actor_temporal_v4' AND payload ? 'temporal_rollback'""")


def archive_temporal_lessons(apps, schema_editor):
    # Pause writers/workers before a paired rollback. Canonical captured checks
    # remain in place; retain all lesson IDs, public copies and private audit.
    model = apps.get_model("worlds", "WikiArtifactObservation")
    table, quote = model._meta.db_table, schema_editor.quote_name
    archive = table + "_temporal_archive_v4"
    if archive in schema_editor.connection.introspection.table_names():
        raise RuntimeError("A temporal lesson archive exists; preserve it before rollback.")
    work = quote(apps.get_model("worlds", "WikiRuleWork")._meta.db_table)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"CREATE TABLE {quote(archive)} AS SELECT * FROM {quote(table)} WHERE temporal_evaluation_id IS NOT NULL")
        cursor.execute(f"DELETE FROM {quote(table)} WHERE temporal_evaluation_id IS NOT NULL")
        cursor.execute(f"""UPDATE {work} SET kind = 'actor_temporal_v4', state = 'rejected',
            lease_generation = lease_generation + 1, lease_until = NULL,
            payload = payload || jsonb_build_object('temporal_rollback', jsonb_build_object('state', state, 'result', result)),
            result = '{{"error_status":409,"error":{{"code":"COMPATIBLE_READER_REQUIRED","message":"This temporal lesson needs its compatible actor reader."}}}}'::jsonb
            WHERE kind = 'preview_actor' AND payload->'request'->>'_actor_profile' = 'actor-temporal-v2.5'""")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0062_symbolic_finding_scope")]
    operations = [
        migrations.RemoveConstraint(model_name="wikiartifactobservation", name="wiki_artifact_one_source"),
        migrations.AddField(model_name="wikiartifactobservation", name="temporal_evaluation",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, to="worlds.wikiruleevaluation")),
        migrations.AddConstraint(model_name="wikiartifactobservation", constraint=models.CheckConstraint(condition=(
            models.Q(definition_revision__isnull=False, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)
            | models.Q(definition_revision__isnull=True, quest_award__isnull=False, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)
            | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=False, property_value__isnull=True, temporal_evaluation__isnull=True)
            | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=False, temporal_evaluation__isnull=True)
            | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=False)), name="wiki_artifact_one_source")),
        migrations.RunPython(restore_temporal_lessons, archive_temporal_lessons),
    ]
