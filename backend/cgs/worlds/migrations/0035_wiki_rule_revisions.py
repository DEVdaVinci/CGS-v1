import django.db.models.deletion
import uuid
from django.db import migrations, models
from django.db.models.functions import Now


class Migration(migrations.Migration):
    dependencies = [("worlds", "0034_wiki_claim_anchor_event")]

    operations = [
        migrations.CreateModel(
            name="WikiRuleFamily",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("ability", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                             related_name="rule_families", to="worlds.wikientry")),
            ],
        ),
        migrations.CreateModel(
            name="WikiRuleRevision",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("revision", models.PositiveBigIntegerField()),
                ("source_edit", models.PositiveBigIntegerField()),
                ("definition", models.JSONField()),
                ("family", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                             related_name="revisions", to="worlds.wikirulefamily")),
                ("supersedes", models.OneToOneField(null=True, on_delete=django.db.models.deletion.RESTRICT,
                                                  related_name="successor", to="worlds.wikirulerevision")),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("family", "revision"), name="wiki_unique_rule_revision"),
                ],
            },
        ),
    ]
