import django.db.models.deletion
from django.db import migrations, models


def restore_archive(apps, schema_editor):
    model = apps.get_model("worlds", "WikiArtifactObservation")
    table, quote = model._meta.db_table, schema_editor.quote_name
    archive = table + "_grant_archive_v2"
    if archive not in schema_editor.connection.introspection.table_names():
        return
    columns = ", ".join(quote(field.column) for field in model._meta.local_fields)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"INSERT INTO {quote(table)} ({columns}) SELECT {columns} FROM {quote(archive)}")
        # AddField's FK index is deferred to schema-editor exit. Resolve restored
        # rows' deferred FK triggers before PostgreSQL builds that index.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(f"DROP TABLE {quote(archive)}")
        work = quote(apps.get_model("worlds", "WikiRuleWork")._meta.db_table)
        cursor.execute(f"""UPDATE {work} SET kind = COALESCE(payload->'grant_rollback'->>'kind', 'preview_actor_use'),
            state = CASE WHEN payload->'grant_rollback'->>'state' = 'running' THEN 'pending' ELSE payload->'grant_rollback'->>'state' END,
            result = payload->'grant_rollback'->'result', lease_until = NULL,
            payload = payload - 'grant_rollback'
            WHERE kind = 'actor_grant_v2' AND payload ? 'grant_rollback'""")


def preserve_archive(apps, schema_editor):
    # Pause writes/workers first. Old source constraints cannot retain grant rows.
    model = apps.get_model("worlds", "WikiArtifactObservation")
    table, quote = model._meta.db_table, schema_editor.quote_name
    archive = table + "_grant_archive_v2"
    if archive in schema_editor.connection.introspection.table_names():
        raise RuntimeError("A grant-knowledge archive exists; preserve it before rollback.")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"CREATE TABLE {quote(archive)} AS SELECT * FROM {quote(table)} WHERE ability_grant_id IS NOT NULL")
        cursor.execute(f"DELETE FROM {quote(table)} WHERE ability_grant_id IS NOT NULL")
        work = quote(apps.get_model("worlds", "WikiRuleWork")._meta.db_table)
        cursor.execute(f"""UPDATE {work} SET kind = 'actor_grant_v2', state = 'rejected',
            lease_generation = lease_generation + 1, lease_until = NULL,
            payload = payload || jsonb_build_object('grant_rollback', jsonb_build_object('state', state, 'result', result, 'kind', kind)),
            result = '{{"error_status":409,"error":{{"code":"COMPATIBLE_READER_REQUIRED","message":"This grant knowledge requires its compatible actor reader."}}}}'::jsonb
            WHERE kind IN ('preview_actor', 'preview_actor_use') AND payload->'request'->>'_actor_profile' = 'actor-use-v2.3'""")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0052_captured_artifact_knowledge")]
    operations = [
        migrations.RemoveConstraint(model_name="wikiartifactobservation", name="wiki_artifact_one_source"),
        migrations.AddField(model_name="wikiartifactobservation", name="ability_grant",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, to="worlds.wikilearnedability")),
        migrations.AddConstraint(model_name="wikiartifactobservation", constraint=models.CheckConstraint(condition=(
            models.Q(definition_revision__isnull=False, quest_award__isnull=True, ability_grant__isnull=True)
            | models.Q(definition_revision__isnull=True, quest_award__isnull=False, ability_grant__isnull=True)
            | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=False)),
            name="wiki_artifact_one_source")),
        migrations.RunPython(restore_archive, preserve_archive),
    ]
