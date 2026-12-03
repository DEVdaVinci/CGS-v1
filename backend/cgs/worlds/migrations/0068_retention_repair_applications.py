"""Keep typed continuing-repair evidence separate from acquisition repairs."""
import uuid
import django.db.models.deletion
from django.db import migrations, models
from django.db.models.functions import Now


def restore_archive(apps, schema_editor):
    model = apps.get_model("worlds", "WikiRetentionRepairApplication")
    table = model._meta.db_table
    archive = table + "_archive_v1"
    if archive not in schema_editor.connection.introspection.table_names():
        return
    quote = schema_editor.quote_name
    columns = ", ".join(quote(field.column) for field in model._meta.local_fields)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"INSERT INTO {quote(table)} ({columns}) SELECT {columns} FROM {quote(archive)}")
        cursor.execute(f"DROP TABLE {quote(archive)}")
        work = quote(apps.get_model("worlds", "WikiRuleWork")._meta.db_table)
        cursor.execute(f"""UPDATE {work} SET kind = COALESCE(payload->'retention_repair_rollback'->>'kind', 'preview_repair_ranges'),
            state = CASE WHEN payload->'retention_repair_rollback'->>'state' = 'running'
                THEN 'pending' ELSE payload->'retention_repair_rollback'->>'state' END,
            result = payload->'retention_repair_rollback'->'result', lease_until = NULL,
            payload = payload - 'retention_repair_rollback'
            WHERE kind = 'retention_archived_v1' AND payload ? 'retention_repair_rollback'""")


def preserve_archive(apps, schema_editor):
    model = apps.get_model("worlds", "WikiRetentionRepairApplication")
    table = model._meta.db_table
    archive = table + "_archive_v1"
    if archive in schema_editor.connection.introspection.table_names():
        raise RuntimeError("A retention-repair archive already exists; preserve it before rollback.")
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"CREATE TABLE {quote(archive)} AS SELECT * FROM {quote(table)}")
        work = quote(apps.get_model("worlds", "WikiRuleWork")._meta.db_table)
        cursor.execute(f"""UPDATE {work} SET kind = 'retention_archived_v1', state = 'rejected',
            lease_generation = lease_generation + 1, lease_until = NULL,
            payload = payload || jsonb_build_object('retention_repair_rollback',
                jsonb_build_object('kind', kind, 'state', state, 'result', result)),
            result = '{{"error_status":409,"error":{{"code":"COMPATIBLE_READER_REQUIRED",
                "message":"This continuing repair requires its compatible reader."}}}}'::jsonb
            WHERE (kind = 'preview_repair_ranges' AND payload->'request'->>'assessment_kind' = 'retention')
               OR (kind = 'save_validation' AND state IN ('pending', 'running')
                   AND payload->'request'->'command'->>'op' = 'apply_retention_repair')""")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0067_authority_target_index")]
    operations = [
        migrations.CreateModel(name="WikiRetentionRepairApplication", fields=[
            ("created_at", models.DateTimeField(db_default=Now())),
            ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ("source_edit", models.PositiveBigIntegerField()),
            ("from_tick", models.PositiveBigIntegerField()),
            ("until_tick", models.PositiveBigIntegerField(null=True)),
            ("edits", models.JSONField()),
            ("before_state", models.JSONField()),
            ("policy", models.CharField(max_length=6)),
            ("base_evaluation", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, related_name="repairs", to="worlds.wikiretentionevaluation")),
            ("successor_evaluation", models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, related_name="repair_sources", to="worlds.wikiretentionevaluation")),
            ("source", models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, related_name="retention_repair_citations", to="worlds.wikientry")),
            ("receipt", models.OneToOneField(null=True, on_delete=django.db.models.deletion.RESTRICT, to="worlds.mutationreceipt")),
        ]),
        migrations.RunPython(restore_archive, preserve_archive),
    ]
