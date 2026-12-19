import django.db.models.deletion
import uuid
from django.db import migrations, models
from django.db.models.functions import Now


class Migration(migrations.Migration):
    dependencies = [("worlds", "0037_wiki_quest_awards")]

    operations = [
        migrations.CreateModel(
            name="WikiAbilityAssignment",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("name", models.CharField(max_length=120)),
                ("tick", models.PositiveBigIntegerField()),
                ("required", models.BooleanField(default=False)),
                ("grant", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                            related_name="assignments", to="worlds.wikilearnedability")),
            ],
        ),
    ]
