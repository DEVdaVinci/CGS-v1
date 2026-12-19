import django.db.models.deletion
import uuid
from django.db import migrations, models
from django.db.models.functions import Now


class Migration(migrations.Migration):
    dependencies = [("worlds", "0038_wiki_ability_assignments")]

    operations = [
        migrations.CreateModel(
            name="WikiRetentionEvaluation",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("source_edit", models.PositiveBigIntegerField()),
                ("from_tick", models.PositiveBigIntegerField()),
                ("until_tick", models.PositiveBigIntegerField(null=True)),
                ("status", models.CharField(max_length=16)),
                ("rules", models.JSONField()),
                ("grant", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                            related_name="retention_evaluations", to="worlds.wikilearnedability")),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("grant", "source_edit", "from_tick"), name="wiki_unique_retention_interval"),
                models.CheckConstraint(condition=models.Q(until_tick__isnull=True) | models.Q(until_tick__gt=models.F("from_tick")),
                                       name="wiki_retention_interval"),
            ]},
        ),
    ]
