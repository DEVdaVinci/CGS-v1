import uuid
import django.db.models.deletion
from django.db import migrations, models
from django.db.models.functions import Now


class Migration(migrations.Migration):
    dependencies = [("worlds", "0039_wiki_retention_evaluations")]
    operations = [
        migrations.RenameField(model_name="wikirulefamily", old_name="ability", new_name="entry"),
        migrations.CreateModel(
            name="WikiRuleEvaluation",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("check_id", models.UUIDField(default=uuid.uuid4)),
                ("tick", models.PositiveBigIntegerField()),
                ("source_edit", models.PositiveBigIntegerField()),
                ("result", models.JSONField()),
                ("snapshots", models.JSONField(default=list)),
                ("dependencies", models.JSONField(default=list)),
                ("revision", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                               related_name="evaluations", to="worlds.wikirulerevision")),
                ("subject", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                                              related_name="rule_evaluations", to="worlds.wikientry")),
            ],
            options={"constraints": [models.UniqueConstraint(fields=("check_id", "source_edit"), name="wiki_unique_rule_evaluation")]},
        ),
    ]
