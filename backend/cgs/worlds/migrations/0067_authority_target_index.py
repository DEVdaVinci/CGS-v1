from django.db import migrations, models
from django.db.models.fields.json import KeyTransform


class Migration(migrations.Migration):
    dependencies = [("worlds", "0066_response_temporal_proofs")]
    operations = [migrations.AddIndex(model_name="wikirulerevision", index=models.Index(
        KeyTransform("id", KeyTransform("ref", KeyTransform("value", KeyTransform("target",
            KeyTransform("bindings", KeyTransform("expression", "definition")))))),
        condition=models.Q(definition__registry="00000000-0000-4000-8000-000000000021", definition__purpose="instrument"),
        name="wiki_authority_target"))]
