import django.db.models.deletion
import uuid
from django.db import migrations, models
from django.db.models.functions import Now


class Migration(migrations.Migration):
    dependencies = [("worlds", "0036_wiki_grant_evaluations")]

    operations = [
        migrations.CreateModel(
            name="WikiQuestAward",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("from_tick", models.PositiveBigIntegerField()),
                ("until_tick", models.PositiveBigIntegerField(null=True)),
                ("ability", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                              related_name="quest_awards", to="worlds.wikientry")),
                ("holder", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                              related_name="received_quest_awards", to="worlds.wikientry")),
                ("issuer", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                              related_name="issued_quest_awards", to="worlds.wikientry")),
                ("source", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                              related_name="supported_quest_awards", to="worlds.wikientry")),
            ],
            options={
                "indexes": [models.Index(fields=["ability", "holder", "issuer", "from_tick"], name="wiki_award_acquisition")],
                "constraints": [models.CheckConstraint(
                    condition=models.Q(until_tick__isnull=True) | models.Q(until_tick__gt=models.F("from_tick")),
                    name="wiki_quest_award_interval",
                )],
            },
        ),
    ]
