import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("authoring", "0010_decision_dependencies")]
    operations = [
        migrations.CreateModel(
            name="AuthoringBudget",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("limit_tokens", models.PositiveBigIntegerField()),
                ("next_reservation_tokens", models.PositiveBigIntegerField(default=0)),
                ("review_required", models.BooleanField(default=False)),
                ("approvals", models.JSONField(default=list)),
            ],
            options={"constraints": [models.CheckConstraint(condition=models.Q(limit_tokens__gt=0), name="authoring_budget_positive_limit")]},
        ),
        migrations.AddField(
            model_name="authoringrun", name="budget",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to="authoring.authoringbudget"),
        ),
        migrations.CreateModel(
            name="AuthoringBudgetAttempt",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("generation", models.UUIDField()),
                ("reservation_tokens", models.PositiveBigIntegerField()),
                ("output_limit_tokens", models.PositiveIntegerField()),
                ("charged_tokens", models.PositiveBigIntegerField(null=True)),
                ("state", models.CharField(default="reserved", max_length=12)),
                ("usage", models.JSONField(default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("budget", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="attempts", to="authoring.authoringbudget")),
                ("region", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="authoring.authoringregion")),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("region", "generation"), name="authoring_budget_attempt_generation"),
                models.CheckConstraint(condition=models.Q(state="reserved", charged_tokens__isnull=True) |
                    models.Q(state__in=("settled", "unknown"), charged_tokens__isnull=False), name="authoring_budget_attempt_state"),
                models.CheckConstraint(condition=models.Q(output_limit_tokens__gt=0, reservation_tokens__gte=models.F("output_limit_tokens")),
                                       name="authoring_budget_attempt_positive"),
            ]},
        ),
    ]
