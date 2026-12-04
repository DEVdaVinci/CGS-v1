"""Preserve authored modifier records independently of property readings."""
import uuid

import django.db.models.deletion
from django.db import migrations, models
from django.db.models.functions import Now


def restore_modifiers(apps, schema_editor):
    model = apps.get_model("worlds", "WikiPropertyModifier")
    table = model._meta.db_table
    archive = table + "_archive_v1"
    if archive not in schema_editor.connection.introspection.table_names():
        return
    quote = schema_editor.quote_name
    columns = ", ".join(quote(field.column) for field in model._meta.local_fields)
    schema_editor.execute(f"INSERT INTO {quote(table)} ({columns}) SELECT {columns} FROM {quote(archive)}")
    schema_editor.execute(f"DROP TABLE {quote(archive)}")


def archive_modifiers(apps, schema_editor):
    model = apps.get_model("worlds", "WikiPropertyModifier")
    table = model._meta.db_table
    archive = table + "_archive_v1"
    if archive in schema_editor.connection.introspection.table_names():
        raise RuntimeError("A property modifier archive already exists.")
    quote = schema_editor.quote_name
    schema_editor.execute(f"CREATE TABLE {quote(archive)} AS TABLE {quote(table)}")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0068_retention_repair_applications")]
    operations = [
        migrations.CreateModel(
            name="WikiPropertyModifier",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("source_edit", models.PositiveBigIntegerField()),
                ("operation", models.CharField(choices=[("add", "Add"), ("multiply", "Multiply"), ("replace", "Replace")], max_length=8)),
                ("operand", models.JSONField()),
                ("position", models.PositiveIntegerField()),
                ("from_tick", models.PositiveBigIntegerField()),
                ("until_tick", models.PositiveBigIntegerField(null=True)),
                ("author_only", models.BooleanField(default=False)),
                ("definition_revision", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, to="worlds.wikirulerevision")),
                ("property", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, related_name="modifier_records", to="worlds.wikientry")),
                ("source", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, related_name="property_modifier_citations", to="worlds.wikientry")),
                ("subject", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, related_name="property_modifiers", to="worlds.wikientry")),
                ("supersedes", models.OneToOneField(null=True, on_delete=django.db.models.deletion.RESTRICT, related_name="successor", to="worlds.wikipropertymodifier")),
            ],
            options={
                "indexes": [models.Index(fields=["subject", "property", "from_tick"], name="wiki_property_modifier_slot")],
                "constraints": [models.CheckConstraint(condition=models.Q(until_tick__isnull=True) | models.Q(until_tick__gt=models.F("from_tick")),
                    name="wiki_property_modifier_interval")],
            },
        ),
        migrations.RunPython(restore_modifiers, archive_modifiers),
    ]
