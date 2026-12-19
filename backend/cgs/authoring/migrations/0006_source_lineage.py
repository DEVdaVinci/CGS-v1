from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("authoring", "0005_canonical_reference")]
    operations = [
        migrations.AddField(model_name="authoringsource", name="lineage_kind", field=models.CharField(max_length=12, default="independent")),
        migrations.AddField(model_name="authoringsource", name="original_bytes", field=models.BinaryField(null=True)),
        migrations.AddField(model_name="authoringsource", name="original_digest", field=models.CharField(max_length=64, blank=True)),
    ]
