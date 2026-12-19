from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("authoring", "0002_authoring_grant_fence")]
    operations = [
        migrations.AddField(
            model_name="authoringconsent", name="connection_generation", field=models.UUIDField(null=True),
        ),
    ]
