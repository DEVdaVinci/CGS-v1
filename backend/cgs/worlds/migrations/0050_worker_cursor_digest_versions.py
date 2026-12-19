from django.db import migrations, models


MARKER = "_cursor_digest_version_for_upgrade"


def restore_versions(apps, schema_editor):
    Attempt = apps.get_model("worlds", "WikiWorkProcessAttempt")
    for attempt in Attempt.objects.iterator(chunk_size=128):
        profile = dict(attempt.profile)
        version = profile.pop(MARKER, None)
        if version is not None:
            if version not in (1, 2):
                raise RuntimeError("An archived work cursor digest version is unsupported.")
            attempt.cursor_digest_version = version
            attempt.profile = profile
            attempt.save(update_fields=["cursor_digest_version", "profile"])


def archive_versions(apps, schema_editor):
    # Pause workers before rollback. Preserve how every original hash was made.
    Attempt = apps.get_model("worlds", "WikiWorkProcessAttempt")
    for attempt in Attempt.objects.exclude(cursor_digest_version=1).iterator(chunk_size=128):
        attempt.profile = {**attempt.profile, MARKER: attempt.cursor_digest_version}
        attempt.save(update_fields=["profile"])
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0049_index_audit_generations")]
    operations = [
        migrations.AddField(model_name="wikiworkprocessattempt", name="cursor_digest_version",
            field=models.PositiveSmallIntegerField(default=1, db_default=1)),
        migrations.RunPython(restore_versions, archive_versions),
    ]
