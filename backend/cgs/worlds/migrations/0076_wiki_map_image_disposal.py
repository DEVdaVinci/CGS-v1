from django.db import migrations, models
from django.db.models.functions import Now


def retain_disposal_work(apps, schema_editor):
    disposal = apps.get_model("worlds", "WikiMapImageDisposal")
    if disposal.objects.using(schema_editor.connection.alias).exists():
        raise RuntimeError("Drain pending Wiki map image disposal before downgrading schema 0076.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0075_operational_repair_application")]
    operations = [
        migrations.CreateModel(
            name="WikiMapImageDisposal",
            fields=[
                ("storage_key", models.CharField(max_length=100, primary_key=True, serialize=False)),
                ("available_at", models.DateTimeField(db_default=Now(), db_index=True)),
            ],
        ),
        migrations.RunPython(migrations.RunPython.noop, retain_disposal_work),
    ]
