from uuid import uuid4

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import models
from django.db.models import F, Q, OuterRef, Subquery
from django.db.models.functions import Now
from django.contrib.postgres.functions import RandomUUID
from django.db.models.fields.json import KeyTextTransform, KeyTransform


class CreatedRecord(models.Model):
    created_at = models.DateTimeField(db_default=Now())

    def __init__(self, *args, **kwargs):
        from .wiki_candidate_ids import candidate_defaults
        super().__init__(*args, **candidate_defaults(type(self), args, kwargs))

    class Meta:
        abstract = True


class PublicationManager(models.Manager):
    def get_queryset(self):
        from .wiki_publication_scope import published_rows
        return super().get_queryset().filter(published_rows(self.model))


class CurrentContextManager(PublicationManager):
    def get_queryset(self):
        from .wiki_publication_scope import published_rows
        latest = self.model.all_objects.filter(published_rows(self.model), wiki_id=OuterRef("wiki_id"),
            consumer=OuterRef("consumer"), identity=OuterRef("identity")).order_by(
                "-source_edit", "-index_generation", F("publication_id").asc(nulls_first=True), "pk").values("pk")[:1]
        return super().get_queryset().filter(pk=Subquery(latest))


class CurrentDependencyManager(models.Manager):
    def get_queryset(self):
        context = self.model._meta.apps.get_model("worlds", "WikiAnalysisContext")
        return super().get_queryset().filter(context_id__in=context.objects.values("pk"))


class PublicationModel(models.Model):
    publication = models.ForeignKey("WikiRuleWork", null=True, on_delete=models.RESTRICT, related_name="+")
    objects = PublicationManager()
    all_objects = models.Manager()

    class Meta:
        abstract = True
        base_manager_name = "all_objects"


class PublishedRecord(CreatedRecord, PublicationModel):
    def save(self, *args, force_insert=False, **kwargs):
        from .wiki_publication_scope import prepare_parent_save
        force_insert = prepare_parent_save(self, force_insert)
        return super().save(*args, force_insert=force_insert, **kwargs)

    class Meta:
        abstract = True


def generation_constraints(fields, name):
    return [models.UniqueConstraint(fields=fields, condition=Q(publication__isnull=True), name=name),
        models.UniqueConstraint(fields=[*fields, "publication"], condition=Q(publication__isnull=False), name=name + "_private")]


class World(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    title = models.CharField(max_length=100)
    title_revision = models.PositiveBigIntegerField(db_default=0)
    auth_epoch = models.PositiveBigIntegerField(db_default=0)
    published_seq = models.PositiveBigIntegerField(db_default=0)

    class Meta:
        db_table = "world"


class WorldAccess(CreatedRecord):
    class Role(models.TextChoices):
        OWNER = "owner"
        EDITOR = "editor"
        READER = "reader"
        PLAYER = "player"

    pk = models.CompositePrimaryKey("world_id", "account_id")
    world = models.ForeignKey(World, on_delete=models.RESTRICT, db_index=False)
    account = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT, db_index=False)
    role = models.CharField(max_length=12, choices=Role)
    capabilities = models.JSONField()
    enabled = models.BooleanField()
    wiki_write_epoch = models.UUIDField(db_default=RandomUUID(), editable=False)

    class Meta:
        db_table = "world_access"
        indexes = [models.Index(fields=["account", "enabled", "world"], name="world_access_by_account")]
        constraints = [
            models.CheckConstraint(
                condition=Q(role__in=["owner", "editor", "reader", "player"]),
                name="world_access_valid_role",
            ),
            models.UniqueConstraint(fields=["world"], condition=Q(role="owner"), name="one_world_owner_grant"),
        ]


class WorldDraft(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    world = models.OneToOneField(World, on_delete=models.RESTRICT, related_name="draft")
    head_revision = models.PositiveBigIntegerField(db_default=0)
    active_policy_version = models.PositiveBigIntegerField(db_default=1)

    class Meta:
        db_table = "world_draft"
        constraints = [
            models.UniqueConstraint(fields=["world", "id"], name="world_draft_scope"),
            models.CheckConstraint(condition=Q(active_policy_version__gte=1), name="draft_policy_pin_positive"),
        ]


class DraftRevision(CreatedRecord):
    pk = models.CompositePrimaryKey("draft_id", "revision")
    draft = models.ForeignKey(WorldDraft, on_delete=models.RESTRICT, db_constraint=False, db_index=False)
    world_id = models.UUIDField()
    revision = models.PositiveBigIntegerField()
    previous_revision = models.PositiveBigIntegerField(null=True)
    policy_version = models.PositiveBigIntegerField(db_default=1)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    document = models.JSONField()
    digest = models.CharField(max_length=64)
    provenance = models.JSONField()

    class Meta:
        db_table = "draft_revision"
        constraints = [
            models.UniqueConstraint(fields=["world_id", "draft", "revision"], name="draft_revision_scope"),
            models.CheckConstraint(
                condition=Q(revision=0, previous_revision__isnull=True)
                | Q(
                    revision__gt=0,
                    previous_revision__isnull=False,
                    previous_revision=F("revision") - 1,
                ),
                name="draft_revision_previous",
            ),
        ]


class DraftPolicy(CreatedRecord):
    pk = models.CompositePrimaryKey("draft_id", "version")
    draft = models.ForeignKey(WorldDraft, on_delete=models.RESTRICT, db_constraint=False, db_index=False)
    world_id = models.UUIDField()
    version = models.PositiveBigIntegerField()
    policy = models.JSONField()
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)

    class Meta:
        db_table = "draft_policy"
        constraints = [
            models.CheckConstraint(condition=Q(version__gte=1), name="draft_policy_version_positive")
        ]


class MutationReceipt(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    principal = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    operation = models.CharField(max_length=40)
    scope_key = models.CharField(max_length=128)
    request_key = models.UUIDField()
    input_digest = models.CharField(max_length=64)
    response_status = models.PositiveIntegerField()
    result = models.JSONField()
    draft_response = models.JSONField(null=True)
    world = models.ForeignKey(World, on_delete=models.RESTRICT, null=True, db_index=False)

    class Meta:
        db_table = "mutation_receipt"
        indexes = [models.Index(fields=["world", "created_at"], name="receipt_by_world_created")]
        constraints = [
            models.UniqueConstraint(
                fields=["principal", "operation", "scope_key", "request_key"],
                name="unique_scoped_mutation_request",
            )
        ]


class EntityKey(CreatedRecord):
    id = models.UUIDField(primary_key=True, editable=False)
    world = models.ForeignKey(World, on_delete=models.RESTRICT, db_index=False)
    draft = models.ForeignKey(WorldDraft, on_delete=models.RESTRICT, db_constraint=False, db_index=False)
    kind = models.CharField(max_length=16)
    first_revision = models.PositiveBigIntegerField()

    class Meta:
        db_table = "entity_key"
        constraints = [
            models.UniqueConstraint(fields=["world", "id"], name="entity_key_world_scope"),
            models.CheckConstraint(
                condition=Q(kind__in=["place", "actor", "item", "role"]),
                name="entity_key_valid_kind",
            ),
        ]


class DraftLinkKey(CreatedRecord):
    pk = models.CompositePrimaryKey("draft_id", "link_id")
    draft = models.ForeignKey(WorldDraft, on_delete=models.RESTRICT, db_constraint=False, db_index=False)
    link_id = models.UUIDField()
    first_revision = models.PositiveBigIntegerField()

    class Meta:
        db_table = "draft_link_key"


class DraftRecordKey(models.Model):
    COLLECTIONS = ("facts", "rules")
    pk = models.CompositePrimaryKey("draft_id", "collection", "record_id")
    draft = models.ForeignKey(WorldDraft, on_delete=models.RESTRICT, db_index=False)
    collection = models.CharField(max_length=5)
    record_id = models.UUIDField()
    first_revision = models.PositiveBigIntegerField()
    ambiguous_history = models.BooleanField(default=False)

    class Meta:
        db_table = "draft_record_key"
        constraints = [models.CheckConstraint(condition=Q(collection__in=("facts", "rules")),
            name="draft_record_key_collection")]


class WikiWorld(models.Model):
    world = models.OneToOneField(World, primary_key=True, on_delete=models.RESTRICT)
    edit_counter = models.PositiveBigIntegerField(default=0)
    rule_policy = models.CharField(max_length=6, choices=(("flag", "Save and flag"), ("strict", "Block contradictions")), default="flag")
    analysis_index_version = models.PositiveSmallIntegerField(default=2)
    analysis_generation = models.PositiveBigIntegerField(default=0)
    days_per_year = models.PositiveIntegerField(null=True, blank=True)
    introduction = models.CharField(max_length=3000, blank=True, default="", db_default="")
    featured_entry_ids = models.JSONField(default=list, db_default=models.Value([], output_field=models.JSONField()), blank=True)
    cover_map = models.ForeignKey("WikiEntry", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")


class WikiEntry(PublishedRecord):
    class Kind(models.TextChoices):
        PERSON = "person", "Person"
        PLACE = "place", "Place"
        GROUP = "group", "Group"
        CLASS = "class", "Class"
        ABILITY = "ability", "Ability"
        PROPERTY = "property", "Property definition"
        STIMULUS = "stimulus", "Stimulus definition"
        RESPONSE = "response", "Shared response"
        ITEM = "item", "Item"
        SPECIES = "species", "Species"
        ORGANISM = "organism", "Organism"
        CULTURE = "culture", "Culture"
        ROLE = "role", "Role"
        RESOURCE = "resource", "Resource"
        BODY_PART = "body_part", "Body part"
        TRAIT = "trait", "Trait"
        GOAL = "goal", "Goal"
        IMAGE = "image", "Image"
        MODEL_3D = "model_3d", "3D model"
        TEXTURE = "texture", "Texture"
        ANIMATION = "animation", "Animation"
        MAP = "map", "Map"
        TERRITORY = "territory", "Territory"
        ERA = "era", "Era"
        SOURCE = "source", "Source"
        PROCESS = "process", "Mental process"
        SKILL = "skill", "Skill"
        MILESTONE = "milestone", "Goal milestone"
        REQUIREMENT = "requirement", "Requirement"
        METHOD = "method", "Method"
        STATUS_DEF = "status_def", "Status definition"
        CONTEXT = "context", "Capability context"
        RELATION_DEF = "relation_def", "Relationship type"
        RELATION = "relation", "Relationship"
        METHOD_STEP = "method_step", "Method step"
        BODY_FUNCTION = "body_fn", "Body function"
        RESOURCE_MOVEMENT = "resource_mv", "Resource movement"
        VALUE_DEFINITION = "value_def", "Value"
        PREFERENCE = "preference", "Preference"
        MOTIVATION = "motivation", "Motivation"
        BEHAVIOR = "behavior", "Behavior"
        RELATIONSHIP_TERM = "rel_term", "Term set"
        HEALTH_CASE = "health_case", "Health record"

    class CatalogType(models.TextChoices):
        VEHICLE = "vehicle", "Vehicle"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    wiki = models.ForeignKey(WikiWorld, on_delete=models.RESTRICT)
    kind = models.CharField(max_length=12, choices=Kind)
    name = models.CharField(max_length=100)
    overview = models.CharField(max_length=1500, blank=True, default="")
    article_sections = models.JSONField(default=list, db_default=models.Value([], output_field=models.JSONField()), blank=True)
    catalog_type = models.CharField(max_length=12, choices=CatalogType, blank=True, default="")
    variant_of = models.ForeignKey("self", on_delete=models.RESTRICT, null=True, blank=True, related_name="variants")
    author_only = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["wiki", "name", "id"], name="wiki_entry_directory")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(catalog_type="") | models.Q(kind="item", catalog_type="vehicle"),
                name="wiki_entry_catalog_type_matches_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(variant_of__isnull=True) | (
                    models.Q(kind__in=("person", "organism")) & ~models.Q(id=models.F("variant_of_id"))
                ),
                name="wiki_entry_actor_variant",
            ),
        ]


class WikiDiscovery(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    observer = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="discoveries")
    subject = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="discovered_by")
    learned_at = models.PositiveBigIntegerField()
    source = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["observer", "subject"], name="wiki_discovery_observer_subject"),
        ]


class WikiMapImage(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    wiki = models.ForeignKey(WikiWorld, on_delete=models.RESTRICT)
    entry = models.OneToOneField(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="base_map_image")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    request_key = models.UUIDField()
    storage_key = models.CharField(max_length=100)
    digest = models.CharField(max_length=64)
    content_type = models.CharField(max_length=12)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["wiki", "uploaded_by", "request_key"], name="wiki_map_upload_request_key",
            ),
        ]


class WikiMapImageDisposal(models.Model):
    """Cleanup intent that outlives an expired staging row."""

    storage_key = models.CharField(max_length=100, primary_key=True)
    available_at = models.DateTimeField(db_default=Now(), db_index=True)


class WikiMapPin(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    map_entry = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="map_pins")
    place = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="map_place_pins")
    label = models.CharField(max_length=100)
    x = models.FloatField()
    y = models.FloatField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(x__gte=0, x__lte=1, y__gte=0, y__lte=1), name="wiki_map_pin_image_bounds",
            ),
        ]


class WikiLayout(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    place = models.OneToOneField(WikiEntry, on_delete=models.RESTRICT, related_name="wiki_layout")


class WikiLayoutFrame(CreatedRecord):
    layout = models.ForeignKey(WikiLayout, on_delete=models.RESTRICT, related_name="frames")
    from_tick = models.PositiveBigIntegerField()
    name = models.CharField(max_length=100)
    left_cm = models.BigIntegerField()
    top_cm = models.BigIntegerField()
    width_cm = models.PositiveBigIntegerField()
    height_cm = models.PositiveBigIntegerField()
    points = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["layout", "from_tick"], name="wiki_layout_unique_time"),
            models.CheckConstraint(condition=Q(width_cm__gt=0, height_cm__gt=0), name="wiki_layout_positive_bounds"),
        ]


class WikiConnection(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    from_layout = models.ForeignKey(WikiLayout, on_delete=models.RESTRICT, related_name="outgoing_connections")
    from_point = models.UUIDField()
    to_layout = models.ForeignKey(WikiLayout, on_delete=models.RESTRICT, related_name="incoming_connections")
    to_point = models.UUIDField()
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=500, blank=True)
    source = models.CharField(max_length=500, blank=True)
    bidirectional = models.BooleanField(default=True)
    length_cm = models.PositiveBigIntegerField(null=True)
    from_tick = models.PositiveBigIntegerField()
    until_tick = models.PositiveBigIntegerField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(until_tick__isnull=True) | Q(until_tick__gt=F("from_tick")),
                name="wiki_connection_interval",
            ),
        ]


class WikiSubjectPosition(CreatedRecord):
    """A dated point observation. The measured geometry can subsequently change."""
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    subject = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="waypoint_positions")
    layout = models.ForeignKey(WikiLayout, on_delete=models.RESTRICT)
    point = models.UUIDField()
    tick = models.PositiveBigIntegerField()
    source_edit = models.PositiveBigIntegerField()
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="sourced_positions")
    occurrence = models.ForeignKey("WikiEvent", null=True, on_delete=models.RESTRICT)
    evidence = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["subject", "tick", "source_edit"], name="wiki_position_revision")]


class WikiEvent(PublishedRecord):
    class Kind(models.TextChoices):
        OCCURRENCE = "occurrence", "Occurrence"
        GROUP = "group", "Event group"
        ACTION = "action", "Recorded action"

    class Precision(models.TextChoices):
        EXACT = "exact", "Exact"
        BOUNDED = "bounded", "Approximate range"
        UNKNOWN = "unknown", "Unknown"

    class Significance(models.TextChoices):
        MAJOR = "major", "Major"
        MINOR = "minor", "Minor"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    wiki = models.ForeignKey(WikiWorld, on_delete=models.RESTRICT)
    name = models.CharField(max_length=120)
    tick = models.PositiveBigIntegerField(null=True)
    significance = models.CharField(max_length=5, choices=Significance, blank=True, default="")
    node_kind = models.CharField(max_length=12, choices=Kind, default=Kind.OCCURRENCE)
    date_precision = models.CharField(max_length=7, choices=Precision, default=Precision.EXACT, db_default="exact")
    requires_exact_date = models.BooleanField(default=False, db_default=False)
    parent = models.ForeignKey("self", on_delete=models.RESTRICT, null=True, related_name="children")
    sort_order = models.PositiveBigIntegerField(default=0)
    start_tick = models.PositiveBigIntegerField(null=True)
    end_tick = models.PositiveBigIntegerField(null=True)
    cross_references = models.ManyToManyField("self", symmetrical=False, related_name="mentioned_by", blank=True)
    source = models.CharField(max_length=500, blank=True)
    citation = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="+")
    description = models.CharField(max_length=1500, blank=True, default="")
    summary = models.CharField(max_length=500, blank=True, default="")
    method = models.CharField(max_length=1500, blank=True, default="")
    cause_events = models.ManyToManyField("self", symmetrical=False, related_name="caused_events", blank=True)
    cause_assertions = models.ManyToManyField("WikiAssertion", related_name="events_caused", blank=True)
    ability = models.ForeignKey(
        WikiEntry, null=True, on_delete=models.RESTRICT, related_name="wiki_uses",
    )
    performed_by = models.ForeignKey(
        WikiEntry, null=True, on_delete=models.RESTRICT, related_name="wiki_performed_events",
    )

    class Meta:
        indexes = [
            models.Index(fields=["wiki", "tick", "id"], name="wiki_event_timeline"),
            models.Index(fields=["wiki", "parent", "sort_order", "id"], name="wiki_event_outline"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(Q(ability__isnull=True, performed_by__isnull=True)
                           | Q(ability__isnull=False, performed_by__isnull=False)),
                name="wiki_event_ability_actor_pair",
            ),
            models.CheckConstraint(
                condition=(
                    Q(node_kind="group", date_precision="exact", tick__isnull=True, ability__isnull=True)
                    | (~Q(node_kind="group") & (
                        Q(date_precision="exact", tick__isnull=False)
                        | Q(date_precision="bounded", tick__isnull=True, start_tick__isnull=False, end_tick__isnull=False)
                        | Q(date_precision="unknown", tick__isnull=True, start_tick__isnull=True, end_tick__isnull=True)
                    ))
                ),
                name="wiki_event_kind_clock",
            ),
            models.CheckConstraint(condition=~Q(id=F("parent")), name="wiki_event_no_self_parent"),
            models.CheckConstraint(condition=Q(significance__in=("", "major", "minor")), name="wiki_event_significance"),
        ]


class WikiEventLink(models.Model):
    class Role(models.TextChoices):
        PARTICIPANT = "participant", "Participant"
        PERFORMER = "performer", "Performer"
        TARGET = "target", "Target"
        PLACE = "place", "Place"
        ITEM = "item", "Item"
        PURPOSE = "purpose", "Purpose"
        BACKSTORY = "backstory", "Backstory"
        ERA = "era", "Era"
        FULFILLMENT = "fulfillment", "Fulfillment evidence"
        BEHAVIOR = "behavior", "Recorded behavior"

    event = models.ForeignKey(WikiEvent, on_delete=models.CASCADE, related_name="links")
    entry = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="wiki_event_links")
    role = models.CharField(max_length=12, choices=Role)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["event", "entry", "role"], name="wiki_event_unique_link"),
        ]


class WikiEventReport(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    event = models.ForeignKey(WikiEvent, on_delete=models.RESTRICT, related_name="character_reports")
    observer = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="event_reports")
    title = models.CharField(max_length=120)
    account = models.CharField(max_length=1500, blank=True)
    source = models.CharField(max_length=500, blank=True)
    learned_at = models.PositiveBigIntegerField()
    reported_tick = models.PositiveBigIntegerField(null=True)
    earliest_tick = models.PositiveBigIntegerField(null=True)
    latest_tick = models.PositiveBigIntegerField(null=True)
    author_only = models.BooleanField(default=False)
    known_entries = models.ManyToManyField(WikiEntry, related_name="event_report_mentions", blank=True)

    class Meta:
        indexes = [models.Index(fields=["observer", "learned_at"], name="wiki_event_report_knowledge")]
        constraints = [
            models.CheckConstraint(condition=(
                Q(earliest_tick__isnull=True, latest_tick__isnull=True)
                | Q(reported_tick__isnull=True, earliest_tick__isnull=False, latest_tick__isnull=False,
                    latest_tick__gte=F("earliest_tick"))
            ), name="wiki_event_report_dates"),
        ]


class WikiLearnedAbility(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    character = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="wiki_learned_abilities")
    ability = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="wiki_learners")
    learned_at = models.PositiveBigIntegerField()
    ended_at = models.PositiveBigIntegerField(null=True)
    source = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        constraints = generation_constraints(["character", "ability"], "wiki_unique_learned_ability")


class WikiRuleFamily(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    entry = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="rule_families")


class WikiRuleRevision(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    family = models.ForeignKey(WikiRuleFamily, on_delete=models.RESTRICT, related_name="revisions")
    revision = models.PositiveBigIntegerField()
    source_edit = models.PositiveBigIntegerField()
    supersedes = models.ForeignKey("self", null=True, on_delete=models.RESTRICT, related_name="successors")
    definition = models.JSONField()

    class Meta:
        constraints = generation_constraints(["family", "revision"], "wiki_unique_rule_revision") + generation_constraints(["supersedes"], "wiki_rule_successor")
        indexes = [models.Index(KeyTransform("id", KeyTransform("ref", KeyTransform("value", KeyTransform("target",
            KeyTransform("bindings", KeyTransform("expression", "definition")))))),
            condition=Q(definition__registry="00000000-0000-4000-8000-000000000021", definition__purpose="instrument"),
            name="wiki_authority_target")]

    @property
    def successor(self):
        return self.successors.get()


class WikiQuestAward(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    ability = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="quest_awards")
    holder = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="received_quest_awards")
    issuer = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="issued_quest_awards")
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="supported_quest_awards")
    from_tick = models.PositiveBigIntegerField()
    until_tick = models.PositiveBigIntegerField(null=True)

    class Meta:
        indexes = [models.Index(fields=["ability", "holder", "issuer", "from_tick"], name="wiki_award_acquisition")]
        constraints = [models.CheckConstraint(
            condition=Q(until_tick__isnull=True) | Q(until_tick__gt=F("from_tick")),
            name="wiki_quest_award_interval",
        )]


class WikiAbilityAssignment(CreatedRecord):
    """A planned use of an ability, separate from an occurred Wiki event."""

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    grant = models.ForeignKey(WikiLearnedAbility, on_delete=models.RESTRICT, related_name="assignments")
    name = models.CharField(max_length=120)
    tick = models.PositiveBigIntegerField()
    required = models.BooleanField(default=False)
    cancelled = models.BooleanField(default=False)


class WikiGrantTemporalProof(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    grant = models.ForeignKey(WikiLearnedAbility, on_delete=models.RESTRICT, related_name="temporal_proofs")
    phase = models.CharField(max_length=16)
    source_edit = models.PositiveBigIntegerField()
    profile = models.CharField(max_length=64)
    snapshot = models.JSONField()

    class Meta:
        base_manager_name = "all_objects"
        default_manager_name = "objects"
        indexes = [models.Index(fields=["grant", "-source_edit"], name="wiki_grant_temporal_history")]
        constraints = generation_constraints(["grant", "phase", "source_edit"], "wiki_unique_grant_phase_proof")


class WikiGrantEvaluation(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    grant = models.ForeignKey(WikiLearnedAbility, on_delete=models.RESTRICT, related_name="evaluations")
    source_edit = models.PositiveBigIntegerField()
    learned_at = models.PositiveBigIntegerField()
    source = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=16)
    rules = models.JSONField()
    temporal_proof = models.ForeignKey(WikiGrantTemporalProof, null=True, on_delete=models.RESTRICT, related_name="acquisition_evaluations")

    class Meta:
        indexes = [models.Index(fields=["grant", "-source_edit", "id"], name="wiki_grant_history")]
        constraints = generation_constraints(["grant", "source_edit"], "wiki_unique_grant_evaluation")


class WikiRepairApplication(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    base_evaluation = models.ForeignKey(WikiGrantEvaluation, on_delete=models.RESTRICT, related_name="repairs")
    successor_evaluation = models.ForeignKey(WikiGrantEvaluation, on_delete=models.RESTRICT, null=True, related_name="repair_sources")
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="repair_citations")
    receipt = models.OneToOneField(MutationReceipt, on_delete=models.RESTRICT, null=True)
    source_edit = models.PositiveBigIntegerField()
    edits = models.JSONField()
    before_state = models.JSONField()
    policy = models.CharField(max_length=6)


class WikiRetentionRepairApplication(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    base_evaluation = models.ForeignKey("WikiRetentionEvaluation", on_delete=models.RESTRICT, related_name="repairs")
    successor_evaluation = models.ForeignKey("WikiRetentionEvaluation", on_delete=models.RESTRICT, null=True, related_name="repair_sources")
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="retention_repair_citations")
    receipt = models.OneToOneField(MutationReceipt, on_delete=models.RESTRICT, null=True)
    source_edit = models.PositiveBigIntegerField()
    from_tick = models.PositiveBigIntegerField()
    until_tick = models.PositiveBigIntegerField(null=True)
    edits = models.JSONField()
    before_state = models.JSONField()
    policy = models.CharField(max_length=6)


class WikiAnalysisContext(PublicationModel):
    objects = CurrentContextManager()
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    wiki = models.ForeignKey(WikiWorld, on_delete=models.RESTRICT, related_name="analysis_contexts")
    consumer = models.CharField(max_length=16)
    identity = models.UUIDField()
    source_edit = models.PositiveBigIntegerField()
    index_generation = models.PositiveBigIntegerField(default=0)
    evaluation_id = models.UUIDField(null=True)
    fallback_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["wiki", "consumer", "identity", "source_edit", "publication"],
            nulls_distinct=False, name="wiki_analysis_generation")]
        indexes = [models.Index(fields=["wiki", "consumer", "identity", "-source_edit", "-index_generation"], name="wiki_analysis_current")]


class WikiAnalysisDependency(models.Model):
    objects = CurrentDependencyManager()
    all_objects = models.Manager()
    context = models.ForeignKey(WikiAnalysisContext, on_delete=models.CASCADE, related_name="dependencies")
    wiki = models.ForeignKey(WikiWorld, on_delete=models.RESTRICT)
    key = models.CharField(max_length=160)
    subject = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True)
    from_tick = models.PositiveBigIntegerField(default=0)
    until_tick = models.PositiveBigIntegerField(null=True)

    class Meta:
        indexes = [models.Index(fields=["wiki", "key", "subject", "from_tick"], name="wiki_analysis_reverse")]
        constraints = [models.CheckConstraint(condition=Q(until_tick__isnull=True) | Q(until_tick__gt=F("from_tick")),
            name="wiki_analysis_dependency_time")]


class WikiRuleWork(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    wiki = models.ForeignKey(WikiWorld, on_delete=models.RESTRICT, related_name="rule_work")
    principal = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    kind = models.CharField(max_length=24)
    source_edit = models.PositiveBigIntegerField()
    expected_edit = models.PositiveBigIntegerField()
    cursor = models.JSONField(default=dict)
    state = models.CharField(max_length=16, default="pending")
    lease_generation = models.PositiveBigIntegerField(default=0)
    lease_until = models.DateTimeField(null=True)
    original_receipt = models.OneToOneField("MutationReceipt", null=True, on_delete=models.RESTRICT, related_name="wiki_save_work")
    available_at = models.DateTimeField(db_default=Now())
    processed = models.PositiveBigIntegerField(default=0)
    fallback_count = models.PositiveBigIntegerField(default=0)
    payload = models.JSONField(default=dict)
    result = models.JSONField(default=dict)

    class Meta:
        indexes = [models.Index(fields=["wiki", "kind", "-source_edit"], name="wiki_rule_work_head"),
            models.Index(fields=["available_at", "created_at"], condition=Q(kind__in=["save_validation", "index_rebuild", "preview_rule", "preview_response", "preview_repairs", "preview_actor", "preview_actor_use", "preview_actor_response", "preview_repair_ranges"], state__in=["pending", "running"]),
                name="wiki_save_queue_ready")]
        constraints = [models.UniqueConstraint(fields=["wiki", "source_edit"],
            condition=Q(kind="save_validation", state="complete"), name="wiki_published_save_source"),
            models.UniqueConstraint(F("wiki"), F("principal"), F("kind"), KeyTextTransform("preview_key", "payload"),
                condition=Q(kind__in=["preview_rule", "preview_response", "preview_repairs", "preview_actor", "preview_actor_use", "preview_actor_response", "preview_repair_ranges"]), name="wiki_preview_request_key")]


class WikiRuleWorkChunk(models.Model):
    work = models.ForeignKey(WikiRuleWork, on_delete=models.RESTRICT, related_name="chunks")
    position = models.PositiveBigIntegerField()
    outputs = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["work", "position"], name="wiki_work_chunk_position")]


class WikiWorkProcessAttempt(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    work = models.ForeignKey(WikiRuleWork, on_delete=models.RESTRICT, related_name="process_attempts")
    receipt = models.ForeignKey("MutationReceipt", null=True, on_delete=models.RESTRICT, related_name="analysis_attempts")
    generation = models.PositiveBigIntegerField()
    source_edit = models.PositiveBigIntegerField()
    profile = models.JSONField()
    cursor_digest = models.CharField(max_length=64)
    cursor_digest_version = models.PositiveSmallIntegerField(default=1, db_default=1)
    pid = models.PositiveBigIntegerField(null=True)
    peak_memory_bytes = models.PositiveBigIntegerField(default=0)
    elapsed_seconds = models.FloatField(default=0)
    return_code = models.IntegerField(null=True)
    outcome = models.CharField(max_length=24, default="claimed")
    finished_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["work", "generation"], name="wiki_process_attempt_generation")]


class WikiPublicationBatch(CreatedRecord):
    work = models.ForeignKey(WikiRuleWork, on_delete=models.RESTRICT, related_name="publication_batches")
    position = models.PositiveBigIntegerField()
    cursor = models.JSONField()
    budget = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["work", "position"], name="wiki_publication_batch_position")]


class WikiEventRulePlan(models.Model):
    revision = models.OneToOneField(WikiRuleRevision, primary_key=True, on_delete=models.RESTRICT)
    wiki = models.ForeignKey(WikiWorld, on_delete=models.RESTRICT)
    rule_family = models.ForeignKey(WikiRuleFamily, on_delete=models.RESTRICT, related_name="event_plans")


class WikiEventRuleSelector(models.Model):
    plan = models.ForeignKey(WikiEventRulePlan, on_delete=models.CASCADE, related_name="selectors")
    entry = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT)
    role = models.CharField(max_length=16)

    class Meta:
        indexes = [models.Index(fields=["entry", "role", "plan"], name="wiki_event_rule_selector")]


class WikiEventRuleAssociation(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    event = models.ForeignKey(WikiEvent, on_delete=models.RESTRICT, related_name="rule_associations")
    family = models.ForeignKey(WikiRuleFamily, on_delete=models.RESTRICT)
    revision = models.ForeignKey(WikiRuleRevision, on_delete=models.RESTRICT)
    bindings = models.JSONField()
    inputs = models.JSONField(default=dict, db_default={})
    source_edit = models.PositiveBigIntegerField()
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["event", "family", "bindings"],
            condition=models.Q(active=True), name="wiki_active_rule_tuple")]


class WikiDiscoveryRun(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    event = models.ForeignKey(WikiEvent, on_delete=models.RESTRICT, related_name="discovery_runs")
    source_edit = models.PositiveBigIntegerField()
    last_edit = models.PositiveBigIntegerField()
    cursor = models.JSONField(default=dict)
    complete = models.BooleanField(default=False)
    checked = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["event", "-source_edit"], name="wiki_event_discovery_head")]


class WikiRuleCandidate(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    run = models.ForeignKey(WikiDiscoveryRun, on_delete=models.RESTRICT, related_name="candidates")
    scope_revision = models.ForeignKey(WikiRuleRevision, on_delete=models.RESTRICT, related_name="discovery_candidates")
    rule_revision = models.ForeignKey(WikiRuleRevision, on_delete=models.RESTRICT, related_name="event_candidates")
    action = models.CharField(max_length=16)
    bindings = models.JSONField()
    inputs = models.JSONField(default=dict, db_default={})
    before = models.JSONField()
    evidence = models.JSONField()
    fingerprint = models.CharField(max_length=64)

    class Meta:
        constraints = generation_constraints(["run", "fingerprint"], "wiki_discovery_candidate_key")


class WikiRuleAssociationReview(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    event = models.ForeignKey(WikiEvent, on_delete=models.RESTRICT, related_name="rule_reviews")
    candidate = models.ForeignKey(WikiRuleCandidate, on_delete=models.RESTRICT, null=True, related_name="reviews")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    decision = models.CharField(max_length=8)
    rationale = models.CharField(max_length=2048, blank=True)
    source_edit = models.PositiveBigIntegerField()
    before = models.JSONField()
    after = models.JSONField()
    receipt = models.OneToOneField(MutationReceipt, on_delete=models.RESTRICT, null=True)


class WikiPropertyValue(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    subject = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="property_values")
    property = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="values")
    definition_revision = models.ForeignKey(WikiRuleRevision, on_delete=models.RESTRICT)
    supersedes = models.OneToOneField("self", on_delete=models.RESTRICT, null=True, related_name="successor")
    source_edit = models.PositiveBigIntegerField()
    value = models.JSONField()
    from_tick = models.PositiveBigIntegerField()
    until_tick = models.PositiveBigIntegerField(null=True)
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="property_citations")
    author_only = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["subject", "property", "from_tick"], name="wiki_property_slot")]
        constraints = [models.CheckConstraint(condition=Q(until_tick__isnull=True) | Q(until_tick__gt=F("from_tick")),
                                              name="wiki_property_value_interval")]


class WikiPropertyModifier(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    subject = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="property_modifiers")
    property = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="modifier_records")
    definition_revision = models.ForeignKey(WikiRuleRevision, on_delete=models.RESTRICT)
    supersedes = models.OneToOneField("self", on_delete=models.RESTRICT, null=True, related_name="successor")
    source_edit = models.PositiveBigIntegerField()
    operation = models.CharField(max_length=8, choices=(("add", "Add"), ("multiply", "Multiply"), ("replace", "Replace")))
    operand = models.JSONField()
    position = models.PositiveIntegerField()
    from_tick = models.PositiveBigIntegerField()
    until_tick = models.PositiveBigIntegerField(null=True)
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="property_modifier_citations")
    author_only = models.BooleanField(default=False)
    is_current_revision = models.BooleanField(db_default=True, editable=False)

    class Meta:
        indexes = [
            models.Index(fields=["subject", "property", "from_tick"], name="wiki_property_modifier_slot"),
            models.Index(fields=["subject", "property", "from_tick", "position", "id"],
                         condition=Q(is_current_revision=True), name="wiki_property_modifier_current"),
        ]
        constraints = [models.CheckConstraint(condition=Q(until_tick__isnull=True) | Q(until_tick__gt=F("from_tick")),
                                              name="wiki_property_modifier_interval")]


class WikiModifierSupport(models.Model):
    modifier = models.OneToOneField(WikiPropertyModifier, primary_key=True, on_delete=models.CASCADE, related_name="support")
    item = models.ForeignKey(WikiEntry, null=True, on_delete=models.RESTRICT, related_name="supported_modifiers")
    relationship = models.CharField(max_length=16, blank=True)
    status = models.ForeignKey(WikiEntry, null=True, on_delete=models.RESTRICT, related_name="maintained_modifiers")
    combination = models.CharField(max_length=16)


class WikiResponseEvaluation(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    check_id = models.UUIDField(default=uuid4)
    emission = models.ForeignKey(WikiRuleRevision, on_delete=models.RESTRICT, related_name="response_evaluations")
    invocation_id = models.UUIDField()
    source_edit = models.PositiveBigIntegerField()
    tick = models.PositiveBigIntegerField()
    targets = models.JSONField()
    result = models.JSONField()

    class Meta:
        indexes = [models.Index(fields=["emission", "-source_edit", "id"], name="wiki_response_history"),
            # Pending GIN pages made fresh history reads scan unrelated bodies.
            GinIndex(OpClass(KeyTransform("receivers", "result"), name="jsonb_path_ops"), name="wiki_response_receivers", fastupdate=False)]
        constraints = generation_constraints(["check_id", "source_edit"], "wiki_unique_response_evaluation")


class WikiResponseTemporalProof(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    evaluation = models.ForeignKey(WikiResponseEvaluation, on_delete=models.RESTRICT, related_name="temporal_proofs")
    source_edit = models.PositiveBigIntegerField()
    profile = models.CharField(max_length=64)
    snapshot = models.JSONField()

    class Meta:
        base_manager_name = "all_objects"
        default_manager_name = "objects"
        indexes = [models.Index(fields=["evaluation", "-source_edit"], name="wiki_response_temporal_hist")]
        constraints = generation_constraints(["evaluation"], "wiki_unique_response_temporal_proof")


class WikiRuleEvaluation(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    check_id = models.UUIDField(default=uuid4)
    revision = models.ForeignKey(WikiRuleRevision, on_delete=models.RESTRICT, related_name="evaluations")
    subject = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="rule_evaluations")
    tick = models.PositiveBigIntegerField(null=True)
    occurrence = models.ForeignKey(WikiEvent, on_delete=models.RESTRICT, null=True, related_name="occurrence_checks")
    source_edit = models.PositiveBigIntegerField()
    result = models.JSONField()
    snapshots = models.JSONField(default=list)
    dependencies = models.JSONField(default=list)

    class Meta:
        indexes = [models.Index(fields=["check_id", "-source_edit", "id"], name="wiki_check_history")]
        constraints = [*generation_constraints(["check_id", "source_edit"], "wiki_unique_rule_evaluation"),
            models.CheckConstraint(condition=(Q(tick__isnull=False, occurrence__isnull=True)
                | Q(tick__isnull=True, occurrence__isnull=False)), name="wiki_check_one_position")]


class WikiOperationalRepairApplication(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    base_evaluation = models.ForeignKey(WikiRuleEvaluation, on_delete=models.RESTRICT, related_name="reviewed_repairs")
    successor_evaluation = models.ForeignKey(WikiRuleEvaluation, on_delete=models.RESTRICT, null=True, related_name="reviewed_repair_sources")
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="operational_repair_citations")
    receipt = models.OneToOneField(MutationReceipt, on_delete=models.RESTRICT, null=True)
    source_edit = models.PositiveBigIntegerField()
    evidence = models.JSONField()


class WikiRetentionEvaluation(PublishedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    grant = models.ForeignKey(WikiLearnedAbility, on_delete=models.RESTRICT, related_name="retention_evaluations")
    source_edit = models.PositiveBigIntegerField()
    from_tick = models.PositiveBigIntegerField()
    until_tick = models.PositiveBigIntegerField(null=True)
    status = models.CharField(max_length=16)
    rules = models.JSONField()
    temporal_proof = models.ForeignKey(WikiGrantTemporalProof, null=True, on_delete=models.RESTRICT, related_name="retention_evaluations")

    class Meta:
        indexes = [models.Index(fields=["grant", "-source_edit", "id"], name="wiki_retention_history")]
        constraints = [
            *generation_constraints(["grant", "source_edit", "from_tick"], "wiki_unique_retention_interval"),
            models.CheckConstraint(condition=Q(until_tick__isnull=True) | Q(until_tick__gt=F("from_tick")),
                                   name="wiki_retention_interval"),
        ]


class WikiAssertion(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    entry = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT)
    field = models.CharField(max_length=32)
    qualifier = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="+")
    value = models.JSONField()
    recorded_unit = models.CharField(max_length=500, null=True, blank=True)
    unit_source = models.ForeignKey("self", on_delete=models.RESTRICT, null=True, related_name="+")
    unit_version = models.ForeignKey("WikiUnitDeclarationRevision", on_delete=models.RESTRICT, null=True, related_name="+")
    unit_is_intrinsic = models.BooleanField(default=False, db_default=False)
    from_tick = models.PositiveBigIntegerField(null=True)
    until_tick = models.PositiveBigIntegerField(null=True)
    source = models.CharField(max_length=500, blank=True)
    citation = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="+")
    author_only = models.BooleanField(default=False)
    opened_by = models.ForeignKey(
        WikiEvent, on_delete=models.RESTRICT, null=True, related_name="opened_assertions",
    )
    closed_by = models.ForeignKey(
        WikiEvent, on_delete=models.RESTRICT, null=True, related_name="closed_assertions",
    )

    class Meta:
        indexes = [
            models.Index(fields=["entry", "field", "from_tick"], name="wiki_assertion_timeline"),
            models.Index(fields=["field", "value", "from_tick"], name="wiki_reverse_reference"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(from_tick__isnull=False) | Q(opened_by__isnull=False),
                                   name="wiki_assertion_start_basis"),
            models.CheckConstraint(
                condition=Q(until_tick__isnull=True) | Q(until_tick__gt=F("from_tick")),
                name="wiki_assertion_interval",
            ),
        ]


class WikiUnitDeclarationRevision(CreatedRecord):
    id = models.UUIDField(primary_key=True, editable=False)
    declaration = models.ForeignKey(WikiAssertion, on_delete=models.RESTRICT, related_name="unit_revisions")
    revision = models.PositiveIntegerField()
    source_edit = models.PositiveBigIntegerField(null=True)
    label = models.CharField(max_length=500)
    author_only = models.BooleanField()
    snapshot = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["declaration", "revision"], name="wiki_unit_declaration_revision"),
            models.CheckConstraint(condition=Q(revision__gt=0), name="wiki_unit_positive_revision"),
        ]


class WikiUnitConversionRevision(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    conversion_id = models.UUIDField(default=uuid4, editable=False)
    supersedes = models.OneToOneField("self", on_delete=models.RESTRICT, null=True, related_name="successor")
    from_unit = models.ForeignKey(WikiUnitDeclarationRevision, on_delete=models.RESTRICT, related_name="+")
    to_unit = models.ForeignKey(WikiUnitDeclarationRevision, on_delete=models.RESTRICT, related_name="+")
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="+")
    source_edit = models.PositiveBigIntegerField()
    effective = models.JSONField()
    context = models.JSONField(default=list)
    numerator = models.DecimalField(max_digits=50, decimal_places=0)
    denominator = models.DecimalField(max_digits=50, decimal_places=0)

    class Meta:
        indexes = [models.Index(fields=["from_unit", "to_unit", "-source_edit"], name="wiki_unit_conversion_pair")]
        constraints = [
            models.CheckConstraint(condition=Q(numerator__gt=0, denominator__gt=0), name="wiki_unit_positive_rate"),
            models.CheckConstraint(condition=~Q(from_unit=F("to_unit")), name="wiki_unit_conversion_distinct"),
        ]


class WikiClaim(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    entry = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT)
    anchor_event = models.ForeignKey(
        WikiEvent, on_delete=models.RESTRICT, null=True, related_name="anchored_claims",
    )
    speaker = models.ForeignKey(WikiEntry, null=True, on_delete=models.RESTRICT, related_name="wiki_testimony")
    field = models.CharField(max_length=32)
    qualifier = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="+")
    value = models.JSONField()
    recorded_unit = models.CharField(max_length=500, null=True, blank=True)
    unit_source = models.ForeignKey(WikiAssertion, on_delete=models.RESTRICT, null=True, related_name="+")
    unit_version = models.ForeignKey("WikiUnitDeclarationRevision", on_delete=models.RESTRICT, null=True, related_name="+")
    unit_is_intrinsic = models.BooleanField(default=False, db_default=False)
    tick = models.PositiveBigIntegerField(null=True)
    date_precision = models.CharField(max_length=7, choices=WikiEvent.Precision, default="exact", db_default="exact")
    start_tick = models.PositiveBigIntegerField(null=True)
    end_tick = models.PositiveBigIntegerField(null=True)
    source = models.CharField(max_length=500, blank=True)
    citation = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="+")
    additional_citations = models.ManyToManyField(WikiEntry, related_name="supported_claims", blank=True)
    author_only = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["entry", "tick"], name="wiki_claim_timeline")]
        constraints = [
            models.CheckConstraint(
                condition=Q(speaker__isnull=False) | Q(citation__isnull=False), name="wiki_claim_has_attribution",
            ),
            models.CheckConstraint(
                condition=(
                    Q(date_precision="exact", tick__isnull=False, start_tick__isnull=True, end_tick__isnull=True)
                    | Q(date_precision="bounded", tick__isnull=True, start_tick__isnull=False, end_tick__gt=F("start_tick"),
                        end_tick__isnull=False)
                    | Q(date_precision="unknown", tick__isnull=True, start_tick__isnull=True, end_tick__isnull=True)
                ),
                name="wiki_claim_date_precision",
            ),
        ]


class WikiObservation(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    observer = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="wiki_knowledge")
    assertion = models.ForeignKey(WikiAssertion, null=True, on_delete=models.RESTRICT)
    claim = models.ForeignKey(WikiClaim, null=True, on_delete=models.RESTRICT)
    value = models.JSONField()
    recorded_unit = models.CharField(max_length=500, null=True, blank=True)
    unit_source = models.ForeignKey(WikiAssertion, on_delete=models.RESTRICT, null=True, related_name="+")
    unit_version = models.ForeignKey("WikiUnitDeclarationRevision", on_delete=models.RESTRICT, null=True, related_name="+")
    unit_is_intrinsic = models.BooleanField(default=False, db_default=False)
    about_tick = models.PositiveBigIntegerField(null=True)
    learned_at = models.PositiveBigIntegerField()
    learning_note = models.CharField(max_length=500, blank=True, default="")
    learning_source = models.ForeignKey(WikiEntry, null=True, on_delete=models.RESTRICT, related_name="+")
    author_only = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["observer", "learned_at"], name="wiki_observation_timeline")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(assertion__isnull=False, claim__isnull=True)
                    | Q(assertion__isnull=True, claim__isnull=False)
                ),
                name="wiki_observation_one_source",
            ),
            models.CheckConstraint(
                condition=Q(learned_at__gte=F("about_tick")), name="wiki_observation_after_source",
            ),
        ]


class WikiSignalCapture(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    subject = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="signal_captures")
    sensor = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="sensor_readings")
    assertion = models.ForeignKey(WikiAssertion, null=True, on_delete=models.RESTRICT)
    claim = models.ForeignKey(WikiClaim, null=True, on_delete=models.RESTRICT)
    citation = models.ForeignKey(WikiEntry, null=True, on_delete=models.RESTRICT, related_name="+")
    unit_source = models.ForeignKey(WikiAssertion, null=True, on_delete=models.RESTRICT, related_name="+")
    unit_version = models.ForeignKey("WikiUnitDeclarationRevision", on_delete=models.RESTRICT, null=True, related_name="+")
    unit_is_intrinsic = models.BooleanField(default=False, db_default=False)
    about_tick = models.PositiveBigIntegerField()
    source_edit = models.PositiveBigIntegerField()
    snapshot = models.JSONField()

    class Meta:
        constraints = [models.CheckConstraint(condition=(
            Q(assertion__isnull=False, claim__isnull=True, citation__isnull=True)
            | Q(assertion__isnull=True, claim__isnull=False, citation__isnull=True)
            | Q(assertion__isnull=True, claim__isnull=True, citation__isnull=False)
        ), name="wiki_signal_one_source")]


class WikiSignalDelivery(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    capture = models.ForeignKey(WikiSignalCapture, on_delete=models.RESTRICT, related_name="deliveries")
    observer = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="signal_deliveries")
    link = models.ForeignKey(WikiAssertion, on_delete=models.RESTRICT)
    observation = models.OneToOneField(WikiObservation, null=True, on_delete=models.RESTRICT)
    learned_at = models.PositiveBigIntegerField()
    source_edit = models.PositiveBigIntegerField()
    evidence = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=("capture", "observer", "link", "learned_at"),
            name="wiki_unique_signal_delivery")]


class WikiArtifactObservation(CreatedRecord):
    """Explicit captured knowledge; canonical provenance stays separate from its projection."""
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    observer = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="artifact_knowledge")
    definition_revision = models.ForeignKey(WikiRuleRevision, null=True, on_delete=models.RESTRICT)
    quest_award = models.ForeignKey(WikiQuestAward, null=True, on_delete=models.RESTRICT)
    ability_grant = models.ForeignKey(WikiLearnedAbility, null=True, on_delete=models.RESTRICT)
    property_value = models.ForeignKey("WikiPropertyValue", null=True, on_delete=models.RESTRICT)
    temporal_evaluation = models.ForeignKey("WikiRuleEvaluation", null=True, on_delete=models.RESTRICT)
    unit_conversion_revision = models.ForeignKey(WikiUnitConversionRevision, null=True, on_delete=models.RESTRICT, related_name="+")
    format_version = models.PositiveSmallIntegerField(default=1, db_default=1)
    snapshot = models.JSONField()
    public_refs = models.JSONField(default=list)
    source_edit = models.PositiveBigIntegerField()
    learned_at = models.PositiveBigIntegerField()
    learning_source = models.ForeignKey(WikiEntry, null=True, on_delete=models.RESTRICT, related_name="+")
    learning_note = models.CharField(max_length=500, blank=True, default="")
    author_only = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["observer", "learned_at", "id"], name="wiki_artifact_knowledge")]
        constraints = [models.CheckConstraint(condition=(
            (Q(unit_conversion_revision__isnull=True) & ~Q(format_version__in=(7, 8)) & (
                Q(definition_revision__isnull=False, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)
                | Q(definition_revision__isnull=True, quest_award__isnull=False, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)
                | Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=False, property_value__isnull=True, temporal_evaluation__isnull=True)
                | Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=False, temporal_evaluation__isnull=True)
                | Q(definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=False)
            )) | Q(format_version=7, unit_conversion_revision__isnull=False,
                definition_revision__isnull=True, quest_award__isnull=True, ability_grant__isnull=True, property_value__isnull=True,
                temporal_evaluation__isnull=True) | Q(format_version=8, snapshot__kind="temporal_assessment",
                snapshot__profile="cgs.captured-temporal-state-lesson.v2", snapshot__has_key="_audit",
                snapshot___audit__has_keys=("work", "source_edit", "question", "disclosure_digest", "visibility_refs"),
                unit_conversion_revision__isnull=True, definition_revision__isnull=True, quest_award__isnull=True,
                ability_grant__isnull=True, property_value__isnull=True, temporal_evaluation__isnull=True)), name="wiki_artifact_one_source"),
            models.CheckConstraint(condition=Q(format_version__gte=1), name="wiki_artifact_format_positive")]


class WikiProposition(CreatedRecord):
    """A belief held by an actor or a desired state attached to a goal."""

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    holder = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="wiki_propositions")
    subject = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="wiki_propositions_about")
    qualifier = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="+")
    field = models.CharField(max_length=32)
    value = models.JSONField()
    recorded_unit = models.CharField(max_length=500, null=True, blank=True)
    unit_source = models.ForeignKey(WikiAssertion, on_delete=models.RESTRICT, null=True, related_name="+")
    unit_version = models.ForeignKey("WikiUnitDeclarationRevision", on_delete=models.RESTRICT, null=True, related_name="+")
    unit_is_intrinsic = models.BooleanField(default=False, db_default=False)
    about_tick = models.PositiveBigIntegerField(null=True)
    from_tick = models.PositiveBigIntegerField()
    until_tick = models.PositiveBigIntegerField(null=True)
    evidence = models.ForeignKey(WikiObservation, on_delete=models.RESTRICT, null=True)
    additional_evidence = models.ManyToManyField(WikiObservation, related_name="supported_beliefs", blank=True)
    confidence = models.DecimalField(max_digits=10, decimal_places=9, null=True)
    source = models.CharField(max_length=500, blank=True)
    author_only = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["holder", "from_tick"], name="wiki_proposition_timeline")]
        constraints = [
            models.CheckConstraint(
                condition=Q(until_tick__isnull=True) | Q(until_tick__gt=F("from_tick")),
                name="wiki_proposition_interval",
            ),
            models.CheckConstraint(
                condition=Q(confidence__isnull=True) | Q(confidence__gte=0, confidence__lte=1),
                name="wiki_belief_confidence_range",
            ),
        ]


class WikiCausalAccount(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    holder = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="causal_accounts")
    title = models.CharField(max_length=100)
    applicability = models.CharField(max_length=500, blank=True)
    citation = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, null=True, related_name="+")
    from_tick = models.PositiveBigIntegerField()
    until_tick = models.PositiveBigIntegerField(null=True)
    author_only = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["holder", "from_tick"], name="wiki_causal_account_timeline")]
        constraints = [
            models.CheckConstraint(
                condition=Q(until_tick__isnull=True) | Q(until_tick__gt=F("from_tick")),
                name="wiki_causal_account_interval",
            ),
        ]


class WikiCausalTerm(models.Model):
    class Phase(models.TextChoices):
        CAUSE = "cause", "Cause"
        INTERMEDIARY = "intermediary", "Intermediary"
        OUTCOME = "outcome", "Outcome"

    account = models.ForeignKey(WikiCausalAccount, on_delete=models.CASCADE, related_name="terms")
    belief = models.ForeignKey(WikiProposition, on_delete=models.RESTRICT, related_name="causal_uses")
    phase = models.CharField(max_length=12, choices=Phase)
    position = models.PositiveSmallIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["account", "position"], name="wiki_causal_term_position"),
            models.UniqueConstraint(fields=["account", "phase", "belief"], name="wiki_causal_term_once_per_phase"),
        ]


class WikiFinding(CreatedRecord):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    entry = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT)
    field = models.CharField(max_length=32)
    key = models.CharField(max_length=100, unique=True)
    code = models.CharField(max_length=32)
    record_ids = models.JSONField()
    details = models.JSONField(default=dict, db_default=models.Value({}, output_field=models.JSONField()), blank=True)
    from_tick = models.PositiveBigIntegerField(null=True)
    until_tick = models.PositiveBigIntegerField(null=True)
    resolved_at_edit = models.PositiveBigIntegerField(null=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(from_tick__isnull=False) | (
            Q(details__has_key="kind") & Q(details__kind="temporal_finding_scope") &
            Q(details__has_key="version") & Q(details__version=1)), name="wiki_finding_position")]
        indexes = [
            models.Index(
                fields=["entry", "field"], condition=Q(resolved_at_edit__isnull=True),
                name="wiki_open_findings",
            ),
        ]


class CanonicalEvidenceBasis(models.TextChoices):
    WORLD_AUTHORED = "world_authored_canon", "Explicit world-authored canonical account"


class WikiEventStep(CreatedRecord):
    """One immutable, named position in an occurrence's authored local order."""

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    event = models.ForeignKey(WikiEvent, on_delete=models.RESTRICT, related_name="ordered_steps")
    name = models.CharField(max_length=100)
    ordinal = models.PositiveSmallIntegerField()
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="canonical_event_steps")
    basis = models.CharField(max_length=24, choices=CanonicalEvidenceBasis)
    source_edit = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["event", "ordinal"], name="wiki_event_step_order"),
            models.CheckConstraint(condition=Q(ordinal__range=(1, 64)), name="wiki_event_step_ordinal"),
            models.CheckConstraint(condition=Q(basis="world_authored_canon"), name="wiki_event_step_basis"),
        ]


class WikiAssertionAnchor(CreatedRecord):
    """Sourced canonical assertion at an occurrence, with explicit persistence."""
    assertion = models.OneToOneField(WikiAssertion, primary_key=True, on_delete=models.RESTRICT, related_name="event_anchor")
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="canonical_anchors")
    step = models.ForeignKey(WikiEventStep, null=True, on_delete=models.RESTRICT, related_name="anchors")
    basis = models.CharField(max_length=24, choices=CanonicalEvidenceBasis)
    persistence = models.CharField(max_length=8, choices=(
        ("standing", "Standing until an explicit end"),
        ("instant", "At the recorded instant only"),
    ))
    source_edit = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(basis="world_authored_canon"), name="wiki_anchor_canonical_basis"),
            models.CheckConstraint(condition=Q(persistence__in=("standing", "instant")), name="wiki_anchor_persistence"),
        ]


class WikiAssertionEventBoundary(CreatedRecord):
    """Append a symbolic end without rewriting the declared numeric interval."""
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    assertion = models.ForeignKey(WikiAssertion, on_delete=models.RESTRICT, related_name="event_boundaries")
    event = models.ForeignKey(WikiEvent, on_delete=models.RESTRICT, related_name="assertion_boundaries")
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="canonical_boundaries")
    step = models.ForeignKey(WikiEventStep, null=True, on_delete=models.RESTRICT, related_name="boundaries")
    basis = models.CharField(max_length=24, choices=CanonicalEvidenceBasis)
    source_edit = models.PositiveBigIntegerField()
    active = models.BooleanField(default=True)
    supersedes = models.OneToOneField("self", null=True, on_delete=models.RESTRICT, related_name="successor")

    class Meta:
        indexes = [models.Index(fields=["assertion", "-source_edit", "id"], name="wiki_symbolic_end_history")]
        constraints = [
            models.CheckConstraint(condition=Q(basis="world_authored_canon"), name="wiki_boundary_canonical_basis"),
            models.UniqueConstraint(fields=["assertion", "source_edit"], name="wiki_boundary_source"),
            models.UniqueConstraint(fields=["assertion"], condition=Q(supersedes__isnull=True), name="wiki_boundary_root"),
        ]


class WikiAppliedTransitionEnd(CreatedRecord):
    """A W1 next-producer expiry, distinct from a declared actual end.

    The capture pins the original selection. Compatible readers revalidate the
    derived boundary against the current source without changing that capture.
    """
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    assertion = models.OneToOneField(WikiAssertion, on_delete=models.RESTRICT, related_name="applied_end")
    applied_event = models.ForeignKey(WikiEvent, on_delete=models.RESTRICT, related_name="derived_effect_ends")
    next_producer = models.ForeignKey(WikiAssertion, on_delete=models.RESTRICT, related_name="preceding_applied_effects")
    boundary_event = models.ForeignKey(WikiEvent, null=True, on_delete=models.RESTRICT, related_name="derived_predecessor_ends")
    source_edit = models.PositiveBigIntegerField()
    profile = models.CharField(max_length=64)
    capture = models.JSONField()


class WikiEventOrderEvidence(CreatedRecord):
    """An independently sourced strict order, separate from outline and cause."""
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    order_id = models.UUIDField(default=uuid4)
    wiki = models.ForeignKey(WikiWorld, on_delete=models.RESTRICT)
    before = models.ForeignKey(WikiEvent, on_delete=models.RESTRICT, related_name="evidenced_successors")
    after = models.ForeignKey(WikiEvent, on_delete=models.RESTRICT, related_name="evidenced_predecessors")
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="canonical_orders")
    basis = models.CharField(max_length=24, choices=CanonicalEvidenceBasis)
    source_edit = models.PositiveBigIntegerField()
    active = models.BooleanField(default=True)
    supersedes = models.OneToOneField("self", null=True, on_delete=models.RESTRICT, related_name="successor")

    class Meta:
        indexes = [models.Index(fields=["wiki", "order_id", "-source_edit"], name="wiki_event_order_versions")]
        constraints = [
            models.CheckConstraint(condition=Q(basis="world_authored_canon"), name="wiki_order_canonical_basis"),
            models.UniqueConstraint(fields=["order_id", "source_edit"], name="wiki_order_source"),
            models.UniqueConstraint(fields=["order_id"], condition=Q(supersedes__isnull=True), name="wiki_order_root"),
        ]


class WikiSlotHistoryCoverage(CreatedRecord):
    """Authored completeness for all producers of one exact slot and scope."""
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    coverage_id = models.UUIDField(default=uuid4)
    entry = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="canonical_history_coverage")
    field = models.CharField(max_length=32)
    qualifier = models.ForeignKey(WikiEntry, null=True, on_delete=models.RESTRICT, related_name="+")
    member_value = models.JSONField(null=True)
    selection = models.CharField(max_length=10, choices=(("slot", "One scalar slot or repeated member"),
        ("collection", "The whole repeated collection")), default="slot", db_default="slot")
    initial_state_complete = models.BooleanField(default=False, db_default=False)
    from_tick = models.PositiveBigIntegerField(null=True)
    from_event = models.ForeignKey(WikiEvent, null=True, on_delete=models.RESTRICT, related_name="coverage_started")
    from_step = models.ForeignKey(WikiEventStep, null=True, on_delete=models.RESTRICT, related_name="coverage_started")
    through_tick = models.PositiveBigIntegerField(null=True)
    through_event = models.ForeignKey(WikiEvent, null=True, on_delete=models.RESTRICT, related_name="coverage_through")
    through_step = models.ForeignKey(WikiEventStep, null=True, on_delete=models.RESTRICT, related_name="coverage_through")
    scope = models.CharField(max_length=16, choices=(("all_producers", "All producers and changes for this slot"),))
    source = models.ForeignKey(WikiEntry, on_delete=models.RESTRICT, related_name="complete_canonical_histories")
    basis = models.CharField(max_length=24, choices=CanonicalEvidenceBasis)
    source_edit = models.PositiveBigIntegerField()
    active = models.BooleanField(default=True)
    supersedes = models.OneToOneField("self", null=True, on_delete=models.RESTRICT, related_name="successor")

    class Meta:
        indexes = [models.Index(fields=["entry", "field", "qualifier"], name="wiki_slot_history_coverage")]
        constraints = [
            models.CheckConstraint(condition=Q(selection__in=("slot", "collection")), name="wiki_coverage_selection"),
            models.CheckConstraint(condition=Q(selection="slot") | Q(member_value__isnull=True), name="wiki_collection_not_one_member"),
            models.CheckConstraint(condition=Q(basis="world_authored_canon"), name="wiki_coverage_canonical_basis"),
            models.CheckConstraint(condition=Q(scope="all_producers"), name="wiki_coverage_producer_scope"),
            models.CheckConstraint(condition=(Q(from_tick__isnull=False, from_event__isnull=True)
                | Q(from_tick__isnull=True, from_event__isnull=False)), name="wiki_coverage_start_position"),
            models.CheckConstraint(condition=(Q(through_tick__isnull=False, through_event__isnull=True)
                | Q(through_tick__isnull=True, through_event__isnull=False)), name="wiki_coverage_end_position"),
            models.CheckConstraint(condition=Q(from_tick__isnull=True) | Q(through_tick__isnull=True)
                | Q(through_tick__gte=F("from_tick")), name="wiki_coverage_numeric_interval"),
            models.UniqueConstraint(fields=["coverage_id", "source_edit"], name="wiki_coverage_source"),
            models.UniqueConstraint(fields=["coverage_id"], condition=Q(supersedes__isnull=True), name="wiki_coverage_root"),
        ]
