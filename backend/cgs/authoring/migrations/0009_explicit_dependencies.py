from django.db import migrations, models


def preserve_dependencies(apps, schema_editor):
    proposals = apps.get_model("authoring", "AuthoringProposal")
    for proposal in proposals.objects.iterator():
        # Older runs did not retain the distinction. Preserve their requirements.
        proposal.explicit_dependencies = proposal.dependencies
        proposal.save(update_fields=["explicit_dependencies"])


class Migration(migrations.Migration):
    dependencies = [("authoring", "0008_decision_history")]
    operations = [
        migrations.AddField(model_name="authoringproposal", name="explicit_dependencies", field=models.JSONField(default=list)),
        migrations.RunPython(preserve_dependencies, migrations.RunPython.noop),
    ]
