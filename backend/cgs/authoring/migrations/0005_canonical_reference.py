from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("authoring", "0004_review_basis")]
    operations = [
        migrations.AddField(model_name="authoringproposal", name="canonical_id", field=models.UUIDField(null=True)),
        migrations.AddField(model_name="authoringproposal", name="canonical_kind", field=models.CharField(max_length=20, blank=True)),
    ]
