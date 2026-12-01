import django.db.models.deletion
from django.db import migrations, models
from django.db.models.fields.json import KeyTextTransform


def restore_property_knowledge(apps, schema_editor):
    table = apps.get_model("worlds", "WikiArtifactObservation")._meta.db_table
    quote = schema_editor.quote_name
    archive = table + "_property_archive_v3"
    if archive not in schema_editor.connection.introspection.table_names():
        return
    columns = ", ".join(quote(field.column) for field in apps.get_model("worlds", "WikiArtifactObservation")._meta.local_fields)
    work = quote(apps.get_model("worlds", "WikiRuleWork")._meta.db_table)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"INSERT INTO {quote(table)} ({columns}) SELECT {columns} FROM {quote(archive)}")
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(f"DROP TABLE {quote(archive)}")
        cursor.execute(f"""UPDATE {work} SET kind = 'preview_actor_response',
            state = CASE WHEN payload->'property_rollback'->>'state' = 'running' THEN 'pending' ELSE payload->'property_rollback'->>'state' END,
            result = payload->'property_rollback'->'result', payload = payload - 'property_rollback', lease_until = NULL
            WHERE kind = 'actor_response_v3' AND payload ? 'property_rollback'""")


def archive_property_knowledge(apps, schema_editor):
    # Pause writers/workers before rollback. Older readers keep their v1/v2
    # lessons but cannot claim the new conditional response task/profile.
    quote = schema_editor.quote_name
    table = apps.get_model("worlds", "WikiArtifactObservation")._meta.db_table
    archive = table + "_property_archive_v3"
    if archive in schema_editor.connection.introspection.table_names():
        raise RuntimeError("A property knowledge archive exists; preserve it before rollback.")
    work = quote(apps.get_model("worlds", "WikiRuleWork")._meta.db_table)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"CREATE TABLE {quote(archive)} AS SELECT * FROM {quote(table)} WHERE property_value_id IS NOT NULL")
        cursor.execute(f"DELETE FROM {quote(table)} WHERE property_value_id IS NOT NULL")
        cursor.execute(f"""UPDATE {work} SET kind = 'actor_response_v3', state = 'rejected', lease_generation = lease_generation + 1, lease_until = NULL,
            payload = payload || jsonb_build_object('property_rollback', jsonb_build_object('state', state, 'result', result)),
            result = '{{"error_status":409,"error":{{"code":"COMPATIBLE_READER_REQUIRED","message":"This property knowledge requires its compatible response reader."}}}}'::jsonb
            WHERE kind = 'preview_actor_response'""")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0055_discovery_typed_inputs")]
    operations = [
        migrations.RemoveConstraint(model_name="wikiartifactobservation", name="wiki_artifact_one_source"),
        migrations.AddField(model_name="wikiartifactobservation", name="property_value",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, to="worlds.wikipropertyvalue")),
        migrations.AddConstraint(model_name="wikiartifactobservation", constraint=models.CheckConstraint(condition=(
            models.Q(definition_revision__isnull=False, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True)
            | models.Q(definition_revision__isnull=True, quest_award__isnull=False, ability_grant__isnull=True, property_value__isnull=True)
            | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=False, property_value__isnull=True)
            | models.Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=False)), name="wiki_artifact_one_source")),
        migrations.RemoveIndex(model_name="wikirulework", name="wiki_save_queue_ready"),
        migrations.AddIndex(model_name="wikirulework", index=models.Index(fields=["available_at", "created_at"],
            condition=models.Q(kind__in=["save_validation", "index_rebuild", "preview_rule", "preview_response", "preview_repairs", "preview_actor", "preview_actor_use", "preview_actor_response"],
                state__in=["pending", "running"]), name="wiki_save_queue_ready")),
        migrations.RemoveConstraint(model_name="wikirulework", name="wiki_preview_request_key"),
        migrations.AddConstraint(model_name="wikirulework", constraint=models.UniqueConstraint(models.F("wiki"), models.F("principal"), models.F("kind"), KeyTextTransform("preview_key", "payload"),
            condition=models.Q(kind__in=["preview_rule", "preview_response", "preview_repairs", "preview_actor", "preview_actor_use", "preview_actor_response"]), name="wiki_preview_request_key")),
        migrations.RunPython(restore_property_knowledge, archive_property_knowledge),
    ]
