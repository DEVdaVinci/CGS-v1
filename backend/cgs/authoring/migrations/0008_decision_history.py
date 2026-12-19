from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("authoring", "0007_session_focus")]
    operations = [
        migrations.CreateModel(
            name="AuthoringDecision",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("revision", models.PositiveBigIntegerField()),
                ("decision", models.CharField(max_length=12)),
                ("payload", models.JSONField()),
                ("evidence", models.JSONField(default=list)),
                ("reason", models.CharField(max_length=100, blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("proposal", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="decisions", to="authoring.authoringproposal")),
            ],
            options={"ordering": ["revision"], "constraints": [
                models.UniqueConstraint(fields=("proposal", "revision"), name="authoring_decision_revision")]},
        ),
    ]
