from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("authoring", "0009_explicit_dependencies")]
    operations = [
        migrations.AddField(model_name="authoringdecision", name="dependencies", field=models.JSONField(null=True)),
        migrations.AddField(model_name="authoringdecision", name="explicit_dependencies", field=models.JSONField(null=True)),
        migrations.AddField(model_name="authoringdecision", name="group", field=models.CharField(max_length=100, null=True)),
    ]
