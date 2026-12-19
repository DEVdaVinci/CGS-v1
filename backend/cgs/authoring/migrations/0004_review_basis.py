from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("authoring", "0003_consent_generation")]
    operations = [
        migrations.AddField(model_name="authoringrun", name="review_workspace_revision",
                            field=models.PositiveBigIntegerField(null=True)),
        migrations.AddField(model_name="authoringproposal", name="before", field=models.JSONField(null=True)),
    ]
