from dataclasses import dataclass
from decimal import Decimal

from rest_framework import serializers

from cgs.api import StrictSerializer, TextField

from .draft_validation import canonical_input
from .models import WikiCausalTerm, WikiEntry, WikiEvent, WikiEventLink


MAX_CLOCK = 9_007_199_254_740_991


class WorkingHistoryQuery(StrictSerializer):
    historical = serializers.BooleanField(default=False)
    offset = serializers.IntegerField(default=0, min_value=0, max_value=256)
    limit = serializers.IntegerField(default=5, min_value=1, max_value=10)


class AuthorityEvidenceQuery(WorkingHistoryQuery):
    section = serializers.ChoiceField(choices=("cases", "revisions", "reads", "temporal_reads"), default="cases")
    offset = serializers.IntegerField(default=0, min_value=0, max_value=512)


class AuthorityCatalogQuery(StrictSerializer):
    source_edit = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK)
    limit = serializers.IntegerField(default=20, min_value=1, max_value=50)
    after = serializers.UUIDField(required=False)
    entry_id = serializers.UUIDField(required=False)


class AuthorityRevisionHistoryQuery(StrictSerializer):
    source_edit = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK)
    limit = serializers.IntegerField(default=20, min_value=1, max_value=50)
    before = serializers.IntegerField(required=False, min_value=1)


ACTORS = ("person", "organism")
EVENT_PERFORMERS = (*ACTORS, "group", "item")
DEFINITIONS = ("class", "species")
ENTITY_KINDS = tuple(WikiEntry.Kind.values)
EVENT_LINKS = (
    ("participant_ids", WikiEventLink.Role.PARTICIPANT, (*ACTORS, WikiEntry.Kind.GROUP)),
    ("performer_ids", WikiEventLink.Role.PERFORMER, EVENT_PERFORMERS),
    ("target_ids", WikiEventLink.Role.TARGET, ENTITY_KINDS),
    ("place_ids", WikiEventLink.Role.PLACE, (WikiEntry.Kind.PLACE,)),
    ("item_ids", WikiEventLink.Role.ITEM, (WikiEntry.Kind.ITEM,)),
    ("purpose_ids", WikiEventLink.Role.PURPOSE, (WikiEntry.Kind.GOAL,)),
    ("fulfillment_ids", WikiEventLink.Role.FULFILLMENT, (WikiEntry.Kind.REQUIREMENT, WikiEntry.Kind.METHOD_STEP)),
    ("behavior_ids", WikiEventLink.Role.BEHAVIOR, (WikiEntry.Kind.BEHAVIOR,)),
    ("backstory_ids", WikiEventLink.Role.BACKSTORY, ENTITY_KINDS),
    ("era_ids", WikiEventLink.Role.ERA, (WikiEntry.Kind.ERA,)),
)
VISUAL_ASSETS = ("image", "model_3d", "texture", "animation", "map")
PHYSICAL_ENTITIES = (*ACTORS, *DEFINITIONS, "item", "place")
RESOURCE_HOLDERS = (*ACTORS, "group", "place", "item")
DECLARATION_KINDS = ("role", "status_def", "relation_def", "relation", "rel_term")
RELATIONSHIP_ROLES = (
    ("first_party", "allowed_first_party_kind", "first_party_limit"),
    ("second_party", "allowed_second_party_kind", "second_party_limit"),
)
NONLIVING = ("item", "place", "group", "culture", "territory", *VISUAL_ASSETS)
LIFESPAN_START_FIELDS = {
    "death_tick": "birth_tick",
    "destruction_tick": "creation_tick",
    "extinction_tick": "creation_tick",
}
DATE_WINDOW_FIELDS = {
    "birth_tick": "birth_window",
    "death_tick": "death_window",
    "creation_tick": "creation_window",
    "destruction_tick": "destruction_window",
    "extinction_tick": "extinction_window",
}
EXACT_DATE_FIELDS = {window: exact for exact, window in DATE_WINDOW_FIELDS.items()}
MEASURED_FIELDS = (
    "resource_amount", "declared_reward", "declared_cost", "actual_rating", "physical_average", "physical_distribution",
    "power_average", "power_distribution", "physical_measure",
    "processing_speed", "mental_bandwidth", "processing_efficiency", "processing_cost",
    "processing_overload", "emotional_stress", "weight_measure", "movement_amount", "health_severity", "context_difficulty",
)
IDENTITY = "Identity and classification"
PHYSICAL = "Physical traits and condition"
RELATIONSHIPS = "Relationships and affiliations"
RESOURCES = "Resources and inventory"
MIND = "Mind and goals"
SPATIAL = "Spatial relationships"
VISUALS = "Visual references"
SPECIES_PROFILE = "Species population"


@dataclass(frozen=True)
class WikiField:
    key: str
    label: str
    kinds: tuple[str, ...]
    value_kind: str = "text"
    target_kind: str | None = None
    choices: tuple[str, ...] = ()
    section: str = ""
    targets: tuple[str, ...] = ()
    qualifier_kind: str | None = None
    qualifier_required: bool = False
    many: bool = False
    inherited: bool = False
    inverse: str = ""
    acyclic: bool = False
    minimum: int | None = None
    maximum: int | None = None
    initial_only: bool = False

    @property
    def target_kinds(self):
        return (self.target_kind,) if self.target_kind else self.targets

    def describe(self):
        return {
            "key": self.key,
            "label": self.label,
            "kinds": self.kinds,
            "value_kind": self.value_kind,
            "target_kind": self.target_kind,
            "choices": self.choices,
            "section": self.section,
            "target_kinds": self.target_kinds,
            "qualifier_kind": self.qualifier_kind,
            "qualifier_required": self.qualifier_required,
            "many": self.many,
            "uses_unit": self.key in MEASURED_FIELDS,
            "initial_only": self.initial_only,
            "minimum": self.minimum,
            "maximum": self.maximum,
        }


FIELDS = {
    field.key: field
    for field in (
        WikiField("status", "Status", tuple(WikiEntry.Kind.values)),
        WikiField("description", "Description", tuple(WikiEntry.Kind.values)),
        WikiField("height_cm", "Height (cm)", PHYSICAL_ENTITIES, "integer",
                  section=PHYSICAL, inherited=True),
        WikiField("width_cm", "Width (cm)", PHYSICAL_ENTITIES, "decimal",
                  section=PHYSICAL, inherited=True),
        WikiField("length_cm", "Length (cm)", PHYSICAL_ENTITIES, "decimal",
                  section=PHYSICAL, inherited=True),
        WikiField("located_in", "Location", (*ACTORS, "place", "group", "item"), "reference", "place",
                  section=SPATIAL),
        WikiField("affiliation", "Primary affiliation", (*ACTORS, "group"), "reference", "group",
                  section=RELATIONSHIPS),
        WikiField("appearance", "Appearance", (*PHYSICAL_ENTITIES, "body_part"), section=PHYSICAL, inherited=True),
        WikiField("background", "Background", ACTORS, section=IDENTITY),
        WikiField("character_class", "Class", ACTORS, "reference", "class", section=IDENTITY),
        WikiField("place_type", "Place type", ("place",), section=SPATIAL,
                  choices=("Area", "Region", "Settlement", "Terrain", "Building", "Wing", "Floor", "Room", "Landmark")),
        WikiField("place_purpose", "Place purpose", ("place",), section=SPATIAL, many=True),
        WikiField("alias", "Alias", ENTITY_KINDS, section=IDENTITY, many=True),
        WikiField("epithet", "Epithet", ENTITY_KINDS, section=IDENTITY, many=True),
        WikiField("birth_tick", "Birth time", ACTORS, "integer", section=IDENTITY),
        WikiField("death_tick", "Death time", ACTORS, "integer", section=IDENTITY),
        WikiField("creation_tick", "Creation time", (*NONLIVING, "species"), "integer", section=IDENTITY),
        WikiField("destruction_tick", "Destruction time", NONLIVING, "integer", section=IDENTITY),
        WikiField("extinction_tick", "Extinction time", ("species",), "integer", section=IDENTITY),
        WikiField("birth_window", "Birth date window", ACTORS, "time_window", section=IDENTITY),
        WikiField("death_window", "Death date window", ACTORS, "time_window", section=IDENTITY),
        WikiField("creation_window", "Creation date window", (*NONLIVING, "species"), "time_window", section=IDENTITY),
        WikiField("destruction_window", "Destruction date window", NONLIVING, "time_window", section=IDENTITY),
        WikiField("extinction_window", "Extinction date window", ("species",), "time_window", section=IDENTITY),
        WikiField("era_start", "Period start", ("era",), "integer", section=IDENTITY),
        WikiField("era_end", "Period end", ("era",), "integer", section=IDENTITY),
        WikiField("species", "Species", ACTORS, "reference", "species", section=IDENTITY),
        WikiField("extra_class", "Additional class", ACTORS, "reference", "class", section=IDENTITY, many=True),
        WikiField("inherits_from", "Parent definition", DEFINITIONS, "reference",
                  section=IDENTITY, targets=DEFINITIONS, many=True, acyclic=True, inverse="Derived definitions"),
        WikiField("birthplace", "Birthplace", ACTORS, "reference", "place", section=IDENTITY),
        WikiField("origin", "Place of origin", ACTORS, "reference", "place", section=IDENTITY),
        WikiField("nationality", "Nationality or citizenship", ACTORS, "reference",
                  section=IDENTITY, targets=("group", "place"), many=True, inverse="Citizens and nationals"),
        WikiField("residence", "Residence", ACTORS, "reference", "place", section=SPATIAL),
        WikiField("destination", "Destination", ACTORS, "reference", "place", section=SPATIAL),
        WikiField("mass_kg", "Mass (kg)", PHYSICAL_ENTITIES, "decimal", section=PHYSICAL, inherited=True),
        WikiField("weight_measure", "Weight", (*PHYSICAL_ENTITIES, "body_part"), "decimal", section=PHYSICAL,
                  qualifier_kind="trait", qualifier_required=True, minimum=0),
        WikiField("physical_trait", "Physical trait", (*ACTORS, *DEFINITIONS), section=PHYSICAL,
                  qualifier_kind="trait", qualifier_required=True, inherited=True),
        WikiField("physical_measure", "Physical measurement", (*PHYSICAL_ENTITIES, "body_part"), "decimal",
                  section=PHYSICAL, qualifier_kind="trait", qualifier_required=True, inherited=True),
        WikiField("anatomy", "Body part", (*ACTORS, *DEFINITIONS), "reference", "body_part",
                  section=PHYSICAL, many=True, inherited=True),
        WikiField("part_parent", "Enclosing body part", ("body_part",), "reference", "body_part",
                  section=PHYSICAL, many=True, acyclic=True, inverse="Constituent body parts"),
        WikiField("body_function", "Body function", (*ACTORS, *DEFINITIONS, "body_part"), "reference", "body_fn",
                  section=PHYSICAL, many=True, inverse="Performs this function"),
        WikiField("condition", "Physical condition", ACTORS, section=PHYSICAL,
                  qualifier_kind="body_part", qualifier_required=True),
        WikiField("functionality", "Physical function", ACTORS, section=PHYSICAL,
                  qualifier_kind="body_part", qualifier_required=True),
        WikiField("health_pct", "Overall health (%)", ACTORS, "decimal", section=PHYSICAL, minimum=0, maximum=100),
        WikiField("part_damage_pct", "Part damage (%)", ACTORS, "decimal", section=PHYSICAL,
                  qualifier_kind="body_part", qualifier_required=True, minimum=0, maximum=100),
        WikiField("part_function_pct", "Part functionality (%)", ACTORS, "decimal", section=PHYSICAL,
                  qualifier_kind="body_part", qualifier_required=True, minimum=0, maximum=100),
        WikiField("health_subject", "Affected individual", ("health_case",), "reference", section=PHYSICAL,
                  targets=ACTORS, inverse="Health records", initial_only=True),
        WikiField("health_part", "Affected body part", ("health_case",), "reference", "body_part", section=PHYSICAL,
                  inverse="Health records involving this part"),
        WikiField("health_course", "Course status", ("health_case",), section=PHYSICAL,
                  choices=("Ongoing", "Resolved")),
        WikiField("health_severity", "Severity", ("health_case",), "decimal", section=PHYSICAL,
                  qualifier_kind="trait", qualifier_required=True),
        WikiField("parent", "Parent", ACTORS, "reference", section=RELATIONSHIPS,
                  targets=ACTORS, many=True, inverse="Children", acyclic=True),
        WikiField("sibling", "Sibling", ACTORS, "reference", section=RELATIONSHIPS, targets=ACTORS, many=True),
        WikiField("family", "Other family relationship", ACTORS, "reference", section=RELATIONSHIPS,
                  targets=ACTORS, qualifier_kind="role", many=True, inverse="Family links"),
        WikiField("personal_link", "Personal relationship", ACTORS, "reference", section=RELATIONSHIPS,
                  targets=ACTORS, qualifier_kind="role", many=True, inverse="Personal links"),
        WikiField("membership", "Membership", ACTORS, "reference", "group",
                  section=RELATIONSHIPS, many=True, inverse="Members"),
        WikiField("culture", "Cultural affiliation", (*ACTORS, "group"), "reference", "culture",
                  section=RELATIONSHIPS, many=True, inverse="Affiliated entries"),
        WikiField("place_affiliation", "Place affiliation", (*ACTORS, "group", "item"), "reference", "place",
                  section=RELATIONSHIPS, many=True, inverse="Affiliated entries"),
        WikiField("group_type", "Group type", ("group",), section=IDENTITY,
                  choices=("Organization", "Society", "Family", "Government", "Nation", "Community")),
        WikiField("item_type", "Item type", ("item",), section=IDENTITY,
                  choices=("Vehicle", "Furniture", "Tool", "Weapon", "Clothing", "Device", "Structure",
                           "Storage", "Container", "Material")),
        WikiField("group_place", "Group place", ("group",), "reference", "place",
                  section=SPATIAL, many=True, inverse="Associated groups"),
        WikiField("era", "Era", ("culture",), "reference", "era",
                  section=RELATIONSHIPS, many=True, inverse="Cultures"),
        WikiField("territory", "Territory", ("place", "group"), "reference", "territory",
                  section=SPATIAL, many=True, inverse="Places and groups in this territory"),
        WikiField("map", "Map", ("place", "group", "territory"), "reference", "map",
                  section=SPATIAL, many=True, inverse="Mapped entries"),
        WikiField("landscape", "Landscape", ("territory",), section=SPATIAL),
        WikiField("terrain", "Terrain reference", ("territory",), "reference", "place",
                  section=SPATIAL, many=True),
        WikiField("role", "Assigned role", ACTORS, "reference", "role",
                  section=RELATIONSHIPS, qualifier_kind="group", many=True, inverse="Role holders"),
        WikiField("job", "Job", ACTORS, "reference", "role",
                  section=RELATIONSHIPS, qualifier_kind="group", many=True, inverse="Job holders"),
        WikiField("title", "Title", ENTITY_KINDS, "reference", "role",
                  section=RELATIONSHIPS, qualifier_kind="group", many=True, inverse="Title holders"),
        WikiField("assigned_status", "Status definition", ENTITY_KINDS, "reference", "status_def",
                  section=RELATIONSHIPS, many=True, inverse="Status holders"),
        WikiField("relationship_type", "Relationship type", ("relation",), "reference", "relation_def",
                  section=RELATIONSHIPS, inverse="Relationships of this type"),
        WikiField("first_party", "First party", ("relation",), "reference", section=RELATIONSHIPS,
                  targets=ENTITY_KINDS, inverse="Relationships as first party"),
        WikiField("second_party", "Second party", ("relation",), "reference", section=RELATIONSHIPS,
                  targets=ENTITY_KINDS, inverse="Relationships as second party"),
        WikiField("first_party_role", "First party's role", ("relation", "relation_def"), section=RELATIONSHIPS),
        WikiField("second_party_role", "Second party's role", ("relation", "relation_def"), section=RELATIONSHIPS),
        WikiField("relationship_direction", "Direction", ("relation_def",), section=RELATIONSHIPS,
                  choices=("Directed", "Mutual")),
        WikiField("allowed_first_party_kind", "Allowed first party type", ("relation_def",), "entry_kind",
                  section=RELATIONSHIPS, choices=ENTITY_KINDS, many=True),
        WikiField("allowed_second_party_kind", "Allowed second party type", ("relation_def",), "entry_kind",
                  section=RELATIONSHIPS, choices=ENTITY_KINDS, many=True),
        WikiField("first_party_limit", "First party's maximum active relationships", ("relation_def",), "integer",
                  section=RELATIONSHIPS),
        WikiField("second_party_limit", "Second party's maximum active relationships", ("relation_def",), "integer",
                  section=RELATIONSHIPS),
        WikiField("term_for", "Relationship or type", ("rel_term",), "reference", section=RELATIONSHIPS,
                  targets=("relation", "relation_def"), inverse="Term sets"),
        WikiField("term_party", "Applies to", ("rel_term",), section=RELATIONSHIPS,
                  choices=("First party", "Second party", "Whole relationship")),
        WikiField("role_category", "Definition type", ("role",), section=IDENTITY,
                  choices=("Role", "Profession", "Rank", "Title", "Office")),
        WikiField("parent_role", "Parent role or title", ("role",), "reference", "role", section=RELATIONSHIPS,
                  many=True, acyclic=True, inverse="Subordinate definitions"),
        WikiField("definition_issuer", "Issuing authority", ("role", "status_def"), "reference", section=IDENTITY,
                  targets=(*ACTORS, "group"), inverse="Issued definitions"),
        WikiField("status_duration", "Typical duration (world time units)", ("status_def",), "integer", section=IDENTITY),
        WikiField("role_duty", "Duty or expectation", DECLARATION_KINDS, section=RELATIONSHIPS, many=True),
        WikiField("declared_authority", "Declared authority", DECLARATION_KINDS, section=RELATIONSHIPS, many=True),
        WikiField("authority_scope", "Where authority applies", DECLARATION_KINDS, "reference",
                  section=RELATIONSHIPS, targets=ENTITY_KINDS, many=True),
        WikiField("declared_capability", "Declared capability", DECLARATION_KINDS, "reference",
                  section=RELATIONSHIPS, targets=("ability", "skill", "process", "behavior", "body_fn"),
                  many=True, inverse="Declared by"),
        WikiField("declared_cost", "Declared cost", DECLARATION_KINDS, "decimal", section=RESOURCES,
                  qualifier_kind="resource", qualifier_required=True, minimum=0),
        WikiField("declared_reward", "Declared reward", DECLARATION_KINDS, "decimal", section=RESOURCES,
                  qualifier_kind="resource", qualifier_required=True, minimum=0),
        WikiField("declared_benefit", "Declared benefit", DECLARATION_KINDS, section=RELATIONSHIPS, many=True),
        WikiField("declared_limitation", "Limitation", DECLARATION_KINDS, section=RELATIONSHIPS, many=True),
        WikiField("acquire_requirement", "Requirement to attain", DECLARATION_KINDS, "reference", "requirement",
                  section=RELATIONSHIPS, many=True, inverse="Required to attain"),
        WikiField("retain_requirement", "Requirement to maintain", DECLARATION_KINDS, "reference", "requirement",
                  section=RELATIONSHIPS, many=True, inverse="Required to maintain"),
        WikiField("actual_rating", "Actual rating", (*ACTORS, *DEFINITIONS, "item"), "decimal",
                  section=PHYSICAL, qualifier_kind="trait", qualifier_required=True, inherited=True),
        WikiField("registered_rating", "Registered rating", ACTORS, "reference", "role",
                  section=RELATIONSHIPS, qualifier_kind="group", many=True),
        WikiField("owner", "Owner", ("item",), "reference", section=RESOURCES,
                  targets=(*ACTORS, "group"), inverse="Owned items"),
        WikiField("possessor", "Possessor", ("item",), "reference", section=RESOURCES,
                  targets=(*ACTORS, "group"), inverse="Held items"),
        WikiField("worn_by", "Worn by", ("item",), "reference", section=RESOURCES,
                  targets=ACTORS, many=True, inverse="Worn items"),
        WikiField("equipped_by", "Equipped by", ("item",), "reference", section=RESOURCES,
                  targets=(*ACTORS, "item"), many=True, inverse="Equipped items"),
        WikiField("carried_by", "Carried by", ("item",), "reference", section=RESOURCES,
                  targets=(*ACTORS, "item"), many=True, inverse="Carried items"),
        WikiField("item_affiliation", "Related item", (*ACTORS, "group", "place"), "reference", "item",
                  section=RESOURCES, qualifier_kind="role", many=True, inverse="Related entries"),
        WikiField("item_container", "Contained in item", ("item",), "reference", "item",
                  section=SPATIAL, inverse="Contents", acyclic=True),
        WikiField("material", "Material or component", ("item",), "reference", "item",
                  section=PHYSICAL, many=True, inverse="Used in items"),
        WikiField("inventory", "Inventory quantity", (*ACTORS, *DEFINITIONS, "group"), "integer",
                  section=RESOURCES, qualifier_kind="item", qualifier_required=True, inherited=True),
        WikiField("resource_amount", "Resource amount", RESOURCE_HOLDERS, "decimal",
                  section=RESOURCES, qualifier_kind="resource", qualifier_required=True),
        WikiField("resource_controller", "Registered resource controller", RESOURCE_HOLDERS, "reference",
                  section=RESOURCES, qualifier_kind="resource", qualifier_required=True, many=True,
                  targets=(*ACTORS, "group", "item"), inverse="Controlled resource stores"),
        WikiField("signal_recipient", "Signal recipient", ENTITY_KINDS, "reference",
                  section=RELATIONSHIPS, qualifier_kind="relation", qualifier_required=True, many=True,
                  targets=ENTITY_KINDS, inverse="Signals from"),
        WikiField("movement_sender", "From holder", ("resource_mv",), "reference", section=RESOURCES,
                  targets=RESOURCE_HOLDERS, inverse="Outgoing resource movements"),
        WikiField("movement_recipient", "To holder", ("resource_mv",), "reference", section=RESOURCES,
                  targets=RESOURCE_HOLDERS, inverse="Incoming resource movements"),
        WikiField("movement_amount", "Amount moved", ("resource_mv",), "decimal", section=RESOURCES,
                  qualifier_kind="resource", qualifier_required=True, minimum=0),
        WikiField("unit", "Unit", ("resource", "trait"), section=RESOURCES),
        WikiField("image", "Image", ENTITY_KINDS, "reference", "image", section=VISUALS, many=True),
        WikiField("model_3d", "3D model", ENTITY_KINDS, "reference", "model_3d", section=VISUALS, many=True),
        WikiField("texture", "Texture", ENTITY_KINDS, "reference", "texture", section=VISUALS, many=True),
        WikiField("animation", "Animation", ENTITY_KINDS, "reference", "animation", section=VISUALS, many=True),
        WikiField("asset_location", "Asset location", VISUAL_ASSETS, section=VISUALS),
        WikiField("typical_ability", "Typical ability", DEFINITIONS, "reference", "ability",
                  section=SPECIES_PROFILE, many=True),
        WikiField("typical_item", "Typical item", DEFINITIONS, "reference", "item",
                  section=SPECIES_PROFILE, many=True, inverse="Typical for these definitions"),
        WikiField("typical_item_share", "Typical item population share (0–1)", ("species",), "decimal",
                  section=SPECIES_PROFILE, qualifier_kind="item", qualifier_required=True, minimum=0, maximum=1),
        WikiField("ability_type", "Ability type", ("ability",), section=IDENTITY,
                  choices=("Power", "Ability", "Technique")),
        WikiField("ability_domain", "Ability domain", ("ability",), section=IDENTITY,
                  choices=("Physical", "Mental", "Financial"), many=True),
        WikiField("physical_average", "Average physical measurement", ("species",), "decimal",
                  section=SPECIES_PROFILE, qualifier_kind="trait", qualifier_required=True),
        WikiField("physical_distribution", "Physical measurement distribution", ("species",), "distribution",
                  section=SPECIES_PROFILE, qualifier_kind="trait", qualifier_required=True),
        WikiField("power_average", "Average power rating", ("species",), "decimal",
                  section=SPECIES_PROFILE, qualifier_kind="trait", qualifier_required=True),
        WikiField("power_distribution", "Power rating distribution", ("species",), "distribution",
                  section=SPECIES_PROFILE, qualifier_kind="trait", qualifier_required=True),
        WikiField("personality_average", "Typical personality", ("species",), section=SPECIES_PROFILE,
                  qualifier_kind="trait", qualifier_required=True),
        WikiField("personality", "Personality trait", (*ACTORS, *DEFINITIONS), section=MIND,
                  qualifier_kind="trait", qualifier_required=True, inherited=True),
        WikiField("values", "Value", ACTORS, section=MIND, many=True),
        WikiField("preference", "Preference", ACTORS, section=MIND, many=True),
        WikiField("actor_value", "Held value", ACTORS, "reference", "value_def",
                  section=MIND, many=True, inverse="Actors who hold this value"),
        WikiField("preference_holder", "Preference holder", ("preference",), "reference", section=MIND,
                  targets=ACTORS, inverse="Preferences"),
        WikiField("preferred_entry", "Preferred entry", ("preference",), "reference", section=MIND,
                  targets=ENTITY_KINDS, many=True, inverse="Preferred by these records"),
        WikiField("avoided_entry", "Avoided entry", ("preference",), "reference", section=MIND,
                  targets=ENTITY_KINDS, many=True, inverse="Avoided by these records"),
        WikiField("motivation_value", "Motivating value", ("motivation",), "reference", "value_def",
                  section=MIND, many=True, inverse="Motivations"),
        WikiField("motivation_preference", "Motivating preference", ("motivation",), "reference", "preference",
                  section=MIND, many=True, inverse="Motivations"),
        WikiField("motivation_subject", "Subject of the motivation", ("motivation",), "reference",
                  section=MIND, targets=ENTITY_KINDS),
        WikiField("mood", "Emotional state", ACTORS, section=MIND),
        WikiField("reported_mood", "Mood", ACTORS, section=MIND),
        WikiField("mental_state", "Mental state", ACTORS, section=MIND),
        WikiField("mental_process", "Mental process", ACTORS, "reference", "process", section=MIND, many=True),
        WikiField("skill", "Skill", ACTORS, "reference", "skill", section=MIND, many=True),
        WikiField("available_behavior", "Available behavior", ENTITY_KINDS, "reference", "behavior",
                  section=MIND, many=True, inverse="Holders of this behavior"),
        WikiField("behavior_capability", "Capability used", ("behavior",), "reference", section=MIND,
                  targets=("ability", "skill", "process", "body_fn"), many=True, inverse="Behaviors using this capability"),
        WikiField("behavior_target", "Possible target", ("behavior",), "reference", section=MIND,
                  targets=ENTITY_KINDS, many=True),
        WikiField("behavior_context", "Applicable context", ("behavior",), "reference", section=MIND,
                  targets=ENTITY_KINDS, many=True),
        WikiField("behavior_grant", "Grant source", ("behavior",), "reference", section=MIND,
                  targets=ENTITY_KINDS, many=True, inverse="Granted behaviors"),
        WikiField("behavior_goal", "Intended goal", ("behavior",), "reference", "goal",
                  section=MIND, many=True, inverse="Behaviors for this goal"),
        WikiField("success_probability", "Success probability (0–1)", ACTORS, "decimal", section=MIND,
                  qualifier_kind="skill", qualifier_required=True, minimum=0, maximum=1),
        WikiField("context_actor", "Measured actor", ("context",), "reference", section=MIND,
                  targets=ACTORS, inverse="Capability contexts"),
        WikiField("context_capability", "Measured capability", ("context",), "reference", section=MIND,
                  targets=("ability", "skill", "process"), inverse="Capability contexts"),
        WikiField("context_circumstance", "Related circumstance", ("context",), "reference", section=MIND,
                  targets=ENTITY_KINDS),
        WikiField("context_probability", "Success probability (0–1)", ("context",), "decimal", section=MIND,
                  minimum=0, maximum=1),
        WikiField("context_probability_range", "Success probability range (0–1)", ("context",),
                  "probability_range", section=MIND),
        WikiField("context_difficulty", "Difficulty", ("context",), "decimal", section=MIND,
                  qualifier_kind="trait", qualifier_required=True),
        WikiField("processing_speed", "Processing speed", (*ACTORS, "process", "skill", "context"), "decimal", section=MIND,
                  qualifier_kind="trait", qualifier_required=True, minimum=0),
        WikiField("mental_bandwidth", "Mental bandwidth", (*ACTORS, "context"), "decimal", section=MIND,
                  qualifier_kind="trait", qualifier_required=True, minimum=0),
        WikiField("processing_efficiency", "Processing efficiency", (*ACTORS, "process", "skill", "context"), "decimal", section=MIND,
                  qualifier_kind="trait", qualifier_required=True, minimum=0),
        WikiField("processing_cost", "Processing cost", (*ACTORS, "process", "skill", "context"), "decimal", section=MIND,
                  qualifier_kind="trait", qualifier_required=True, minimum=0),
        WikiField("processing_overload", "Processing overload", (*ACTORS, "context"), "decimal", section=MIND,
                  qualifier_kind="trait", qualifier_required=True, minimum=0),
        WikiField("emotional_stress", "Emotional stress", (*ACTORS, "context"), "decimal", section=MIND,
                  qualifier_kind="trait", qualifier_required=True, minimum=0),
        WikiField("goal_owner", "Goal owner", ("goal",), "reference", section=MIND, targets=ACTORS, inverse="Goals"),
        WikiField("parent_goal", "Parent goal", ("goal",), "reference", "goal",
                  section=MIND, inverse="Subgoals", acyclic=True),
        WikiField("shared_parent_goal", "Additional parent goal", ("goal",), "reference", "goal",
                  section=MIND, many=True, inverse="Subgoals", acyclic=True),
        WikiField("shared_goal_order", "Position within another goal", ("goal",), "integer", section=MIND,
                  qualifier_kind="goal", qualifier_required=True),
        WikiField("goal_subject", "Related subject", ("goal",), "reference",
                  section=MIND, targets=tuple(WikiEntry.Kind.values)),
        WikiField("priority", "Priority", ("goal",), "integer", section=MIND),
        WikiField("goal_mode", "Goal type", ("goal", "milestone"), section=MIND, choices=("Achieve", "Maintain")),
        WikiField("goal_motivation", "Motivation", ("goal", "milestone"), "reference", "motivation",
                  section=MIND, many=True, inverse="Goals supported"),
        WikiField("goal_order", "Order within the plan", ("goal",), "integer", section=MIND),
        WikiField("milestone_goal", "Goal", ("milestone",), "reference", "goal", section=MIND, inverse="Milestones"),
        WikiField("milestone_order", "Order within goal", ("milestone",), "integer", section=MIND),
        WikiField("plan_requirement", "Requirement", ("goal", "milestone"), "reference", "requirement",
                  section=MIND, many=True, inverse="Needed for"),
        WikiField("requirement_mode", "Requirements needed", ("goal", "milestone"), section=MIND,
                  choices=("All listed", "Any listed")),
        WikiField("method_requirement", "Requirement", ("method",), "reference", "requirement",
                  section=MIND, inverse="Methods"),
        WikiField("method_order", "Order within the requirement", ("method",), "integer", section=MIND),
        WikiField("alternative_method", "Alternative method", ("requirement",), "reference", "method",
                  section=MIND, many=True, inverse="Alternative for"),
        WikiField("step_method", "Method", ("method_step",), "reference", "method", section=MIND, inverse="Steps"),
        WikiField("step_order", "Position within the method", ("method_step",), "integer", section=MIND, minimum=0),
        WikiField("step_subject", "Related entry", ("method_step",), "reference", section=MIND, targets=ENTITY_KINDS),
        WikiField("source_medium", "Medium", ("source",), section="Source details",
                  choices=("Document", "Artifact", "Recording", "Person", "Other")),
        WikiField("source_locator", "Locator", ("source",), section="Source details"),
        WikiField("source_excerpt", "Excerpt", ("source",), section="Source details"),
        WikiField("source_person", "Recorded person", ("source",), "reference", section="Source details", targets=ACTORS),
        WikiField("source_tick", "Created or recorded at time", ("source",), "integer", section="Source details"),
        WikiField("source_creator", "Creator or reporter", ("source",), "reference", section="Source details",
                  targets=(*ACTORS, "group"), inverse="Sources created or reported"),
        WikiField("source_custodian", "Custodian", ("source",), "reference", section="Source details",
                  targets=(*ACTORS, "group", "place"), inverse="Sources held"),
    )
}


class ExactInteger(serializers.IntegerField):
    def to_internal_value(self, data):
        if type(data) is not int:
            self.fail("invalid")
        return super().to_internal_value(data)


class ExactClock(ExactInteger):
    def __init__(self, **kwargs):
        super().__init__(min_value=0, max_value=MAX_CLOCK, **kwargs)


class WikiRef(serializers.UUIDField):
    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        return str(super().to_internal_value(data))


class WikiAuthorQuery(StrictSerializer):
    """Author-only routes accept no audience or other query overrides."""


class WikiHistoryPageQuery(StrictSerializer):
    base_edit = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK)
    after = WikiRef(required=False)
    focus = WikiRef(required=False)

    def validate(self, attrs):
        if attrs.get("after") and attrs.get("focus"):
            raise serializers.ValidationError("Choose an older page or one linked saved record.")
        return attrs


class WikiGrantHistoryQuery(WikiHistoryPageQuery):
    phase = serializers.ChoiceField(choices=("acquisition", "retention"))
    at = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK)


class WikiLocationQuery(StrictSerializer):
    at = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK, required=False)
    view_as = WikiRef(required=False)
    overview = serializers.BooleanField(default=False)

    def validate(self, attrs):
        if attrs["overview"] and ("at" in attrs or "view_as" in attrs):
            raise serializers.ValidationError("Use a dated read to select a time or character viewpoint.")
        attrs["at"] = None if attrs["overview"] else attrs.get("at", 0)
        return attrs


class WikiGrantRepairQuery(StrictSerializer):
    base_edit = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK)
    from_tick = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK)
    keep_access = serializers.BooleanField()
    proposed_ratings = serializers.JSONField(required=False, binary=True)
    route_page = serializers.IntegerField(required=False, min_value=1, max_value=MAX_CLOCK)

    def validate_proposed_ratings(self, value):
        from .wiki import EXACT_DECIMAL
        if not isinstance(value, dict) or len(value) > 32:
            raise serializers.ValidationError("Provide at most 32 explicit proposed ratings.")
        result = {}
        for key, number in value.items():
            identity = str(WikiRef().run_validation(key))
            if not isinstance(number, str) or not EXACT_DECIMAL.fullmatch(number):
                raise serializers.ValidationError("Use saved rating precision: at most 15 integer and 9 decimal digits.")
            result[identity] = number
        return result


class SelectedGrantRepairQuery(WikiGrantRepairQuery):
    allowed_ratings = serializers.JSONField(required=False, binary=True)

    def validate_allowed_ratings(self, value):
        if not isinstance(value, list) or len(value) > 32:
            raise serializers.ValidationError("Choose up to 32 editable ratings.")
        identities = [str(WikiRef().run_validation(item)) for item in value]
        if len(set(identities)) != len(identities):
            raise serializers.ValidationError("Choose each rating once.")
        return sorted(identities)
    operational_goals = serializers.JSONField(required=False, binary=True)

    def validate_operational_goals(self, value):
        if not isinstance(value, list) or len(value) > 64:
            raise serializers.ValidationError("Select up to 64 saved operational checks.")
        identities = [str(WikiRef().run_validation(item)) for item in value]
        if len(set(identities)) != len(identities):
            raise serializers.ValidationError("Select each check once.")
        return sorted(identities)


class WikiRetentionRepairQuery(WikiGrantRepairQuery):
    goal = serializers.ChoiceField(choices=("continuing_eligibility", "access_dependents"), default="continuing_eligibility")
    repair_version = serializers.IntegerField(min_value=1, max_value=2, default=1)


class SelectedGrantRepairInput(SelectedGrantRepairQuery):
    allowed_ratings = serializers.JSONField(required=False)
    proposed_ratings = serializers.JSONField(required=False)
    operational_goals = serializers.JSONField(required=False)


class WikiRetentionRepairInput(WikiRetentionRepairQuery):
    proposed_ratings = serializers.JSONField(required=False)


class WikiRetentionRepairHistoryQuery(StrictSerializer):
    base_edit = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK)
    after = WikiRef(required=False)
    reader_version = serializers.IntegerField(min_value=1, max_value=3, default=1)


class WikiSearchQuery(StrictSerializer):
    q = serializers.CharField(max_length=100)


class DefinedValue(StrictSerializer):
    field = serializers.ChoiceField(choices=tuple(FIELDS))
    value = serializers.JSONField()
    author_only = serializers.BooleanField(default=False)
    qualifier_id = WikiRef(required=False, allow_null=True)


class CreateEntry(StrictSerializer):
    op = serializers.ChoiceField(choices=("create_entry",))
    kind = serializers.ChoiceField(choices=WikiEntry.Kind.values)
    name = TextField(max_length=100)
    author_only = serializers.BooleanField(default=False)
    overview = TextField(max_length=1500, allow_blank=True, required=False)
    catalog_type = serializers.ChoiceField(choices=WikiEntry.CatalogType.values, required=False)
    variant_of_id = WikiRef(required=False, allow_null=True)
    initial_at = ExactClock(required=False)
    initial_values = DefinedValue(many=True, required=False, max_length=len(FIELDS))
    policy = serializers.ChoiceField(choices=("strict", "flag"), required=False)

    def validate(self, attrs):
        if "policy" in attrs and attrs["kind"] != WikiEntry.Kind.MAP:
            raise serializers.ValidationError({"policy": "This save choice applies to map creation."})
        if "catalog_type" in attrs and attrs["kind"] != WikiEntry.Kind.ITEM:
            raise serializers.ValidationError({"catalog_type": "This catalog type is supported on items."})
        # Legacy API clients can still replay the original create command.
        values = attrs.get("initial_values", ())
        health_record = attrs["kind"] == WikiEntry.Kind.HEALTH_CASE
        if health_record and not any(value["field"] == "health_subject" for value in values):
            raise serializers.ValidationError({"initial_values": "Choose the character or organism affected by this condition."})
        workspace_entry = health_record or "overview" in attrs or "catalog_type" in attrs
        if workspace_entry and values and "initial_at" not in attrs:
            raise serializers.ValidationError({"initial_at": "Choose when the initial facts apply."})
        return attrs


class RenameEntry(StrictSerializer):
    op = serializers.ChoiceField(choices=("rename_entry",))
    entry_id = WikiRef()
    name = TextField(max_length=100)


class SetVariantOrigin(StrictSerializer):
    op = serializers.ChoiceField(choices=("set_variant_origin",))
    entry_id = WikiRef()
    variant_of_id = WikiRef(allow_null=True)


class UpdateOverview(StrictSerializer):
    op = serializers.ChoiceField(choices=("update_overview",))
    entry_id = WikiRef()
    overview = TextField(max_length=1500, allow_blank=True)


class UpdateWorldIntroduction(StrictSerializer):
    op = serializers.ChoiceField(choices=("update_world_introduction",))
    introduction = TextField(max_length=3000, allow_blank=True)


class UpdateWorldHome(StrictSerializer):
    op = serializers.ChoiceField(choices=("update_world_home",))
    introduction = TextField(max_length=3000, allow_blank=True)
    cover_map_id = WikiRef(allow_null=True)
    featured_entry_ids = serializers.ListField(child=WikiRef(), max_length=8)

    def validate_featured_entry_ids(self, entries):
        if len(entries) != len(set(entries)):
            raise serializers.ValidationError("Feature each article only once.")
        return entries


class SetDiscovery(StrictSerializer):
    op = serializers.ChoiceField(choices=("set_discovery",))
    entry_id = WikiRef()
    observer_id = WikiRef()
    learned_at = ExactClock(allow_null=True)
    source = TextField(max_length=500, allow_blank=True, default="")


class ArticleSection(StrictSerializer):
    id = WikiRef()
    heading = TextField(max_length=120)
    body = TextField(max_length=8000, allow_blank=True)

    def validate_heading(self, value):
        heading = value.strip()
        if not heading:
            raise serializers.ValidationError("Give each article section a heading.")
        return heading


class UpdateArticleSections(StrictSerializer):
    op = serializers.ChoiceField(choices=("update_article_sections",))
    entry_id = WikiRef()
    sections = ArticleSection(many=True, max_length=20)

    def validate_sections(self, sections):
        if len({section["id"] for section in sections}) != len(sections):
            raise serializers.ValidationError("Article section IDs must be unique within the article.")
        return sections


class StateValue(DefinedValue):
    entry_id = WikiRef()


class RecordFact(StateValue):
    op = serializers.ChoiceField(choices=("record_fact",))
    from_tick = ExactClock()
    until_tick = ExactClock(allow_null=True, default=None)
    source = TextField(max_length=500, allow_blank=True, default="")
    citation_id = WikiRef(allow_null=True, required=False)


class TemporalPosition(StrictSerializer):
    kind = serializers.ChoiceField(choices=("tick", "event", "event_step"))
    tick = ExactClock(required=False)
    event_id = WikiRef(required=False)
    step_id = WikiRef(required=False)

    def validate(self, attrs):
        expected = {
            "tick": {"kind", "tick"}, "event": {"kind", "event_id"},
            "event_step": {"kind", "event_id", "step_id"},
        }[attrs["kind"]]
        if set(attrs) != expected:
            raise serializers.ValidationError("Choose an exact tick, an occurrence, or a named position within an occurrence.")
        return attrs


class CanonicalHistoryBasis(StrictSerializer):
    basis = serializers.ChoiceField(choices=("world_authored_canon",))
    source_id = WikiRef()
    policy = serializers.ChoiceField(choices=("strict", "flag"), required=False)


class RecordCanonicalHistory(StateValue, CanonicalHistoryBasis):
    op = serializers.ChoiceField(choices=("record_canonical_history",))
    intent = serializers.ChoiceField(choices=("canonical_history",))
    event_id = WikiRef()
    step_id = WikiRef(required=False)
    declaration = serializers.ChoiceField(choices=("value", "member", "end"))
    persistence = serializers.ChoiceField(choices=("standing", "instant"))
    end_assertion_id = WikiRef(allow_null=True, default=None)
    end_relation = serializers.ChoiceField(choices=("same_boundary",), required=False)
    source_note = TextField(max_length=500, allow_blank=True, default="")


class RecordEventStep(CanonicalHistoryBasis):
    op = serializers.ChoiceField(choices=("record_event_step",))
    event_id = WikiRef()
    name = TextField(max_length=100)
    ordinal = serializers.IntegerField(min_value=1, max_value=64)


class RecordEventOrder(CanonicalHistoryBasis):
    op = serializers.ChoiceField(choices=("record_event_order",))
    before_id = WikiRef()
    after_id = WikiRef()
    revision_id = WikiRef(required=False)
    active = serializers.BooleanField(default=True)


class RecordHistoryCoverage(CanonicalHistoryBasis):
    op = serializers.ChoiceField(choices=("record_history_coverage",))
    entry_id = WikiRef()
    field = serializers.ChoiceField(choices=tuple(FIELDS))
    qualifier_id = WikiRef(allow_null=True, default=None)
    member_value = serializers.JSONField(allow_null=True, default=None)
    selection = serializers.ChoiceField(choices=("slot", "collection"))
    scope = serializers.ChoiceField(choices=("all_producers",))
    initial_state_complete = serializers.BooleanField()
    through = TemporalPosition()
    revision_id = WikiRef(required=False)
    active = serializers.BooleanField(default=True)

    def get_fields(self):
        fields = super().get_fields()
        fields["from"] = TemporalPosition()
        return fields


class CorrectEventBoundary(CanonicalHistoryBasis):
    op = serializers.ChoiceField(choices=("correct_event_boundary",))
    intent = serializers.ChoiceField(choices=("canonical_history",))
    revision_id = WikiRef()
    event_id = WikiRef()
    step_id = WikiRef(required=False)
    active = serializers.BooleanField()
    end_relation = serializers.ChoiceField(choices=("same_boundary",), required=False)


class StateAssessmentQuestion(StrictSerializer):
    entry_id = WikiRef()
    field = serializers.ChoiceField(choices=tuple(FIELDS))
    qualifier_id = WikiRef(allow_null=True, default=None)
    member_value = serializers.JSONField(allow_null=True, default=None)
    query = TemporalPosition()


class StateAssessmentInput(StrictSerializer):
    kind = serializers.ChoiceField(choices=("state_assessment",))
    version = serializers.IntegerField(min_value=1, max_value=1)
    source_edit = ExactClock()
    questions = StateAssessmentQuestion(many=True, min_length=1, max_length=8)


class HistoryEvidenceQuery(StrictSerializer):
    kind = serializers.ChoiceField(choices=("assertions", "boundaries", "orders", "coverages", "occurrences", "steps"))
    subject = WikiRef(required=False)
    event = WikiRef(required=False)
    boundary = WikiRef(required=False)
    field = serializers.ChoiceField(choices=tuple(FIELDS), required=False)
    qualifier = WikiRef(required=False)
    offset = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK, default=0)
    q = TextField(max_length=100, allow_blank=True, default="")

    def validate(self, attrs):
        if attrs["kind"] != "occurrences" and not any(attrs.get(key) for key in ("subject", "event", "boundary")):
            raise serializers.ValidationError("Choose the subject or occurrence whose history is being reviewed.")
        if attrs["kind"] == "steps" and not attrs.get("event"):
            raise serializers.ValidationError("Choose the occurrence whose ordered positions are being reviewed.")
        if attrs.get("boundary") and attrs["kind"] != "boundaries":
            raise serializers.ValidationError("A boundary identity belongs to the ending catalog.")
        if attrs["q"] and attrs["kind"] != "occurrences":
            raise serializers.ValidationError("Name search belongs to the occurrence picker.")
        if (attrs.get("field") and attrs["kind"] not in ("assertions", "boundaries", "coverages")) or (attrs.get("qualifier") and not attrs.get("field")):
            raise serializers.ValidationError("Slot filters belong to a declaration, ending or coverage catalog.")
        return attrs


class CorrectFact(StrictSerializer):
    op = serializers.ChoiceField(choices=("correct_fact",))
    assertion_id = WikiRef()
    value = serializers.JSONField()
    from_tick = ExactClock(required=False)
    source = TextField(max_length=500, allow_blank=True, required=False)
    citation_id = WikiRef(allow_null=True, required=False)
    bind_unit = serializers.BooleanField(required=False)
    author_only = serializers.BooleanField(required=False)


class AbilityUse(StrictSerializer):
    ability_id = WikiRef()
    actor_id = WikiRef()


class ManualEventRule(StrictSerializer):
    family_id = WikiRef()
    subject_id = WikiRef()


class EventRuleEdit(StrictSerializer):
    mode = serializers.ChoiceField(choices=("add", "edit", "remove"))
    association_id = WikiRef(required=False)
    revision_id = WikiRef(required=False)
    bindings = serializers.DictField(child=WikiRef(), required=False)

    def validate(self, attrs):
        mode = attrs["mode"]
        expected = {"mode", "revision_id", "bindings"} if mode == "add" else {"mode", "association_id"}
        if mode == "edit":
            expected.update(("revision_id", "bindings"))
        if set(attrs) != expected or len(attrs.get("bindings", {})) > 32:
            raise serializers.ValidationError("Choose the saved application, rule revision and roles for this operation.")
        return attrs


class EventDetails(StrictSerializer):
    name = TextField(max_length=120)
    significance = serializers.ChoiceField(choices=WikiEvent.Significance.values, allow_blank=True, required=False)
    source = TextField(max_length=500, allow_blank=True, required=False)
    citation_id = WikiRef(allow_null=True, required=False)
    description = TextField(max_length=1500, allow_blank=True, required=False)
    summary = TextField(max_length=500, allow_blank=True, required=False)
    method = TextField(max_length=1500, allow_blank=True, required=False)
    participant_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    performer_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    target_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    place_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    item_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    purpose_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    fulfillment_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    behavior_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    backstory_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    era_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    cause_event_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    cause_assertion_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    ability_use = AbilityUse(allow_null=True, required=False)
    start_tick = ExactClock(allow_null=True, required=False)
    end_tick = ExactClock(allow_null=True, required=False)
    cross_reference_ids = serializers.ListField(child=WikiRef(), required=False)


class EventChange(StateValue):
    mode = serializers.ChoiceField(choices=("set", "add", "end"), required=False)
    source = TextField(max_length=500, allow_blank=True, required=False)


class RecordEvent(EventDetails):
    manual_rules = ManualEventRule(many=True, required=False, max_length=40)
    rule_association_edits = EventRuleEdit(many=True, required=False, max_length=40)
    op = serializers.ChoiceField(choices=("record_event",))
    tick = ExactClock(allow_null=True)
    date_precision = serializers.ChoiceField(choices=WikiEvent.Precision.values, required=False)
    source = TextField(max_length=500, allow_blank=True, default="")
    changes = EventChange(many=True, required=False, max_length=40)
    parent_id = WikiRef(allow_null=True, required=False)
    node_kind = serializers.ChoiceField(choices=("occurrence", "action"), required=False)


class RecordEventGroup(EventDetails):
    op = serializers.ChoiceField(choices=("record_event_group",))
    parent_id = WikiRef(allow_null=True, required=False)


class EditEvent(EventDetails):
    manual_rules = ManualEventRule(many=True, required=False, max_length=40)
    rule_association_edits = EventRuleEdit(many=True, required=False, max_length=40)
    op = serializers.ChoiceField(choices=("edit_event",))
    event_id = WikiRef()
    tick = ExactClock(allow_null=True, required=False)
    date_precision = serializers.ChoiceField(choices=WikiEvent.Precision.values, required=False)


class OrganizeEvent(StrictSerializer):
    op = serializers.ChoiceField(choices=("organize_event",))
    event_id = WikiRef()
    parent_id = WikiRef(allow_null=True)
    position = ExactClock(required=False)


class RecordLearnedAbility(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_learned_ability",))
    policy = serializers.ChoiceField(choices=("strict", "flag"), required=False)
    character_id = WikiRef()
    ability_id = WikiRef()
    learned_at = ExactClock()
    source = TextField(max_length=500, allow_blank=True, default="")


class ProposedMeasurement(StrictSerializer):
    assertion_id = WikiRef()
    value = TextField(max_length=100)


class OperationalRepairPreviewInput(StrictSerializer):
    expected_edit = ExactClock()
    edits = ProposedMeasurement(many=True, max_length=8, required=False, default=list)
    variable = WikiRef(required=False)


class ApplyOperationalRepair(StrictSerializer):
    op = serializers.ChoiceField(choices=("apply_operational_repair",))
    policy = serializers.ChoiceField(choices=("strict",), default="strict")
    base_evaluation = WikiRef()
    source_id = WikiRef()
    plan = serializers.RegexField(r"\A[0-9a-f]{64}\Z", max_length=64)
    measurements = ProposedMeasurement(many=True, allow_empty=False, max_length=8)
    acknowledge_observation_findings = serializers.BooleanField(default=False)


class RecordRuleEvaluation(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_rule_evaluation",))
    revision_id = WikiRef()
    subject_id = WikiRef()
    tick = ExactClock(required=False, allow_null=True)
    occurrence_id = WikiRef(required=False, allow_null=True)
    bindings = serializers.DictField(child=serializers.JSONField(), required=False)
    policy = serializers.ChoiceField(choices=("strict", "flag"), default="strict")

    def validate(self, attrs):
        if (attrs.get("tick") is None) == (attrs.get("occurrence_id") is None):
            raise serializers.ValidationError("Choose exactly one tick or occurrence context.")
        if "bindings" in attrs:
            from .wiki_rule_wire import rule_validator
            if len(attrs["bindings"]) > 128 or any(not rule_validator("Ref").is_valid(ref) for ref in attrs["bindings"].values()):
                raise serializers.ValidationError("Use explicitly typed reference bindings.")
        return attrs


class SetRulePolicy(StrictSerializer):
    op = serializers.ChoiceField(choices=("set_rule_policy",))
    policy = serializers.ChoiceField(choices=("strict", "flag"))


class ReviewRuleCandidate(StrictSerializer):
    op = serializers.ChoiceField(choices=("review_rule_candidate",))
    independent = serializers.BooleanField(required=False)
    candidate_id = WikiRef()
    decision = serializers.ChoiceField(choices=("accept", "reject"))
    rationale = TextField(max_length=1000, allow_blank=True, default="")


class ContinueRuleDiscovery(StrictSerializer):
    op = serializers.ChoiceField(choices=("continue_rule_discovery",))
    run_id = WikiRef()


class RestartRuleDiscovery(StrictSerializer):
    op = serializers.ChoiceField(choices=("restart_rule_discovery",))
    event_id = WikiRef()


class RebuildAnalysisIndexes(StrictSerializer):
    op = serializers.ChoiceField(choices=("rebuild_analysis_indexes",))
    work_id = WikiRef(allow_null=True, default=None)
    lease_generation = serializers.IntegerField(min_value=0, allow_null=True, default=None)


class DiscoveryPageQuery(StrictSerializer):
    offset = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK, default=0)
    review_offset = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK, default=0)


class RecordPropertyValue(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_property_value",))
    subject_id = WikiRef()
    property_id = WikiRef()
    value = serializers.JSONField()
    from_tick = ExactClock()
    until_tick = ExactClock(allow_null=True, default=None)
    source_id = WikiRef()
    author_only = serializers.BooleanField(default=False)
    supersedes = WikiRef(allow_null=True, default=None)


class ModifierSupport(StrictSerializer):
    item = WikiRef(required=False)
    relationship = serializers.ChoiceField(choices=("equipped_by", "worn_by", "carried_by"), required=False)
    status = WikiRef(required=False)
    combination = serializers.ChoiceField(choices=("independent", "any_active"))


class RecordPropertyModifier(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_property_modifier",))
    subject_id = WikiRef()
    property_id = WikiRef()
    operation = serializers.ChoiceField(choices=("add", "multiply", "replace"))
    support = ModifierSupport(required=False)
    operand = serializers.JSONField()
    position = serializers.IntegerField(min_value=0, max_value=1_000_000)
    from_tick = ExactClock()
    until_tick = ExactClock(allow_null=True, default=None)
    source_id = WikiRef()
    author_only = serializers.BooleanField(default=False)
    supersedes = WikiRef(allow_null=True, default=None)


class SaveUnitConversion(StrictSerializer):
    op = serializers.ChoiceField(choices=("save_unit_conversion",))
    from_unit_id = WikiRef()
    to_unit_id = WikiRef()
    source_id = WikiRef()
    from_time = TemporalPosition()
    until_time = TemporalPosition(required=False)
    context_ids = serializers.ListField(child=WikiRef(), max_length=8, default=list)
    numerator = serializers.RegexField(r"^[1-9][0-9]{0,49}$")
    denominator = serializers.RegexField(r"^[1-9][0-9]{0,49}$")
    supersedes = WikiRef(required=False)
    policy = serializers.ChoiceField(choices=("strict", "flag"), required=False)

    def validate(self, attrs):
        if len(set(attrs["context_ids"])) != len(attrs["context_ids"]):
            raise serializers.ValidationError("Choose each conversion context once.")
        return attrs


class ResponsePreviewInput(StrictSerializer):
    emission_revision = WikiRef()
    targets = serializers.ListField(child=WikiRef(), max_length=128, default=list)
    tick = ExactClock()
    expected_edit = ExactClock()
    invocation_id = WikiRef()


class ActorReasonQuery(StrictSerializer):
    request_key = serializers.UUIDField()
    page = serializers.IntegerField(min_value=2, max_value=2147483647)


class PreviewResultQuery(StrictSerializer):
    historical = serializers.BooleanField(default=False)


class RecordResponseEvidence(ResponsePreviewInput):
    op = serializers.ChoiceField(choices=("record_response_evidence",))


class RecordQuestAward(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_quest_award",))
    ability_id = WikiRef()
    holder_id = WikiRef()
    issuer_id = WikiRef()
    source_id = WikiRef()
    from_tick = ExactClock()
    until_tick = ExactClock(required=False, allow_null=True)


class RecordAbilityAssignment(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_ability_assignment",))
    grant_id = WikiRef()
    name = serializers.CharField(max_length=120)
    tick = ExactClock()
    required = serializers.BooleanField(default=False)


class CorrectLearnedAbility(StrictSerializer):
    op = serializers.ChoiceField(choices=("correct_learned_ability",))
    policy = serializers.ChoiceField(choices=("strict", "flag"), required=False)
    learned_ability_id = WikiRef()
    learned_at = ExactClock()
    source = TextField(max_length=500, allow_blank=True, required=False)


class CorrectEvent(StrictSerializer):
    op = serializers.ChoiceField(choices=("correct_event_date",))
    event_id = WikiRef()
    tick = ExactClock()


class RecordClaim(StateValue):
    op = serializers.ChoiceField(choices=("record_claim",))
    anchor_event_id = WikiRef(allow_null=True, required=False)
    speaker_id = WikiRef(allow_null=True, required=False)
    citation_id = WikiRef(allow_null=True, required=False)
    additional_citation_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    tick = ExactClock(allow_null=True)
    date_precision = serializers.ChoiceField(choices=WikiEvent.Precision.values, required=False)
    start_tick = ExactClock(allow_null=True, required=False)
    end_tick = ExactClock(allow_null=True, required=False)
    source = TextField(max_length=500, allow_blank=True, default="")


class CorrectClaim(StrictSerializer):
    op = serializers.ChoiceField(choices=("correct_claim",))
    claim_id = WikiRef()
    anchor_event_id = WikiRef(allow_null=True, required=False)
    value = serializers.JSONField()
    citation_id = WikiRef(allow_null=True, required=False)
    additional_citation_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    source = TextField(max_length=500, allow_blank=True, required=False)
    author_only = serializers.BooleanField(required=False)
    tick = ExactClock(allow_null=True, required=False)
    date_precision = serializers.ChoiceField(choices=WikiEvent.Precision.values, required=False)
    start_tick = ExactClock(allow_null=True, required=False)
    end_tick = ExactClock(allow_null=True, required=False)
    bind_unit = serializers.BooleanField(required=False)


class ArtifactKnowledgeQuery(StrictSerializer):
    at = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK, allow_null=True, required=False, default=None)
    view_as = WikiRef(required=False)
    offset = serializers.IntegerField(min_value=0, max_value=9007199254740991, default=0)
    occurrences = serializers.BooleanField(default=False)


class GrantDisclosureQuery(StrictSerializer):
    holder = WikiRef()
    offset = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK, default=0)


class AuthorityDisclosureInput(StrictSerializer):
    kind = serializers.ChoiceField(choices=("authority_definition",))
    revision = WikiRef()


class GrantDisclosureInput(StrictSerializer):
    kind = serializers.ChoiceField(choices=("grant_assessment",))
    grant = WikiRef()
    tick = ExactClock()


class PropertyDisclosureQuery(StrictSerializer):
    subject = WikiRef()
    offset = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK, default=0)


class PropertyDisclosureInput(StrictSerializer):
    kind = serializers.ChoiceField(choices=("property_reading",))
    property_value = WikiRef()
    tick = ExactClock()


class EffectivePropertyDisclosureInput(StrictSerializer):
    kind = serializers.ChoiceField(choices=("effective_property_assessment",))
    subject_id = WikiRef()
    property_id = WikiRef()
    tick = ExactClock()
    expected_edit = ExactClock()


class TemporalDisclosureQuery(StrictSerializer):
    temporal_subject = WikiRef()
    offset = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK, default=0)


class TemporalDisclosureInput(StrictSerializer):
    kind = serializers.ChoiceField(choices=("temporal_assessment",))
    evaluation = WikiRef()
    snapshot = WikiRef()
    question = serializers.RegexField(r"^[0-9a-f]{64}$")
    order_ids = serializers.ListField(child=WikiRef(), max_length=32, default=list)
    coverage_ids = serializers.ListField(child=WikiRef(), max_length=32, default=list)


class PositionLessonDisclosureInput(StrictSerializer):
    work_id = WikiRef()
    position_question = serializers.IntegerField(min_value=0, max_value=7)
    order_ids = serializers.ListField(child=WikiRef(), max_length=32, default=list)
    coverage_ids = serializers.ListField(child=WikiRef(), max_length=32, default=list)


class ActorPositionLessonQuery(StrictSerializer):
    learned_by = serializers.IntegerField(min_value=0, max_value=MAX_CLOCK)


class RecordArtifactObservation(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_artifact_observation",))
    observer_id = WikiRef()
    source_kind = serializers.ChoiceField(choices=("definition_revision", "authority_definition", "quest_award", "grant_assessment",
        "property_value", "temporal_assessment", "effective_property_assessment", "unit_conversion_revision", "named_position_assessment"))
    source_id = WikiRef()
    learned_at = ExactClock()
    learning_source_id = WikiRef(required=False, allow_null=True)
    learning_note = TextField(max_length=500, allow_blank=True, default="")
    author_only = serializers.BooleanField(default=False)

    assessment_tick = ExactClock(required=False)
    about_tick = ExactClock(required=False)
    property_subject_id = WikiRef(required=False)
    disclosure_digest = serializers.RegexField(r"^[0-9a-f]{64}$", required=False)
    supersedes = WikiRef(required=False, allow_null=True)
    temporal_snapshot_id = WikiRef(required=False)
    temporal_question_id = serializers.RegexField(r"^[0-9a-f]{64}$", required=False)
    unit_position_lesson_id = WikiRef(required=False)
    disclosed_order_ids = serializers.ListField(child=WikiRef(), max_length=32, required=False)
    disclosed_coverage_ids = serializers.ListField(child=WikiRef(), max_length=32, required=False)
    position_question = serializers.IntegerField(min_value=0, max_value=7, required=False)

    def validate(self, attrs):
        temporal_fields = ("temporal_snapshot_id", "temporal_question_id", "disclosed_order_ids", "disclosed_coverage_ids")
        if "unit_position_lesson_id" in attrs:
            if (attrs["source_kind"] != "unit_conversion_revision" or "disclosure_digest" not in attrs
                    or any(key in attrs for key in (*temporal_fields, "position_question", "property_subject_id", "about_tick", "assessment_tick", "supersedes"))):
                raise serializers.ValidationError("Review the exact conversion and selected taught position together.")
            return attrs
        if attrs["source_kind"] == "named_position_assessment":
            if any(key not in attrs for key in ("position_question", "disclosure_digest")) or any(
                    key in attrs for key in ("temporal_snapshot_id", "temporal_question_id", "assessment_tick",
                                             "about_tick", "property_subject_id")):
                raise serializers.ValidationError("Review the exact captured named position before teaching it.")
            attrs.setdefault("disclosed_order_ids", [])
            attrs.setdefault("disclosed_coverage_ids", [])
            return attrs
        if "position_question" in attrs:
            raise serializers.ValidationError("A named position question applies only to a named-position lesson.")
        if attrs["source_kind"] == "effective_property_assessment":
            if (any(key not in attrs for key in ("property_subject_id", "about_tick", "disclosure_digest"))
                    or any(key in attrs for key in (*temporal_fields, "assessment_tick", "supersedes"))):
                raise serializers.ValidationError("Review the effective property assessment before disclosing it.")
            if attrs["about_tick"] > attrs["learned_at"]:
                raise serializers.ValidationError("An assessment cannot be learned before the time it describes.")
            return attrs
        if "property_subject_id" in attrs:
            raise serializers.ValidationError("A property subject applies only to an effective property assessment.")
        if attrs["source_kind"] == "authority_definition":
            if "disclosure_digest" not in attrs or any(key in attrs for key in (*temporal_fields, "about_tick", "assessment_tick", "supersedes")):
                raise serializers.ValidationError("Review the exact authority definition and disclosed lineage before teaching it.")
            return attrs
        if attrs["source_kind"] == "temporal_assessment":
            if any(key not in attrs for key in ("temporal_snapshot_id", "temporal_question_id", "disclosure_digest")):
                raise serializers.ValidationError("Review the exact saved temporal question and disclosed support before teaching it.")
            if "about_tick" in attrs or "assessment_tick" in attrs:
                raise serializers.ValidationError("The saved occurrence question and learning time stay separate; do not invent an assessment tick.")
            attrs.setdefault("disclosed_order_ids", [])
            attrs.setdefault("disclosed_coverage_ids", [])
            return attrs
        if any(key in attrs for key in temporal_fields):
            raise serializers.ValidationError("Temporal review fields apply only to temporal-assessment lessons.")
        if attrs["source_kind"] == "property_value":
            if "about_tick" not in attrs or "disclosure_digest" not in attrs:
                raise serializers.ValidationError("Review the exact dated property reading before teaching it.")
            if attrs["about_tick"] > attrs["learned_at"]:
                raise serializers.ValidationError("A reading cannot be learned before its observation time.")
            if "assessment_tick" in attrs or "supersedes" in attrs:
                raise serializers.ValidationError("Grant assessment fields do not apply to a property reading.")
            return attrs
        if "about_tick" in attrs:
            raise serializers.ValidationError("A point reading time applies only to property-value lessons.")
        if attrs["source_kind"] == "grant_assessment":
            if "assessment_tick" not in attrs or "disclosure_digest" not in attrs:
                raise serializers.ValidationError("Review the dated grant assessment before disclosing it.")
            if attrs["assessment_tick"] > attrs["learned_at"]:
                raise serializers.ValidationError("The grant assessment cannot be learned before its assessment time.")
        elif any(key in attrs for key in ("assessment_tick", "disclosure_digest", "supersedes")):
            raise serializers.ValidationError("Assessment review fields apply only to grant-assessment lessons.")
        return attrs


class CaptureSignal(StrictSerializer):
    op = serializers.ChoiceField(choices=("capture_signal",))
    sensor_id = WikiRef()
    about_tick = ExactClock()
    source_kind = serializers.ChoiceField(choices=("assertion", "claim", "sample"))
    source_id = WikiRef()
    sample = StateValue(required=False)

    def validate(self, data):
        if ("sample" in data) != (data["source_kind"] == "sample"):
            raise serializers.ValidationError("Supply a value only for an attributed sample.")
        return data


class DeliverSignal(StrictSerializer):
    op = serializers.ChoiceField(choices=("deliver_signal",))
    capture_id = WikiRef()
    link_id = WikiRef()
    observer_id = WikiRef()
    learned_at = ExactClock()
    transport = serializers.ChoiceField(choices=("at_dispatch", "through_receipt"))


class RecordObservation(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_observation",))
    learning_source_id = WikiRef(required=False, allow_null=True)
    observer_id = WikiRef()
    source_kind = serializers.ChoiceField(choices=("assertion", "claim"))
    source_id = WikiRef()
    learned_at = ExactClock()
    about_tick = ExactClock(required=False)
    learning_note = TextField(max_length=500, allow_blank=True, required=False)
    author_only = serializers.BooleanField(required=False)


class RecordEventReport(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_event_report",))
    event_id = WikiRef()
    observer_id = WikiRef()
    title = TextField(max_length=120)
    account = TextField(max_length=1500, allow_blank=True, default="")
    source = TextField(max_length=500, allow_blank=True, default="")
    learned_at = ExactClock()
    reported_tick = ExactClock(allow_null=True, default=None)
    earliest_tick = ExactClock(allow_null=True, default=None)
    latest_tick = ExactClock(allow_null=True, default=None)
    author_only = serializers.BooleanField(default=False)
    known_entry_ids = serializers.ListField(child=WikiRef(), max_length=40, default=list)


class CorrectEventReport(RecordEventReport):
    op = serializers.ChoiceField(choices=("correct_event_report",))
    report_id = WikiRef()


class RecordProposition(StateValue):
    op = serializers.ChoiceField(choices=("record_proposition",))
    holder_id = WikiRef()
    from_tick = ExactClock()
    until_tick = ExactClock(allow_null=True, default=None)
    about_tick = ExactClock(allow_null=True, required=False)
    evidence_id = WikiRef(allow_null=True, required=False)
    additional_evidence_ids = serializers.ListField(child=WikiRef(), max_length=40, required=False)
    confidence = serializers.DecimalField(
        max_digits=10, decimal_places=9, min_value=Decimal(0), max_value=Decimal(1), allow_null=True, required=False,
    )
    source = TextField(max_length=500, allow_blank=True, default="")

    def validate_confidence(self, value):
        return format(value.normalize(), "f") if value is not None else None


class CorrectProposition(RecordProposition):
    op = serializers.ChoiceField(choices=("correct_proposition",))
    proposition_id = WikiRef()


class ChangeBelief(RecordProposition):
    op = serializers.ChoiceField(choices=("change_belief",))
    previous_belief_id = WikiRef()
    until_tick = ExactClock(allow_null=True, required=False)
    author_only = serializers.BooleanField(required=False)


class CausalTermInput(StrictSerializer):
    phase = serializers.ChoiceField(choices=WikiCausalTerm.Phase.values)
    belief_id = WikiRef()


class RecordCausalAccount(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_causal_account",))
    holder_id = WikiRef()
    title = TextField(max_length=100)
    applicability = TextField(max_length=500, allow_blank=True, default="")
    citation_id = WikiRef(allow_null=True, required=False)
    from_tick = ExactClock()
    until_tick = ExactClock(allow_null=True, default=None)
    author_only = serializers.BooleanField(default=False)
    terms = CausalTermInput(many=True, allow_empty=False, max_length=40)


class CorrectCausalAccount(RecordCausalAccount):
    op = serializers.ChoiceField(choices=("correct_causal_account",))
    account_id = WikiRef()


class SetCalendar(StrictSerializer):
    op = serializers.ChoiceField(choices=("set_calendar",))
    days_per_year = serializers.IntegerField(allow_null=True, min_value=1, max_value=1_000_000)


class SaveLayout(StrictSerializer):
    op = serializers.ChoiceField(choices=("save_layout",))
    place_id = WikiRef()
    name = TextField(max_length=100)
    from_tick = ExactClock()
    left_cm = ExactInteger(min_value=-MAX_CLOCK, max_value=MAX_CLOCK)
    top_cm = ExactInteger(min_value=-MAX_CLOCK, max_value=MAX_CLOCK)
    width_cm = ExactInteger(min_value=1, max_value=MAX_CLOCK)
    height_cm = ExactInteger(min_value=1, max_value=MAX_CLOCK)


class SaveWaypoint(StrictSerializer):
    op = serializers.ChoiceField(choices=("save_waypoint",))
    place_id = WikiRef()
    name = TextField(max_length=100)
    from_tick = ExactClock()
    point_id = WikiRef(required=False)
    x_cm = ExactInteger(min_value=-MAX_CLOCK, max_value=MAX_CLOCK)
    y_cm = ExactInteger(min_value=-MAX_CLOCK, max_value=MAX_CLOCK)


class RecordPosition(StrictSerializer):
    op = serializers.ChoiceField(choices=("record_position",))
    subject_id = WikiRef()
    place_id = WikiRef()
    point_id = WikiRef()
    tick = ExactClock()
    source_id = WikiRef()
    occurrence_id = WikiRef(required=False)


class SaveConnection(StrictSerializer):
    op = serializers.ChoiceField(choices=("save_connection",))
    connection_id = WikiRef(required=False)
    name = TextField(max_length=100)
    from_place = WikiRef()
    from_point = WikiRef()
    to_place = WikiRef()
    to_point = WikiRef()
    from_tick = ExactClock()
    until_tick = ExactClock(allow_null=True, default=None)
    bidirectional = serializers.BooleanField(default=True)
    length_cm = ExactClock(allow_null=True, default=None)
    description = TextField(max_length=500, allow_blank=True, default="")
    source = TextField(max_length=500, allow_blank=True, default="")


class CreateImageMap(StrictSerializer):
    op = serializers.ChoiceField(choices=("create_image_map",))
    name = TextField(max_length=100)
    author_only = serializers.BooleanField(default=False)
    upload_id = WikiRef()
    policy = serializers.ChoiceField(choices=("strict", "flag"), required=False)


class AttachMapImage(StrictSerializer):
    op = serializers.ChoiceField(choices=("attach_map_image",))
    map_id = WikiRef()
    upload_id = WikiRef()


class MapCoordinate(serializers.FloatField):
    default_error_messages = {"invalid": "Provide a number from 0 to 1."}

    def to_internal_value(self, data):
        if type(data) not in (int, float) or not 0 <= data <= 1:
            self.fail("invalid")
        return float(data)


class SaveMapPin(StrictSerializer):
    op = serializers.ChoiceField(choices=("save_map_pin",))
    map_id = WikiRef()
    pin_id = WikiRef(required=False)
    label = TextField(max_length=100)
    place_id = WikiRef(allow_null=True, default=None)
    x = MapCoordinate()
    y = MapCoordinate()


class RemoveMapPin(StrictSerializer):
    op = serializers.ChoiceField(choices=("remove_map_pin",))
    map_id = WikiRef()
    pin_id = WikiRef()


class ApplyRetentionRepair(StrictSerializer):
    op = serializers.ChoiceField(choices=("apply_retention_repair",))
    version = serializers.JSONField()
    base_evaluation = WikiRef()
    edits = serializers.JSONField()
    replacement_checks = serializers.JSONField(required=False)
    source = serializers.JSONField(required=False)
    policy = serializers.ChoiceField(choices=("strict", "flag"))
    goal = serializers.ChoiceField(choices=("continuing_eligibility", "access_dependents"), default="continuing_eligibility")
    branch = WikiRef(required=False)

    def validate(self, value):
        from .wiki_rule_wire import retention_repair_validator, rule_validator, within_rule_shape_limits
        shape = {"expected_edit": 0, "command": value}
        version = value["version"]
        if version == 3:
            # Version 3 adds dated checks to the exact v2 edit vocabulary.
            if not within_rule_shape_limits(shape) or not rule_validator("ReplacementChecks").is_valid(value.get("replacement_checks")):
                raise serializers.ValidationError("Choose the replacement checks for this assignment.")
            shape["command"] = {key: item for key, item in value.items() if key != "replacement_checks"}
            shape["command"]["version"] = version = 2
        message = "RetentionRepairSaveV2" if version == 2 else "RetentionRepairSave"
        if version not in (1, 2) or not within_rule_shape_limits(shape) or not retention_repair_validator(message, version).is_valid(shape):
            raise serializers.ValidationError("Provide a supported versioned continuing-eligibility repair with typed edits.")
        return value


COMMANDS = {
    "apply_operational_repair": ApplyOperationalRepair,
    "apply_retention_repair": ApplyRetentionRepair,
    "record_canonical_history": RecordCanonicalHistory,
    "record_event_step": RecordEventStep,
    "record_event_order": RecordEventOrder,
    "record_history_coverage": RecordHistoryCoverage,
    "correct_event_boundary": CorrectEventBoundary,
    "rebuild_analysis_indexes": RebuildAnalysisIndexes,
    "restart_rule_discovery": RestartRuleDiscovery,
    "review_rule_candidate": ReviewRuleCandidate,
    "continue_rule_discovery": ContinueRuleDiscovery,
    "create_entry": CreateEntry,
    "rename_entry": RenameEntry,
    "set_variant_origin": SetVariantOrigin,
    "update_overview": UpdateOverview,
    "update_world_introduction": UpdateWorldIntroduction,
    "update_world_home": UpdateWorldHome,
    "set_discovery": SetDiscovery,
    "update_article_sections": UpdateArticleSections,
    "record_fact": RecordFact,
    "correct_fact": CorrectFact,
    "record_event": RecordEvent,
    "record_event_group": RecordEventGroup,
    "edit_event": EditEvent,
    "organize_event": OrganizeEvent,
    "correct_event_date": CorrectEvent,
    "record_claim": RecordClaim,
    "correct_claim": CorrectClaim,
    "record_observation": RecordObservation,
    "capture_signal": CaptureSignal,
    "deliver_signal": DeliverSignal,
    "record_artifact_observation": RecordArtifactObservation,
    "record_event_report": RecordEventReport,
    "correct_event_report": CorrectEventReport,
    "record_proposition": RecordProposition,
    "correct_proposition": CorrectProposition,
    "change_belief": ChangeBelief,
    "record_causal_account": RecordCausalAccount,
    "correct_causal_account": CorrectCausalAccount,
    "set_calendar": SetCalendar,
    "save_layout": SaveLayout,
    "save_waypoint": SaveWaypoint,
    "record_position": RecordPosition,
    "save_connection": SaveConnection,
    "create_image_map": CreateImageMap,
    "attach_map_image": AttachMapImage,
    "save_map_pin": SaveMapPin,
    "remove_map_pin": RemoveMapPin,
    "record_learned_ability": RecordLearnedAbility,
    "record_quest_award": RecordQuestAward,
    "record_rule_evaluation": RecordRuleEvaluation,
    "set_rule_policy": SetRulePolicy,
    "record_property_value": RecordPropertyValue,
    "record_property_modifier": RecordPropertyModifier,
    "save_unit_conversion": SaveUnitConversion,
    "record_response_evidence": RecordResponseEvidence,
    "record_ability_assignment": RecordAbilityAssignment,
    "correct_learned_ability": CorrectLearnedAbility,
}


class WikiWriteInput(StrictSerializer):
    expected_edit = ExactClock()
    command = serializers.JSONField()

    def to_internal_value(self, data):
        return super().to_internal_value(canonical_input(data))

    def validate_command(self, value):
        if not isinstance(value, dict) or not isinstance(value.get("op"), str):
            raise serializers.ValidationError("Choose a Wiki operation.")
        if value["op"] in ("save_definition_revision", "apply_repair", "review_association"):
            from .wiki_rule_wire import rule_validator, within_rule_shape_limits

            envelope = {"expected_edit": self.initial_data.get("expected_edit"), "command": value}
            if not within_rule_shape_limits(envelope) or not rule_validator("Save").is_valid(envelope):
                raise serializers.ValidationError("Provide a valid version 1 rule definition change.")
            if value["op"] == "review_association":
                return {"op": "review_rule_candidate", "candidate_id": value["proposal"], "decision": value["decision"],
                    "rationale": value["reason"], "review_version": value["version"], "review_bindings": value["bindings"],
                    **({"review_branch": value["branch"]} if "branch" in value else {})}
            return value
        serializer = COMMANDS.get(value["op"])
        if serializer is None:
            raise serializers.ValidationError("Choose a supported Wiki operation.")
        form = serializer(data=value)
        form.is_valid(raise_exception=True)
        return form.validated_data
