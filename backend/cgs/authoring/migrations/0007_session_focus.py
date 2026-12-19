from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("authoring", "0006_source_lineage")]
    operations = [migrations.AddField(model_name="authoringsession", name="focus", field=models.JSONField(default=dict))]
