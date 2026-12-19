"""Durable authoring sessions, analysis, reviewed changes and private project records."""

from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import Q


class AuthoringConnection(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    client_id = models.CharField(max_length=256, unique=True)
    subject = models.CharField(max_length=256)
    label = models.CharField(max_length=256)
    plan_enabled = models.BooleanField(default=False)
    enabled = models.BooleanField(default=False)
    generation = models.UUIDField(default=uuid4)
    spending_confirmed = models.BooleanField(default=False)
    catalog = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)


class AuthoringConsent(models.Model):
    """One expiring authorization attempt. The browser session is part of its scope."""

    state_digest = models.CharField(max_length=64, primary_key=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    connection = models.ForeignKey(AuthoringConnection, null=True, on_delete=models.CASCADE)
    connection_generation = models.UUIDField(null=True)
    session_key = models.CharField(max_length=64)
    verifier = models.CharField(max_length=128)
    nonce = models.CharField(max_length=128)
    redirect_uri = models.CharField(max_length=256)
    expires_at = models.DateTimeField()


class AuthoringInstallation(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    host_id = models.UUIDField(default=uuid4, editable=False)


class AuthoringGrantEpoch(models.Model):
    world_id = models.UUIDField()
    principal_id = models.UUIDField()
    epoch = models.UUIDField(default=uuid4)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["world_id", "principal_id"], name="authoring_grant_scope")]


class AuthoringConnectionAction(models.Model):
    """Short-lived work for the isolated outbound worker."""
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    connection = models.ForeignKey(AuthoringConnection, null=True, on_delete=models.CASCADE)
    kind = models.CharField(max_length=16)
    payload = models.JSONField(default=dict)
    state = models.CharField(max_length=16, default="queued")
    generation = models.UUIDField(default=uuid4)
    error_code = models.CharField(max_length=80, blank=True)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)


class AuthoringWorkspace(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    world = models.ForeignKey("worlds.World", null=True, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "world"], condition=Q(world__isnull=False),
                                    name="authoring_world_workspace"),
            models.UniqueConstraint(fields=["owner"], condition=Q(world__isnull=True),
                                    name="authoring_personal_workspace"),
        ]


class AuthoringSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    workspace = models.ForeignKey(AuthoringWorkspace, related_name="sessions", on_delete=models.PROTECT)
    title = models.CharField(max_length=150)
    revision = models.PositiveBigIntegerField(default=0)
    focus = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class AuthoringSource(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    session = models.ForeignKey(AuthoringSession, related_name="sources", on_delete=models.PROTECT)
    class Kind(models.TextChoices):
        TRANSCRIPT = "transcript"
        WRITING = "writing"
        CONTEXT = "context"
        CLARIFICATION = "clarification"

    kind = models.CharField(max_length=16, choices=Kind)
    label = models.CharField(max_length=150)
    text = models.TextField()
    digest = models.CharField(max_length=64)
    ordinal = models.PositiveIntegerField()
    parent = models.ForeignKey("self", null=True, on_delete=models.PROTECT)
    lineage_kind = models.CharField(max_length=12, default="independent")
    original_bytes = models.BinaryField(null=True)
    original_digest = models.CharField(max_length=64, blank=True)
    start_ms = models.PositiveBigIntegerField(null=True)
    end_ms = models.PositiveBigIntegerField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["ordinal"]
        constraints = [
            models.UniqueConstraint(fields=["session", "ordinal"], name="authoring_source_order"),
            models.CheckConstraint(condition=Q(start_ms__isnull=True) | Q(end_ms__isnull=True) |
                                   Q(end_ms__gte=models.F("start_ms")), name="authoring_source_interval"),
        ]


class AuthoringBudget(models.Model):
    """An explicitly approved cumulative inference ceiling shared by recovery runs."""

    limit_tokens = models.PositiveBigIntegerField()
    next_reservation_tokens = models.PositiveBigIntegerField(default=0)
    review_required = models.BooleanField(default=False)
    approvals = models.JSONField(default=list)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(limit_tokens__gt=0), name="authoring_budget_positive_limit")]


class AuthoringRun(models.Model):
    class State(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        PAUSED = "paused"
        FAILED = "failed"
        COMPLETE = "complete"
        CANCELLED = "cancelled"
        SUPERSEDED = "superseded"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    session = models.ForeignKey(AuthoringSession, related_name="runs", on_delete=models.PROTECT)
    connection = models.ForeignKey(AuthoringConnection, on_delete=models.PROTECT)
    connection_generation = models.UUIDField()
    budget = models.ForeignKey(AuthoringBudget, null=True, on_delete=models.PROTECT)
    model = models.CharField(max_length=150)
    method = models.CharField(max_length=20, default="selective")
    source_revision = models.PositiveBigIntegerField()
    workspace_revision = models.PositiveBigIntegerField()
    review_workspace_revision = models.PositiveBigIntegerField(null=True)
    wiki_revision = models.PositiveBigIntegerField(null=True)
    authority = models.JSONField(default=dict)
    source_ids = models.JSONField(default=list)
    context = models.JSONField(default=dict)
    state = models.CharField(max_length=12, choices=State, default=State.QUEUED)
    generation = models.UUIDField(default=uuid4)
    lease_until = models.DateTimeField(null=True)
    error_code = models.CharField(max_length=80, blank=True)
    report = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["state", "lease_until", "created_at"], name="authoring_run_queue")]


class AuthoringRegion(models.Model):
    run = models.ForeignKey(AuthoringRun, related_name="regions", on_delete=models.PROTECT)
    ordinal = models.PositiveIntegerField()
    source = models.ForeignKey(AuthoringSource, null=True, on_delete=models.PROTECT)
    start = models.PositiveIntegerField(default=0)
    end = models.PositiveIntegerField(default=0)
    stage = models.CharField(max_length=24)
    result = models.JSONField(null=True)
    usage = models.JSONField(default=dict)
    attempts = models.PositiveIntegerField(default=0)
    completed_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["ordinal"]
        constraints = [
            models.UniqueConstraint(fields=["run", "ordinal"], name="authoring_run_region"),
            models.CheckConstraint(condition=Q(end__gte=models.F("start")), name="authoring_region_bounds"),
        ]


class AuthoringBudgetAttempt(models.Model):
    """Durable admission receipt, independent of region success or run cancellation."""

    budget = models.ForeignKey(AuthoringBudget, related_name="attempts", on_delete=models.PROTECT)
    region = models.ForeignKey(AuthoringRegion, on_delete=models.PROTECT)
    generation = models.UUIDField()
    reservation_tokens = models.PositiveBigIntegerField()
    output_limit_tokens = models.PositiveIntegerField()
    charged_tokens = models.PositiveBigIntegerField(null=True)
    state = models.CharField(max_length=12, default="reserved")
    usage = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["region", "generation"], name="authoring_budget_attempt_generation"),
            models.CheckConstraint(condition=Q(state="reserved", charged_tokens__isnull=True) |
                Q(state__in=("settled", "unknown"), charged_tokens__isnull=False), name="authoring_budget_attempt_state"),
            models.CheckConstraint(condition=Q(output_limit_tokens__gt=0, reservation_tokens__gte=models.F("output_limit_tokens")),
                                   name="authoring_budget_attempt_positive"),
        ]


class AuthoringProposal(models.Model):
    """A durable proposed change to a stable record, linked to exact source ranges."""

    class Decision(models.TextChoices):
        PENDING = "pending"
        ACCEPT = "accept"
        REJECT = "reject"
        DEFER = "defer"
        OPEN = "open"
        SAVED = "saved"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    run = models.ForeignKey(AuthoringRun, related_name="proposals", on_delete=models.PROTECT)
    record_id = models.UUIDField(default=uuid4)
    kind = models.CharField(max_length=32)
    operation = models.CharField(max_length=12, default="create")
    payload = models.JSONField()
    original = models.JSONField()
    before = models.JSONField(null=True)
    canonical_id = models.UUIDField(null=True)
    canonical_kind = models.CharField(max_length=20, blank=True)
    evidence = models.JSONField(default=list)
    dependencies = models.JSONField(default=list)
    explicit_dependencies = models.JSONField(default=list)
    group = models.CharField(max_length=100, blank=True)
    expected_revision = models.PositiveBigIntegerField(null=True)
    decision = models.CharField(max_length=12, choices=Decision, default=Decision.PENDING)
    review_revision = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["run", "record_id"], name="authoring_run_target")]


class AuthoringDecision(models.Model):
    proposal = models.ForeignKey(AuthoringProposal, related_name="decisions", on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    decision = models.CharField(max_length=12)
    payload = models.JSONField()
    evidence = models.JSONField(default=list)
    dependencies = models.JSONField(null=True)
    explicit_dependencies = models.JSONField(null=True)
    group = models.CharField(max_length=100, null=True)
    reason = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["revision"]
        constraints = [models.UniqueConstraint(fields=["proposal", "revision"], name="authoring_decision_revision")]


class AuthoringRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    workspace = models.ForeignKey(AuthoringWorkspace, related_name="records", on_delete=models.PROTECT)
    kind = models.CharField(max_length=32)
    revision = models.PositiveBigIntegerField(default=0)
    payload = models.JSONField()
    evidence = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    canonical_id = models.UUIDField(null=True)
    canonical_kind = models.CharField(max_length=20, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class AuthoringReceipt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    workspace = models.ForeignKey(AuthoringWorkspace, related_name="receipts", on_delete=models.PROTECT)
    key = models.UUIDField()
    digest = models.CharField(max_length=64)
    operation = models.CharField(max_length=24)
    result = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "key"], name="authoring_receipt_key")]


class AuthoringRevision(models.Model):
    record = models.ForeignKey(AuthoringRecord, related_name="history", on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    workspace_revision = models.PositiveBigIntegerField()
    payload = models.JSONField()
    evidence = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    proposal = models.ForeignKey(AuthoringProposal, null=True, on_delete=models.PROTECT)
    receipt = models.ForeignKey(AuthoringReceipt, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["revision"]
        constraints = [
            models.UniqueConstraint(fields=["record", "revision"], name="authoring_record_revision"),
        ]
