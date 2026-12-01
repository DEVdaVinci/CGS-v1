from django.db import migrations, models


def restore_inputs(apps, schema_editor):
    quote = schema_editor.quote_name
    for name, state in (("WikiEventRuleAssociation", "active"), ("WikiRuleCandidate", "action")):
        table = apps.get_model("worlds", name)._meta.db_table
        archive = table + "_inputs_archive_v1"
        if archive not in schema_editor.connection.introspection.table_names():
            continue
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(f"""UPDATE {quote(table)} AS row SET inputs = old.inputs, {state} = old.{state}
                FROM {quote(archive)} AS old WHERE row.id = old.id""")
            if name == "WikiRuleCandidate":
                cursor.execute(f"""UPDATE {quote(table)} AS row SET evidence = old.evidence
                    FROM {quote(archive)} AS old WHERE row.id = old.id""")
            cursor.execute(f"DROP TABLE {quote(archive)}")


def archive_inputs(apps, schema_editor):
    # Pause writers/workers throughout rollback. Older readers cannot accept a
    # typed call after its value columns have been removed. Preserve IDs/history,
    # hide its active association, and leave an explicitly unresolved candidate.
    quote = schema_editor.quote_name
    for name, state in (("WikiEventRuleAssociation", "active"), ("WikiRuleCandidate", "action")):
        table = apps.get_model("worlds", name)._meta.db_table
        archive = table + "_inputs_archive_v1"
        if archive in schema_editor.connection.introspection.table_names():
            raise RuntimeError("A discovery input archive already exists; preserve it before rollback.")
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(f"CREATE TABLE {quote(archive)} AS SELECT * FROM {quote(table)} WHERE inputs <> '{{}}'::jsonb")
            if name == "WikiEventRuleAssociation":
                cursor.execute(f"UPDATE {quote(table)} SET active = FALSE WHERE inputs <> '{{}}'::jsonb")
            else:
                cursor.execute(f"""UPDATE {quote(table)} SET action = 'unresolved',
                    evidence = jsonb_set(evidence, '{{explanation}}',
                        '"Typed discovery inputs require their compatible reader. Re-upgrade before review."'::jsonb)
                    WHERE inputs <> '{{}}'::jsonb""")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0054_isolated_actor_use_queue")]
    operations = [
        migrations.AlterField(model_name="wikiworld", name="analysis_index_version", field=models.PositiveSmallIntegerField(default=2)),
        migrations.AddField(model_name="wikieventruleassociation", name="inputs", field=models.JSONField(default=dict, db_default={})),
        migrations.AddField(model_name="wikirulecandidate", name="inputs", field=models.JSONField(default=dict, db_default={})),
        migrations.RunPython(restore_inputs, archive_inputs),
    ]
