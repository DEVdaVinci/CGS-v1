"""Current reverse indexes over immutable Wiki analyses and potential reads."""

from uuid import UUID, uuid5
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from .models import (WikiAnalysisContext, WikiAnalysisDependency, WikiAssertion, WikiEntry,
    WikiEvent, WikiEventRulePlan, WikiGrantEvaluation, WikiLearnedAbility, WikiPropertyModifier, WikiPropertyValue,
    WikiResponseEvaluation, WikiRuleEvaluation, WikiRuleRevision)
from .wiki_rule_revisions import matches_rule_time
from .wiki_schema import ACTORS, DEFINITIONS, FIELDS
from .wiki_work_budget import charge_nodes


INDEX_VERSION = 2
MAX_DEPENDENCIES = 512
INHERITANCE = ("character_class", "species", "extra_class", "inherits_from")


def _overlap(query, start, end):
    query = query.filter(Q(until_tick__isnull=True) | Q(until_tick__gt=start))
    return query.filter(from_tick__lt=end) if end is not None else query


class Dependencies:
    def __init__(self, wiki):
        self.wiki = wiki
        self.rows = set()
        self.fallback_reason = ""
        self.ancestry = {}
        self.temporal = False
        self.temporal_events = set()

    def fallback(self, reason):
        self.rows = {("*", None, 0, None)}
        self.fallback_reason = reason[:500]

    def add(self, key, subject=None, start=0, end=None):
        if self.fallback_reason:
            return
        if end is not None and end <= start:
            return
        self.rows.add((key, str(subject) if subject is not None else None, start, end))
        if len(self.rows) > MAX_DEPENDENCIES:
            self.fallback("The potential read set exceeds the selective index profile; every canonical change rechecks this context.")

    def sources(self, entry, start=0, end=None):
        cache_key = str(entry.pk), start, end, self.temporal
        if cache_key in self.ancestry:
            return self.ancestry[cache_key]
        result = {str(entry.pk)}
        if entry.kind not in (*ACTORS, *DEFINITIONS):
            self.ancestry[cache_key] = result
            return result
        if entry.kind in ACTORS:
            for field in INHERITANCE[:3]:
                self.add("slot:" + field, entry.pk, start, end)
            query = WikiAssertion.objects.filter(entry=entry, field__in=INHERITANCE[:3])
            pending = self.references(query if self.temporal else _overlap(query, start, end))
        else:
            pending = {str(entry.pk)}
        visited = set()
        while pending and not self.fallback_reason:
            current = set(map(str, WikiEntry.objects.filter(wiki=self.wiki, kind__in=DEFINITIONS, pk__in=pending).values_list("pk", flat=True)))
            current -= visited
            if not current:
                break
            visited.update(current); result.update(current)
            for identity in current:
                self.add("slot:inherits_from", identity, start, end)
            query = WikiAssertion.objects.filter(entry_id__in=current, field="inherits_from")
            pending = self.references(query if self.temporal else _overlap(query, start, end)) - visited
        self.ancestry[cache_key] = result
        return result

    def references(self, query):
        values = list(query.values_list("value", flat=True)[:MAX_DEPENDENCIES + 1])
        if len(values) > MAX_DEPENDENCIES:
            self.fallback("An inheritance reference read exceeds the selective index profile; retain conservative invalidation.")
            return set()
        return set(values)

    def field(self, subject, field, start, end):
        if self.fallback_reason:
            return
        if self.temporal:
            start, end = 0, None
        self.add("slot:" + field, subject, start, end)
        definition = FIELDS.get(field)
        if definition and definition.inherited:
            if subject is None:
                for link in INHERITANCE:
                    self.add("slot:" + link, None, start, end)
            else:
                entry = WikiEntry.objects.filter(wiki=self.wiki, pk=subject).first()
                if entry:
                    for identity in self.sources(entry, start, end):
                        self.add("slot:" + field, identity, start, end)

    def addresses(self, node, bindings):
        if node["kind"] == "role":
            return bindings.get(node["name"], [None])
        if node["kind"] == "const" and node["value"]["kind"] == "ref":
            return [node["value"]["ref"]["id"]]
        return [None]

    def definition(self, definition, bindings, start, end, depth=0):
        from .wiki_mechanisms import roots
        if depth > 32:
            self.fallback("Nested mechanism dependencies exceed the selective profile.")
            return
        for root in roots(definition):
            self.tree(root, bindings, start, end, depth)
        for stage in definition.get("stages", []):
            self.mechanism(stage["mechanism_revision"], stage["inputs"], bindings, start, end, depth)

    def mechanism(self, identity, inputs, bindings, start, end, depth):
        revision = WikiRuleRevision.objects.filter(pk=identity, family__entry__wiki=self.wiki).first()
        if revision is None:
            self.fallback("A mechanism dependency requires its compatible definition reader.")
            return
        self.add("definition-family:" + str(revision.family_id))
        child = {name: self.addresses(value, bindings) for name, value in inputs.items()}
        self.definition(revision.definition, child, start, end, depth + 1)

    def tree(self, node, bindings, start, end, depth=0):
        pending = [node]
        while pending and not self.fallback_reason:
            current = pending.pop()
            charge_nodes()
            if current["kind"] != "call":
                continue
            operator, values = current["operator"], current["bindings"]
            if operator == "O13" and "occurrence" in values:
                identities = self.addresses(values["occurrence"], bindings)
                if None in identities:
                    self.fallback("An occurrence selector requires its compatible bound address.")
                    return
                self.temporal = True
                self.temporal_events.update(identities)
            if operator == "O08" and "unit_version" in values:
                self.add("unit-rate-target:" + values["unit_version"]["value"]["value"])
            if operator == "O24" and "definition" in values:
                self.mechanism(values["definition"]["value"]["ref"]["id"],
                    {key: value for key, value in values.items() if key not in ("definition", "output")}, bindings, start, end, depth)
            if operator in ("O02", "O07", "O16", "O17", "O18", "O19", "O20", "O21"):
                default = {"kind": "role", "name": "holder"}
                subject = values.get("payer", default) if operator == "O16" else values.get("source", default) if operator in ("O19", "O20") else values.get("subject", default)
                field = "resource_amount" if operator == "O16" else "located_in" if operator == "O21" else values["relation" if operator in ("O19", "O20") else "field"]["value"]["value"]
                subjects = self.addresses(subject, bindings)
                for identity in subjects:
                    self.field(identity, field, start, end)
                if operator in ("O19", "O21"):
                    self.field(None, field, start, end)  # Potential cycle path.
            pending.extend(current["args"]); pending.extend(current["bindings"].values())


def _grant_dependencies(deps, grant, phase):
    from .wiki_rule_eligibility import compile_rating_requirements
    from .wiki_authority_definitions import AUTHORITY_REGISTRY
    if WikiRuleRevision.objects.filter(family__entry=grant.ability, definition__purpose=phase,
            definition__registry=AUTHORITY_REGISTRY).exists():
        from .wiki_authority_inventory import potential_authority_dependencies
        revisions = list(WikiRuleRevision.objects.filter(family__entry=grant.ability,
            definition__purpose=phase).order_by("family_id", "revision")[:513])
        if len(revisions) > 512:
            deps.fallback("The mixed qualification revision inventory exceeds its selective profile.")
            return
        deps.temporal = True
        deps.add(f"definition-entry:{grant.ability_id}:{phase}")
        deps.add("grant:" + str(grant.pk))
        primary = [row for row in revisions if row.definition["registry"] == AUTHORITY_REGISTRY]
        potential_authority_dependencies(deps, primary, {"holder": [str(grant.character_id)]})
        for row in revisions:
            if row.definition["registry"] == AUTHORITY_REGISTRY:
                continue
            deps.add("definition-family:" + str(row.family_id))
            plan = compile_rating_requirements(row.definition["expression"])
            if plan.conditions:
                deps.field(grant.character_id, "actual_rating", 0, None)
            if plan.quest_issuer:
                deps.add(f"quest:{grant.ability_id}:{plan.quest_issuer[0]}", grant.character_id, 0, None)
        return
    from .wiki_temporal_grants import grant_needs_history
    if grant_needs_history(grant, phase, grant.learned_at if phase == "acquisition" else None):
        deps.temporal = True
    deps.add(f"definition-entry:{grant.ability_id}:{phase}")
    deps.add("grant:" + str(grant.pk))
    start, end = grant.learned_at, grant.learned_at + 1 if phase == "acquisition" else grant.ended_at
    revisions = list(WikiRuleRevision.objects.filter(family__entry=grant.ability,
        definition__purpose=phase).select_related("family").order_by("family_id", "-revision")[:513])
    if len(revisions) > 512:
        deps.fallback("More definition revisions remain than the selective index profile supports.")
        return
    selected = set()
    for row in revisions:
        deps.add("definition-family:" + str(row.family_id))
        if phase == "acquisition":
            if row.family_id in selected or not matches_rule_time(row.definition["effective"]["terms"], start):
                continue
            selected.add(row.family_id)
        plan = compile_rating_requirements(row.definition["expression"])
        if plan.conditions:
            deps.field(grant.character_id, "actual_rating", start, end)
        if plan.quest_issuer:
            deps.add(f"quest:{grant.ability_id}:{plan.quest_issuer[0]}", grant.character_id, start, end)


def _operational_dependencies(deps, check):
    from .wiki_continuity import REGISTRY, continuity_dependencies
    if check.revision.definition["registry"] == REGISTRY:
        return continuity_dependencies(deps, check)
    from .wiki_authority_definitions import AUTHORITY_REGISTRY
    if check.revision.definition["registry"] == AUTHORITY_REGISTRY:
        from .wiki_authority_inventory import potential_authority_dependencies
        from .wiki_temporal_dependencies import captured_addresses
        primary = list(check.revision.family.revisions.order_by("revision")[:513])
        if len(primary) > 512:
            deps.fallback("The authority question lineage exceeds its selective profile.")
            return
        potential_authority_dependencies(deps, primary, {"subject": [str(check.subject_id)]})
        for snapshot in check.snapshots:
            captured_addresses(deps, snapshot)
        return
    from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1
    if (check.revision.definition["registry"] == TEMPORAL_REGISTRY_V1 or
            any(row.get("kind") == "canonical_temporal_expression_snapshot" for row in check.snapshots)):
        deps.temporal = True
    deps.add("definition-family:" + str(check.revision.family_id))
    revisions = list(check.revision.family.revisions.order_by("-revision")[:513])
    if len(revisions) > 512:
        deps.fallback("More operational revisions remain than the selective index profile supports.")
        return
    selected = revisions if deps.temporal else [next(
        (row for row in revisions if matches_rule_time(row.definition["effective"]["terms"], check.tick)), revisions[0])]
    start, end = (0, None) if deps.temporal else (check.tick, check.tick + 1)
    if deps.temporal and check.occurrence_id:
        deps.temporal_events.add(str(check.occurrence_id))
    # Rebuilding an older database must compile the governing plan as well as
    # retain its recorded reads, even when the cached evaluation pins an older law.
    bindings = {"subject": [str(check.subject_id)]}
    from .wiki_temporal_dependencies import captured_addresses
    for snapshot in check.snapshots:
        if snapshot.get("kind") == "canonical_temporal_expression_snapshot":
            if snapshot.get("version") not in (1, 2, 3, 4):
                raise ValueError("Retain the compatible temporal dependency reader.")
            captured_addresses(deps, snapshot)
            bindings.update({key: [value["id"]] for key, value in snapshot.get("bindings", {}).items()
                             if isinstance(value, dict) and "id" in value})
    for revision in selected:
        deps.tree(revision.definition["expression"], bindings, start, end)
    slot_reads = [read for read in check.dependencies if "field" in read]
    for read in slot_reads:
        deps.field(read["subject"]["id"], read["field"], start, end)
    for read in check.dependencies:
        conversion = read.get("unit_conversion")
        if conversion and conversion.get("events"):
            deps.temporal = True
            deps.temporal_events.update(conversion["events"])
    for snapshot in check.snapshots:
        if "entry_id" not in snapshot:
            continue
        for read in slot_reads:
            deps.field(snapshot["entry_id"], read["field"], start, end)


def _response_dependencies(deps, check):
    from .wiki_responses import heads, metadata, reference, selected
    tick = check.tick
    emission = selected(deps.wiki.pk, check.emission.family.entry_id, "emission", tick)
    definition = emission.definition
    if check.result.get("temporal_history"):
        deps.temporal = True
    stimulus = reference(definition, "stimulus", "stimulus")
    deps.add(f"definition-entry:{emission.family.entry_id}:emission")
    deps.add(f"definition-entry:{stimulus}:stimulus")
    deps.add("response-library:" + stimulus)
    deps.add(f"interception:{emission.family.entry_id}:{stimulus}")
    deps.add("meta:name", emission.family.entry_id)
    if metadata(definition, "distribution", "text")["value"] == "zone":
        deps.add("zone:" + reference(definition, "zone", "place"), None, tick, tick + 1)
    subjects = {contact["receiver"]["id"] for contact in check.result.get("contacts", [])}
    subjects.update(row["contact"]["receiver"]["id"] for row in check.result.get("possible_contacts", []))
    for row in check.result.get("position_assessments", []):
        deps.field(row["subject"]["id"], "located_in", tick, tick + 1)
    for row in heads(deps.wiki.pk, "response", tick):
        if reference(row.definition, "stimulus", "stimulus") != stimulus:
            continue
        deps.add(f"definition-entry:{row.family.entry_id}:response")
        deps.add("meta:name", row.family.entry_id)
        properties = {reference(row.definition, "output", "property")}
        pending = list(row.definition["expression"]["args"])
        while pending:
            node = pending.pop()
            if node["kind"] != "call":
                continue
            if node["operator"] == "O02":
                properties.add(node["bindings"]["qualifier"]["value"]["ref"]["id"])
            pending.extend(node["args"]); pending.extend(node["bindings"].values())
        for property_id in properties:
            deps.add(f"definition-entry:{property_id}:property")
            for subject in subjects:
                deps.add("property:" + property_id, subject, tick, tick + 1)
    for read in check.result.get("inputs", []):
        deps.add("property:" + read["property_id"], read["subject"]["id"], tick, tick + 1)
        for identity, fields in read.get("property_source_fields", {}).items():
            deps.add("property:" + read["property_id"], identity, tick, tick + 1)
            for field in fields:
                deps.field(identity, field, tick, tick + 1)
        for evidence in read.get("evidence", []):
            deps.add("meta:name", evidence["source_id"])
        for evidence in read.get("modifier_evidence", []):
            deps.add("meta:name", evidence["source_id"])
            for condition in evidence.get("conditions", []):
                deps.field(condition["subject"], condition["field"], tick, tick + 1)


def _event_dependencies(deps, event):
    from .wiki_discovery import _event_roles, _plans, input_expressions, scope_metadata
    roles = _event_roles(event)
    plans = list(_plans(event, roles)[:513])
    if len(plans) > 512:
        deps.fallback("More potentially matching event plans remain than the selective index profile supports.")
        return
    start, end = (event.tick, event.tick + 1) if event.tick is not None else (0, None)
    for plan in plans:
        deps.add("definition-family:" + str(plan.revision.family_id))
        deps.add("definition-family:" + str(plan.rule_family_id))
        _, mapping, _, _ = scope_metadata(plan.revision.definition)
        bindings = {name: [str(entry.pk) for entry in roles.get(role, [])] for name, role in mapping.items()}
        deps.tree(plan.revision.definition["expression"]["args"][0], bindings, start, end)
        for expression in input_expressions(plan.revision.definition).values():
            deps.tree(expression, bindings, start, end)
        revisions = list(plan.rule_family.revisions.order_by("-revision")[:513])
        if len(revisions) > 512:
            deps.fallback("More event rule revisions remain than the selective index profile supports.")
            return
        for row in revisions:
            deps.definition(row.definition, bindings, start, end)
            phase = row.definition["purpose"]
            if phase in ("acquisition", "retention"):
                from .wiki_rule_eligibility import compile_rating_requirements
                requirements = compile_rating_requirements(row.definition["expression"])
                for holder in bindings.get("holder", []):
                    if requirements.quest_issuer:
                        deps.add(f"quest:{row.definition['entry']}:{requirements.quest_issuer[0]}", holder, start, end)
            if phase == "use":
                ability = row.definition["entry"]
                for phase in ("acquisition", "retention"):
                    deps.add(f"definition-entry:{ability}:{phase}")
                for holder in bindings.get("holder", []):
                    deps.add("grant-holder:" + ability, holder)
                grants = list(WikiLearnedAbility.objects.filter(ability_id=ability,
                    character_id__in=bindings.get("holder", [])).select_related("ability", "character")[:513])
                if len(grants) > 512:
                    deps.fallback("More use grants remain than the selective index profile supports.")
                    return
                for grant in grants:
                    for phase in ("acquisition", "retention"):
                        _grant_dependencies(deps, grant, phase)
    for row in event.rule_associations.filter(active=True):
        deps.add("definition-family:" + str(row.family_id))


def compute_dependencies(wiki, consumer, record):
    deps = Dependencies(wiki)
    try:
        if consumer in ("acquisition", "retention"):
            _grant_dependencies(deps, record, consumer)
        elif consumer == "operational":
            _operational_dependencies(deps, record)
        elif consumer == "response":
            _response_dependencies(deps, record)
        elif consumer == "event":
            _event_dependencies(deps, record)
        else:
            raise ValueError("Unknown analysis consumer.")
        if deps.temporal and not deps.fallback_reason:
            from .wiki_temporal import TemporalProfileExceeded
            from .wiki_temporal_dependencies import compile_temporal_dependencies
            try:
                compile_temporal_dependencies(deps)
            except TemporalProfileExceeded as error:
                deps.fallback("The potential temporal inventory exceeds its selective profile: " + str(error))
    except (ValueError, KeyError, TypeError, AttributeError, ValidationError) as error:
        deps.fallback("The stored profile needs conservative invalidation: " + str(error))
    subjects = {subject for _, subject, _, _ in deps.rows if subject is not None}
    try:
        available = not subjects or WikiEntry.objects.filter(wiki=wiki, pk__in=subjects).count() == len(subjects)
    except ValidationError:
        available = False
    if not available:
        deps.fallback("A stored read references an unavailable subject; retain conservative invalidation without a cross-world index link.")
    return deps


def context_snapshot(wiki, consumer, record):
    identity = record.check_id if consumer in ("operational", "response") else record.pk
    evaluation = record.pk if consumer in ("operational", "response") else None
    if consumer == "acquisition":
        evaluation = record.evaluations.order_by("-source_edit").values_list("pk", flat=True).first()
    elif consumer == "retention":
        evaluation = record.retention_evaluations.order_by("-source_edit", "from_tick").values_list("pk", flat=True).first()
    elif consumer == "event":
        evaluation = record.discovery_runs.order_by("-source_edit").values_list("pk", flat=True).first()
    deps = compute_dependencies(wiki, consumer, record)
    return {"consumer": consumer, "identity": identity, "evaluation": evaluation, "dependencies": deps}


def publish_snapshot(wiki, snapshot, source_edit):
    """Caller holds the world's canonical write lock and transaction."""
    consumer, identity, evaluation, deps = (snapshot[key] for key in ("consumer", "identity", "evaluation", "dependencies"))
    context, _ = WikiAnalysisContext.all_objects.update_or_create(wiki=wiki, consumer=consumer, identity=identity,
        source_edit=source_edit, publication=None,
        defaults={"evaluation_id": evaluation, "fallback_reason": deps.fallback_reason, "index_generation": wiki.analysis_generation},
        create_defaults={"id": uuid5(UUID(str(wiki.pk)), consumer + ":" + str(identity) + ":" + str(source_edit)),
            "source_edit": source_edit, "evaluation_id": evaluation, "fallback_reason": deps.fallback_reason,
            "index_generation": wiki.analysis_generation})
    WikiAnalysisDependency.all_objects.filter(context=context).delete()
    WikiAnalysisDependency.objects.bulk_create([WikiAnalysisDependency(context=context, wiki=wiki, key=key,
        subject_id=subject, from_tick=start, until_tick=end) for key, subject, start, end in deps.rows])
    return context


def publish_context(wiki, consumer, record):
    return publish_snapshot(wiki, context_snapshot(wiki, consumer, record), wiki.edit_counter + 1)


def retention_sources(wiki, grant):
    deps = Dependencies(wiki)
    result = deps.sources(grant.character, grant.learned_at, grant.ended_at)
    return None if deps.fallback_reason else result


def before_change(wiki, command):
    entries = {str(command[key]) for key in ("entry_id", "subject_id") if command.get(key)}
    entries.update(str(change["entry_id"]) for change in command.get("changes", []))
    entries.update(edit["subject"]["id"] for edit in command.get("edits", []) if edit["subject"]["kind"] in WikiEntry.Kind.values)
    if command["op"] == "apply_operational_repair":
        entries.update(str(identity) for identity in WikiAssertion.objects.filter(entry__wiki=wiki,
            pk__in=[row["assertion_id"] for row in command["measurements"]]).values_list("entry_id", flat=True))
    fact = WikiAssertion.objects.filter(entry__wiki=wiki, pk=command.get("assertion_id")).first() if command.get("assertion_id") else None
    if fact:
        entries.add(str(fact.entry_id))
    if command["op"] == "correct_event_date":
        entries.update(str(identity) for identity in WikiAssertion.objects.filter(Q(opened_by_id=command["event_id"]) |
            Q(closed_by_id=command["event_id"]), entry__wiki=wiki).values_list("entry_id", flat=True))
    previous = WikiRuleRevision.objects.filter(pk=command.get("supersedes"), family__entry__wiki=wiki).first() if command["op"] == "save_definition_revision" and command.get("supersedes") else None
    property_value = None
    property_models = {"record_property_value": WikiPropertyValue, "record_property_modifier": WikiPropertyModifier}
    if command["op"] in property_models and command.get("supersedes"):
        property_value = property_models[command["op"]].objects.filter(pk=command["supersedes"], subject__wiki=wiki).first()
    temporal_events = set()
    if command["op"] == "record_event_order" and command.get("revision_id"):
        from .models import WikiEventOrderEvidence
        previous_order = WikiEventOrderEvidence.objects.filter(wiki=wiki, pk=command["revision_id"]).first()
        if previous_order is not None:
            temporal_events.update((str(previous_order.before_id), str(previous_order.after_id)))
    locations = set(WikiAssertion.objects.filter(entry__wiki=wiki, entry_id__in=entries, field="located_in").values_list("value", flat=True))
    return {"entries": entries, "fact": (fact.from_tick, fact.until_tick) if fact else None,
        "previous_definition": previous.definition if previous else None,
        "property": (property_value.from_tick, property_value.until_tick) if property_value else None, "locations": locations,
        "temporal_events": temporal_events}


def _scope_events(wiki, definition):
    from .wiki_discovery import DIRECT_SCOPE_KINDS, scope_metadata
    family, _, matches, kinds = scope_metadata(definition)
    if kinds == DIRECT_SCOPE_KINDS:
        return WikiEvent.objects.none().values("pk")
    events = WikiEvent.objects.filter(wiki=wiki, node_kind__in=kinds)
    for role, members in matches.items():
        for member in members:
            identity = member["ref"]["id"]
            if role == "used_ability":
                events = events.filter(ability_id=identity)
            elif role == "ability_actor":
                events = events.filter(performed_by_id=identity)
            else:
                events = events.filter(links__role=role, links__entry_id=identity)
    return WikiEvent.objects.filter(wiki=wiki).exclude(node_kind="group").filter(
        Q(pk__in=events.values("pk")) | Q(rule_associations__family_id=family, rule_associations__active=True)).values("pk")


class Impact:
    def __init__(self, wiki, command, affected, record_id, before):
        self.wiki, self.command = wiki, command
        self.forced_events = Q(pk__in=[])
        self.forced_grants = set()
        op, changes = command["op"], []
        def add(key, subject=None, start=0, end=None):
            changes.append((key, str(subject) if subject else None, start, end))
        interval = (command["from_tick"], command.get("until_tick")) if op == "record_fact" else (0, None)
        if op == "correct_fact" and before["fact"]:
            # An occurrence-backed start has no numeric lower bound to compare.
            # Keep conservative invalidation until its shared temporal index
            # can express that scope; never use zero as the assertion's date.
            if before["fact"][0] is not None:
                interval = min(before["fact"][0], command.get("from_tick", before["fact"][0])), before["fact"][1]
        for subject, field in affected:
            add("slot:" + field, subject, *interval)
        if any(field == "located_in" for _, field in affected):
            entries = [subject for subject, field in affected if field == "located_in"]
            zones = before["locations"] | set(WikiAssertion.objects.filter(entry_id__in=entries, field="located_in").values_list("value", flat=True))
            for zone in zones:
                add("zone:" + zone, None, *interval)
        if op == "rename_entry":
            add("meta:name", command["entry_id"])
        if op in ("record_property_value", "record_property_modifier"):
            old = before["property"]
            start, end = command["from_tick"], command["until_tick"]
            add("property:" + command["property_id"], command["subject_id"], start, end)
            if old:
                add("property:" + command["property_id"], command["subject_id"], *old)
        if op == "save_unit_conversion":
            add("unit-rate-target:" + command["to_unit_id"])
        if op == "record_quest_award":
            add(f"quest:{command['ability_id']}:{command['issuer_id']}", command["holder_id"], command["from_tick"], command.get("until_tick"))
        if op == "save_definition_revision":
            definition = command["definition"]
            add("definition-family:" + definition["family"])
            if command["supersedes"] is None or definition["purpose"] in ("property", "stimulus", "response", "emission", "interception"):
                add(f"definition-entry:{definition['entry']}:{definition['purpose']}")
            definitions = [item for item in (before["previous_definition"], definition) if item]
            from .wiki_authority_definitions import AUTHORITY_REGISTRY, MODIFIER_PERMISSIONS, literal_ref
            from .wiki_authority_inventory import AUTHORITY_TARGET_PREFIX
            targets = {literal_ref(item["expression"]["bindings"]["target"])["id"] for item in definitions
                if item["registry"] == AUTHORITY_REGISTRY and item["expression"].get("operator") in MODIFIER_PERMISSIONS}
            if targets:
                for family in WikiRuleRevision.objects.filter(pk__in=targets, family__entry__wiki=wiki).values_list("family_id", flat=True).distinct():
                    add(AUTHORITY_TARGET_PREFIX + str(family))
            for item in definitions:
                bindings = item["expression"].get("bindings", {})
                if item["purpose"] == "response":
                    add("response-library:" + bindings["stimulus"]["value"]["ref"]["id"])
                elif item["purpose"] == "interception":
                    add("interception:" + bindings["emitter"]["value"]["ref"]["id"] + ":" + bindings["stimulus"]["value"]["ref"]["id"])
                elif item["purpose"] == "discovery":
                    self.forced_events |= Q(pk__in=_scope_events(wiki, item))
            plans = list(WikiEventRulePlan.objects.filter(wiki=wiki, rule_family_id=definition["family"]).select_related("revision")[:513])
            if len(plans) > 512:
                self.forced_events |= ~Q(node_kind="group")
            else:
                for plan in plans:
                    self.forced_events |= Q(pk__in=_scope_events(wiki, plan.revision.definition))
        if op in ("record_learned_ability", "correct_learned_ability"):
            self.forced_grants.add(str(command.get("learned_ability_id", record_id)))
        if op in ("apply_repair", "apply_retention_repair"):
            from .models import WikiRetentionEvaluation
            model = WikiGrantEvaluation if op == "apply_repair" else WikiRetentionEvaluation
            grant = model.objects.get(pk=command["base_evaluation"]).grant_id
            self.forced_grants.add(str(grant))
        for grant in WikiLearnedAbility.objects.filter(pk__in=self.forced_grants):
            add("grant:" + str(grant.pk))
            add("grant-holder:" + str(grant.ability_id), grant.character_id)
        if op in ("record_event", "edit_event", "correct_event_date", "organize_event", "restart_rule_discovery"):
            self.forced_events |= Q(pk=command.get("event_id", record_id))
        if op == "review_rule_candidate":
            from .models import WikiRuleAssociationReview
            self.forced_events |= Q(rule_reviews__pk=record_id)
        from .wiki_temporal_dependencies import EVENT_PREFIX, TEMPORAL_INDEX_MARKER
        temporal_events = set(before.get("temporal_events", ()))
        if op in ("record_event", "edit_event", "correct_event_date"):
            identity = command.get("event_id", record_id)
            if identity is not None:
                temporal_events.add(str(identity))
        if op == "record_event_order":
            temporal_events.update((str(command["before_id"]), str(command["after_id"])))
        for identity in temporal_events:
            add(EVENT_PREFIX + identity)
        canonical = op not in ("record_rule_evaluation", "record_response_evidence", "continue_rule_discovery", "restart_rule_discovery", "rebuild_analysis_indexes", "review_rule_candidate")
        self.legacy = wiki.analysis_index_version != INDEX_VERSION and bool(changes or canonical)
        query = Q(key="*") if canonical else Q(pk__in=[])
        precise = WikiAnalysisDependency.objects.filter(wiki=wiki, context_id=OuterRef("context_id"), key=TEMPORAL_INDEX_MARKER)
        date_or_order = op in ("edit_event", "correct_event_date", "record_event_order")
        for key, subject, start, end in changes:
            match = Q(key=key, subject_id=subject) | Q(key=key, subject__isnull=True)
            if date_or_order and key.startswith(("slot:", "zone:")):
                # Older contexts retain their broad field fallback. Only a
                # complete marked inventory may use occurrence selection.
                match &= ~Exists(precise)
            match &= Q(until_tick__isnull=True) | Q(until_tick__gt=start)
            if end is not None:
                match &= Q(from_tick__lt=end)
            query |= match
        self.selected = WikiAnalysisDependency.objects.filter(query, wiki=wiki) if not self.legacy else None

    def identities(self, *consumers):
        if self.legacy:
            return None
        return self.selected.filter(context__consumer__in=consumers).values("context__identity").distinct()

    def grants(self, query):
        selected = self.identities("acquisition", "retention")
        return query if selected is None else query.filter(Q(pk__in=selected) | Q(pk__in=self.forced_grants))

    def events(self, query):
        selected = self.identities("event")
        return query if selected is None else query.filter(self.forced_events | Q(pk__in=selected)).distinct()
