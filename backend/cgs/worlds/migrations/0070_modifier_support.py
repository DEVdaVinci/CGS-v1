"""Keep support distinct from operands and preserve it across older rollbacks."""
from django.db import migrations, models
import django.db.models.deletion


def restore(apps, schema_editor):
    model = apps.get_model("worlds", "WikiModifierSupport")
    table = model._meta.db_table
    archive = table + "_archive_v1"
    if archive not in schema_editor.connection.introspection.table_names():
        return
    quote = schema_editor.quote_name
    columns = ", ".join(quote(field.column) for field in model._meta.local_fields)
    schema_editor.execute(f"INSERT INTO {quote(table)} ({columns}) SELECT {columns} FROM {quote(archive)}")
    schema_editor.execute(f"DROP TABLE {quote(archive)}")


def archive(apps, schema_editor):
    table = apps.get_model("worlds", "WikiModifierSupport")._meta.db_table
    quote = schema_editor.quote_name
    schema_editor.execute(f"CREATE TABLE {quote(table + '_archive_v1')} AS TABLE {quote(table)}")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0069_property_modifiers")]
    operations = [
        migrations.CreateModel(name="WikiModifierSupport", fields=[
            ("modifier", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True,
                related_name="support", serialize=False, to="worlds.wikipropertymodifier")),
            ("relationship", models.CharField(blank=True, max_length=16)),
            ("combination", models.CharField(max_length=16)),
            ("item", models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT,
                related_name="supported_modifiers", to="worlds.wikientry")),
            ("status", models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT,
                related_name="maintained_modifiers", to="worlds.wikientry")),
        ]),
        migrations.RunPython(restore, archive),
    ]
