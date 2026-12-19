import uuid
from django.db import migrations, models
from django.db.models.functions import Now
from django.db.models.fields.json import KeyTextTransform
import django.db.models.deletion


def restore_archive(apps, schema_editor):
    model = apps.get_model("worlds", "WikiArtifactObservation")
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
        cursor.execute(f"""UPDATE {work} SET kind = 'preview_actor',
            state = CASE WHEN payload->'actor_rollback'->>'state' = 'running' THEN 'pending' ELSE payload->'actor_rollback'->>'state' END,
            result = payload->'actor_rollback'->'result', lease_until = NULL,
            payload = payload - 'actor_rollback'
            WHERE kind = 'actor_archived_v2' AND payload ? 'actor_rollback'""")


def preserve_archive(apps, schema_editor):
    # Pause new writes/workers for rollback. Preserve every captured value and ID.
    model = apps.get_model("worlds", "WikiArtifactObservation")
    table = model._meta.db_table
    archive = table + "_archive_v1"
    if archive in schema_editor.connection.introspection.table_names():
        raise RuntimeError("An artifact-knowledge archive already exists; preserve it before rollback.")
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"CREATE TABLE {quote(archive)} AS SELECT * FROM {quote(table)}")
        work = quote(apps.get_model("worlds", "WikiRuleWork")._meta.db_table)
        # Old preview readers/queues must not interpret an actor artifact as a v1
        # canonical result or run it under canonical-head guards. Keep chunks and
        # attempts intact; re-upgrade restores the original state and audit data.
        cursor.execute(f"""UPDATE {work} SET kind = 'actor_archived_v2', state = 'rejected',
            lease_generation = lease_generation + 1, lease_until = NULL,
            payload = payload || jsonb_build_object('actor_rollback', jsonb_build_object('state', state, 'result', result)),
            result = '{{"error_status":409,"error":{{"code":"COMPATIBLE_READER_REQUIRED","message":"This actor artifact requires the version 2 reader."}}}}'::jsonb
            WHERE kind IN ('preview_rule', 'preview_actor') AND payload ? 'actor_scope'""")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0051_bounded_author_previews")]
    operations = [
        migrations.CreateModel(name="WikiArtifactObservation", fields=[
            ("created_at", models.DateTimeField(db_default=Now())),
            ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ("format_version", models.PositiveSmallIntegerField(db_default=1, default=1)),
            ("snapshot", models.JSONField()), ("public_refs", models.JSONField(default=list)),
            ("source_edit", models.PositiveBigIntegerField()), ("learned_at", models.PositiveBigIntegerField()),
            ("learning_note", models.CharField(blank=True, default="", max_length=500)),
            ("author_only", models.BooleanField(default=False)),
            ("definition_revision", models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, to="worlds.wikirulerevision")),
            ("quest_award", models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, to="worlds.wikiquestaward")),
            ("observer", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, related_name="artifact_knowledge", to="worlds.wikientry")),
            ("learning_source", models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, related_name="+", to="worlds.wikientry")),
        ], options={"indexes": [models.Index(fields=["observer", "learned_at", "id"], name="wiki_artifact_knowledge")],
            "constraints": [models.CheckConstraint(condition=(models.Q(definition_revision__isnull=False, quest_award__isnull=True)
                | models.Q(definition_revision__isnull=True, quest_award__isnull=False)), name="wiki_artifact_one_source"),
                models.CheckConstraint(condition=models.Q(format_version__gte=1), name="wiki_artifact_format_positive")]}),
        migrations.RunPython(restore_archive, preserve_archive),
        migrations.RemoveIndex(model_name="wikirulework", name="wiki_save_queue_ready"),
        migrations.AddIndex(model_name="wikirulework", index=models.Index(fields=["available_at", "created_at"],
            condition=models.Q(kind__in=["save_validation", "index_rebuild", "preview_rule", "preview_response", "preview_repairs", "preview_actor"],
                state__in=["pending", "running"]), name="wiki_save_queue_ready")),
        migrations.RemoveConstraint(model_name="wikirulework", name="wiki_preview_request_key"),
        migrations.AddConstraint(model_name="wikirulework", constraint=models.UniqueConstraint(
            models.F("wiki"), models.F("principal"), models.F("kind"), KeyTextTransform("preview_key", "payload"),
            condition=models.Q(kind__in=["preview_rule", "preview_response", "preview_repairs", "preview_actor"]), name="wiki_preview_request_key")),
    ]
