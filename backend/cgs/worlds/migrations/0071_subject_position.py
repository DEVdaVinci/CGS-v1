import uuid

from django.db import migrations, models
from django.db.models.functions import Now


def restore(apps, schema_editor):
    model = apps.get_model("worlds", "WikiSubjectPosition")
    table = model._meta.db_table
    archive = table + "_archive_v1"
    if archive in schema_editor.connection.introspection.table_names():
        quote = schema_editor.quote_name
        columns = ", ".join(quote(field.column) for field in model._meta.local_fields)
        schema_editor.execute(f"INSERT INTO {quote(table)} ({columns}) SELECT {columns} FROM {quote(archive)}")
        schema_editor.execute(f"DROP TABLE {quote(archive)}")


def archive(apps, schema_editor):
    table = apps.get_model("worlds", "WikiSubjectPosition")._meta.db_table
    quote = schema_editor.quote_name
    schema_editor.execute(f"CREATE TABLE {quote(table + '_archive_v1')} AS TABLE {quote(table)}")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0070_modifier_support")]
    operations = [
        migrations.CreateModel(name="WikiSubjectPosition", fields=[
            ("created_at", models.DateTimeField(db_default=Now())),
            ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ("point", models.UUIDField()),
            ("tick", models.PositiveBigIntegerField()),
            ("source_edit", models.PositiveBigIntegerField()),
            ("evidence", models.JSONField()),
            ("layout", models.ForeignKey(on_delete=models.RESTRICT, to="worlds.wikilayout")),
            ("occurrence", models.ForeignKey(null=True, on_delete=models.RESTRICT, to="worlds.wikievent")),
            ("source", models.ForeignKey(on_delete=models.RESTRICT, related_name="sourced_positions", to="worlds.wikientry")),
            ("subject", models.ForeignKey(on_delete=models.RESTRICT, related_name="waypoint_positions", to="worlds.wikientry")),
        ], options={"constraints": [models.UniqueConstraint(fields=("subject", "tick", "source_edit"), name="wiki_position_revision")]}),
        migrations.RunPython(restore, archive),
    ]
