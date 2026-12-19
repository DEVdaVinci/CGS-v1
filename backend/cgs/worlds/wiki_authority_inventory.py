"""Bounded incoming-instrument and explicit issuing-family capture."""
from .models import WikiRuleRevision
from .wiki_authority_definitions import AUTHORITY_REGISTRY, MODIFIER_PERMISSIONS, class_scope, issued_tick, literal_ref
from .wiki_work_budget import charge_nodes


AUTHORITY_TARGET_PREFIX = "authority-target-family:"
AUTHORITY_INDEX_MARKER = "authority:potential.v1"


def capture_instrument_inventory(wiki, visible, primary, *, limit, exceeded):
    records = {str(row.pk): row for row in primary}
    expanded_targets, loaded_families = set(), set()
    base = WikiRuleRevision.objects.filter(family__entry__wiki=wiki, source_edit__lte=visible)
    instruments = base.filter(definition__registry=AUTHORITY_REGISTRY, definition__purpose="instrument")
    def retain(rows):
        for row in rows:
            charge_nodes()
            records[str(row.pk)] = row
            if len(records) > limit:
                raise exceeded("The connected authority revision inventory exceeds this provider profile.")
    while True:
        before = len(records), len(loaded_families), len(expanded_targets)
        targets = set(records) - expanded_targets
        families = set()
        if targets:
            incoming = list(instruments.filter(definition__expression__operator__in=tuple(MODIFIER_PERMISSIONS),
                definition__expression__bindings__target__value__ref__id__in=sorted(targets))
                .order_by("family_id").values_list("family_id", flat=True).distinct()[:limit + 1])
            if len(incoming) > limit:
                raise exceeded("The incoming modifier family inventory exceeds this provider profile.")
            families.update(map(str, incoming))
            expanded_targets.update(targets)
        references = set()
        for row in records.values():
            charge_nodes()
            if row.definition["registry"] != AUTHORITY_REGISTRY:
                continue
            metadata = row.definition["expression"]["bindings"]
            if row.definition["purpose"] == "instrument":
                families.add(str(row.family_id))
                if "authority" in metadata:
                    families.add(literal_ref(metadata["authority"], "definition_family")["id"])
                references.update(literal_ref(metadata[name])["id"] for name in ("target", "preferred") if name in metadata)
            elif row.definition.get("format_version") == 6 and "adoption_authority" in metadata:
                families.add(literal_ref(metadata["adoption_authority"], "definition_family")["id"])
                references.add(literal_ref(metadata["adoption_target"], "definition_revision")["id"])
        pending_families = families - loaded_families
        if pending_families:
            retain(instruments.filter(family_id__in=pending_families).order_by("pk")[:limit + 1])
            loaded_families.update(pending_families)
        missing = references - set(records)
        if missing:
            retain(base.filter(pk__in=missing).order_by("pk")[:limit + 1])
        if before == (len(records), len(loaded_families), len(expanded_targets)):
            break
    rows = [records[key] for key in sorted(records)]
    return rows, [row for row in rows if row.definition["registry"] == AUTHORITY_REGISTRY and row.definition["purpose"] == "instrument"]


def potential_authority_dependencies(deps, primary, bindings):
    """Compile potential predicates and subscribe even without an issued waiver."""
    from django.db import connection
    from .wiki_temporal_source import temporal_visible_source
    deps.temporal = True
    visible = temporal_visible_source(deps.wiki.pk, deps.wiki.edit_counter, nested=connection.in_atomic_block)
    rows, unused = capture_instrument_inventory(deps.wiki, visible, primary, limit=512, exceeded=ValueError)
    for row in rows:
        deps.add("definition-family:" + str(row.family_id))
        deps.add(AUTHORITY_TARGET_PREFIX + str(row.family_id))
        deps.definition(row.definition, bindings, 0, None)
        if scope := class_scope(row.definition):
            field, target = scope
            for subject in bindings.get(next(iter(row.definition["roles"])), [None]):
                deps.field(subject, field, 0, None)
            deps.add("meta:name", target["id"])
        for term in row.definition["effective"]["terms"]:
            if term["kind"] == "relative":
                deps.temporal_events.add(term["event"])
        metadata = row.definition["expression"].get("bindings", {})
        if "occurrence" in metadata:
            deps.temporal_events.add(literal_ref(metadata["occurrence"], "occurrence")["id"])
        if row.definition["purpose"] == "instrument":
            issuance = issued_tick(metadata["issued_at"])
            if isinstance(issuance, dict):
                deps.temporal_events.add(issuance["id"])
        elif row.definition.get("format_version") == 6 and "adopted_at" in metadata:
            adoption = issued_tick(metadata["adopted_at"])
            if isinstance(adoption, dict):
                deps.temporal_events.add(adoption["id"])
    if not deps.fallback_reason:
        deps.add(AUTHORITY_INDEX_MARKER)
