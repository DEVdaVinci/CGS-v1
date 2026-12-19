import django.db.models.deletion
import uuid
from django.db import migrations, models
from django.db.models.functions import Now


class Migration(migrations.Migration):
    dependencies = [("worlds", "0035_wiki_rule_revisions")]

    operations = [
        migrations.CreateModel(
            name="WikiGrantEvaluation",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("source_edit", models.PositiveBigIntegerField()),
                ("learned_at", models.PositiveBigIntegerField()),
                ("source", models.CharField(blank=True, max_length=500)),
                ("status", models.CharField(max_length=16)),
                ("rules", models.JSONField()),
                ("grant", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                            related_name="evaluations", to="worlds.wikilearnedability")),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("grant", "source_edit"), name="wiki_unique_grant_evaluation"),
            ]},
        ),
    ]
