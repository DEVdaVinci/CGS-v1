from django.db import migrations, models
from django.db.models.functions import Length


def require_compatible_review_reader(apps, schema_editor):
    review = apps.get_model("worlds", "WikiRuleAssociationReview")
    if review.objects.using(schema_editor.connection.alias).alias(
            reason_length=Length("rationale")).filter(reason_length__gt=1000).exists():
        raise RuntimeError("Saved review reasons exceed the older length limit. Keep schema 0074 or later.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0073_rule_applications")]
    operations = [
        migrations.AlterField("wikiruleassociationreview", "rationale", models.CharField(blank=True, max_length=2048)),
        migrations.RunPython(migrations.RunPython.noop, require_compatible_review_reader),
    ]
