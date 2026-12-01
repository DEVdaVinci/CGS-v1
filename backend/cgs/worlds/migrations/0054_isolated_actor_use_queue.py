from django.db import migrations, models
from django.db.models.fields.json import KeyTextTransform


class Migration(migrations.Migration):
    dependencies = [("worlds", "0053_grant_assessment_knowledge")]
    operations = [
        migrations.RemoveIndex(model_name="wikirulework", name="wiki_save_queue_ready"),
        migrations.AddIndex(model_name="wikirulework", index=models.Index(fields=["available_at", "created_at"],
            condition=models.Q(kind__in=["save_validation", "index_rebuild", "preview_rule", "preview_response",
                "preview_repairs", "preview_actor", "preview_actor_use"], state__in=["pending", "running"]), name="wiki_save_queue_ready")),
        migrations.RemoveConstraint(model_name="wikirulework", name="wiki_preview_request_key"),
        migrations.AddConstraint(model_name="wikirulework", constraint=models.UniqueConstraint(
            models.F("wiki"), models.F("principal"), models.F("kind"), KeyTextTransform("preview_key", "payload"),
            condition=models.Q(kind__in=["preview_rule", "preview_response", "preview_repairs", "preview_actor", "preview_actor_use"]),
            name="wiki_preview_request_key")),
    ]
