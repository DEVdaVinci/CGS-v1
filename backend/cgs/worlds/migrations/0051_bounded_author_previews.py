from django.db import migrations, models
from django.db.models.fields.json import KeyTextTransform


KINDS = ("preview_rule", "preview_response", "preview_repairs")


def restore_previews(apps, schema_editor):
    Work = apps.get_model("worlds", "WikiRuleWork")
    for work in Work.objects.filter(kind__in=KINDS, state="archived").only("pk", "state", "result", "lease_until").iterator(chunk_size=128):
        archive = work.result.get("_preview_rollback")
        if archive is None:
            raise RuntimeError("The archived preview state is unavailable.")
        work.state = "pending" if archive["state"] == "running" else archive["state"]
        work.result = archive["result"]
        work.lease_until = None
        work.save(update_fields=["state", "result", "lease_until"])


def archive_previews(apps, schema_editor):
    # Pause workers before rollback. Keep every input/cache/result for upgrade.
    Work = apps.get_model("worlds", "WikiRuleWork")
    for work in Work.objects.filter(kind__in=KINDS).exclude(state="archived").only("pk", "state", "result", "lease_until").iterator(chunk_size=128):
        work.result = {"_preview_rollback": {"state": work.state, "result": work.result},
            "outstanding": "This archived preview requires a compatible preview reader."}
        work.state = "archived"
        work.lease_until = None
        work.save(update_fields=["state", "result", "lease_until"])
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0050_worker_cursor_digest_versions")]
    operations = [
        migrations.RemoveIndex(model_name="wikirulework", name="wiki_save_queue_ready"),
        migrations.AddIndex(model_name="wikirulework", index=models.Index(
            fields=["available_at", "created_at"], condition=models.Q(kind__in=["save_validation", "index_rebuild", *KINDS],
                state__in=["pending", "running"]), name="wiki_save_queue_ready")),
        migrations.AddConstraint(model_name="wikirulework", constraint=models.UniqueConstraint(
            models.F("wiki"), models.F("principal"), models.F("kind"), KeyTextTransform("preview_key", "payload"),
            condition=models.Q(kind__in=list(KINDS)), name="wiki_preview_request_key")),
        migrations.RunPython(restore_previews, archive_previews),
    ]
