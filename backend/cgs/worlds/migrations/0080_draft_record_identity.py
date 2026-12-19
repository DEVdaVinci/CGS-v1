from django.db import migrations, models
import django.db.models.deletion


def record_existing_identities(apps, schema_editor):
    DraftRevision = apps.get_model("worlds", "DraftRevision")
    DraftRecordKey = apps.get_model("worlds", "DraftRecordKey")
    database = schema_editor.connection.alias
    source = DraftRevision.objects.using(database).order_by("draft_id", "revision").values_list(
        "draft_id", "revision", "document", "provenance")
    active_draft = previous_revision = None
    keys = {}
    last_seen = {}

    def store_keys():
        DraftRecordKey.objects.using(database).bulk_create(keys.values(), batch_size=512)

    for draft_id, revision, document, provenance in source.iterator(chunk_size=128):
        if draft_id != active_draft:
            store_keys()
            keys.clear()
            last_seen.clear()
            previous_revision = None
            active_draft = draft_id
        restored = {edit["pointer"] for edit in provenance.get("edits", ())
            if edit.get("op") == "restore" and edit.get("from_revision", revision) < revision}
        for collection in ("facts", "rules"):
            for identity in document.get(collection, {}):
                key = (collection, identity)
                if key not in keys:
                    keys[key] = DraftRecordKey(draft_id=draft_id, collection=collection, record_id=identity,
                        first_revision=revision)
                elif (last_seen[key] != previous_revision or previous_revision != revision - 1) and f"/{collection}/{identity}" not in restored:
                    # The original command may never have described whether this was restoration or reuse.
                    keys[key].ambiguous_history = True
                last_seen[key] = revision
        previous_revision = revision
    store_keys()


class Migration(migrations.Migration):
    dependencies = [("worlds", "0079_property_modifier_current_revision")]
    operations = [
        migrations.CreateModel(
            name="DraftRecordKey",
            fields=[
                ("pk", models.CompositePrimaryKey("draft_id", "collection", "record_id", blank=True, editable=False, primary_key=True, serialize=False)),
                ("collection", models.CharField(max_length=5)),
                ("record_id", models.UUIDField()),
                ("first_revision", models.PositiveBigIntegerField()),
                ("ambiguous_history", models.BooleanField(default=False)),
                ("draft", models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.RESTRICT, to="worlds.worlddraft")),
            ],
            options={"db_table": "draft_record_key", "constraints": [
                models.CheckConstraint(condition=models.Q(collection__in=("facts", "rules")), name="draft_record_key_collection")]},
        ),
        migrations.RunPython(record_existing_identities, migrations.RunPython.noop),
    ]
