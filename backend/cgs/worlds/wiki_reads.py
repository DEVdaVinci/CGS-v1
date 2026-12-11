from collections import Counter, defaultdict, deque

from django.db import transaction
from django.db.models import Exists, Func, OuterRef, Prefetch, Q, Subquery, TextField
from django.db.models.functions import Cast

from cgs.api import CgsError, resource_unavailable

from .drafts import _scoped_read
from .models import (
    WikiAbilityAssignment, WikiAssertion, WikiClaim, WikiDiscovery, WikiEntry, WikiEvent, WikiEventLink, WikiEventReport, WikiFinding,
    WikiGrantEvaluation, WikiRetentionEvaluation, WikiLearnedAbility, WikiMapImage, WikiObservation, WikiRepairApplication, WikiRuleEvaluation, WikiRuleRevision, WikiWorld,
)
from .wiki import at_tick, can_edit, value_slot, visible_unit, wiki_access
from .wiki_events import event_bounds
from .wiki_layouts import place_layout, position_authoring, route_choices
from .wiki_maps import describe_image_map
from .wiki_operational_rules import OPERATIONAL_PURPOSES
from .wiki_rule_revisions import latest_ability_rules
from .wiki_retention import describe_retention
from .wiki_responses import describe_library
from .wiki_records import (
    causal_accounts_for, derived_age, effective_values, family_links, incoming_links, observation_visible, propositions_for,
)
from .wiki_schema import ACTORS, FIELDS, NONLIVING, RELATIONSHIPS, SPATIAL


RELATIONSHIP_FIELDS = tuple(
    field.key for field in FIELDS.values()
    if field.target_kinds and field.section in (RELATIONSHIPS, SPATIAL)
)


def _describe_entry(entry, *, author=False):
    data = {"id": str(entry.pk), "name": entry.name, "kind": entry.kind}
    if author:
        data["author_only"] = entry.author_only
    return data


def _describe_catalog(directory, entries):
    # Catalog membership is independent of a selected time. Keep legacy facts
    # authoritative for their dates, and surface ambiguous classifications for review.
    legacy_items = directory.filter(kind=WikiEntry.Kind.ITEM, catalog_type="")
    classifications = defaultdict(set)
    for entry_id, value in WikiAssertion.objects.filter(
        entry_id__in=legacy_items.values("pk"), field="item_type",
    ).order_by().values_list("entry_id", "value").distinct():
        classifications[entry_id].add(value if isinstance(value, str) else None)

    result = {}
    for entry in entries:
        data = _describe_entry(entry, author=True)
        item_types = classifications.get(entry.pk, ())
        if entry.catalog_type or item_types == {"Vehicle"}:
            data["catalog_type"] = entry.catalog_type or WikiEntry.CatalogType.VEHICLE
        elif "Vehicle" in item_types:
            data["classification_needs_review"] = True
        result[data["id"]] = data
    return result


def search_wiki(world_id, account_id, query):
    from .search_text import normalized_query, searchable_text

    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id, writing=True)
        query = normalized_query(query)
        if not query:
            return {"entries": []}
        alias_text = Func("value", template="(%(expressions)s #>> '{}')", output_field=TextField())
        matches = {"entry_id": OuterRef("pk"), "field": "alias"}
        assertions = WikiAssertion.objects.filter(**matches).alias(alias_text=searchable_text(alias_text)).filter(alias_text__icontains=query)
        claims = WikiClaim.objects.filter(**matches).alias(alias_text=searchable_text(alias_text)).filter(alias_text__icontains=query)
        directory = WikiEntry.objects.filter(wiki_id=world_id).alias(
            search_name=searchable_text("name"), search_identity=Cast("id", TextField())).filter(
            Q(search_name__icontains=query)
            | Q(search_identity__startswith=query)
            | Exists(assertions)
            | Exists(claims)
        ).order_by("name", "id")
        return {"entries": list(_describe_catalog(directory, list(directory)).values())}


def _world_home(wiki):
    if wiki is None:
        return {"introduction": "", "cover_map_id": None, "featured": []}
    directory = WikiEntry.objects.filter(wiki=wiki, author_only=False, pk__in=wiki.featured_entry_ids)
    featured = _describe_catalog(directory, list(directory))
    cover = WikiMapImage.objects.filter(wiki=wiki, entry_id=wiki.cover_map_id, entry__author_only=False).first()
    return {
        "introduction": wiki.introduction,
        "cover_map_id": str(cover.entry_id) if cover else None,
        "featured": [featured[key] for key in wiki.featured_entry_ids if key in featured],
    }


def read_wiki_home(world_id, account_id):
    with transaction.atomic():
        _scoped_read()
        membership = wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.filter(world_id=world_id).first()
        return {**_world_home(wiki), "can_edit": can_edit(membership)}


def _visible_event_reports(observer, at, *, captured_at=None):
    query = WikiEventReport.objects.filter(
        event__wiki_id=observer.wiki_id, observer=observer, learned_at__lte=at, author_only=False,
    )
    return query.filter(created_at__lte=captured_at) if captured_at is not None else query


def _known_entries(observer, at, *, captured_at=None):
    from .wiki_artifact_knowledge import eligible_artifacts
    from .wiki_actor_evidence import eligible_observations
    discoveries = WikiDiscovery.objects.filter(observer=observer, learned_at__lte=at, subject__author_only=False, subject__wiki_id=observer.wiki_id)
    if captured_at is not None:
        discoveries = discoveries.filter(created_at__lte=captured_at)
    explicit = discoveries.values_list("subject_id", flat=True)
    known = {str(observer.pk), *(str(subject) for subject in explicit)}
    disclosed = _visible_event_reports(observer, at, captured_at=captured_at).filter(
        known_entries__wiki_id=observer.wiki_id, known_entries__author_only=False,
    ).values_list("known_entries__pk", flat=True)
    known.update(str(entry_id) for entry_id in disclosed)
    # A recorded observation can establish identity as well as a value. Admit
    # the evidence only when every identity it names is eligible for projection.
    evidence = []
    observations = eligible_observations(observer, at, captured_at=captured_at).select_related("assertion", "claim").only("id", "observer_id", "value", "learned_at", "created_at", "author_only",
        "assertion_id", "claim_id", "assertion__entry_id", "assertion__field", "assertion__qualifier_id", "assertion__author_only",
        "claim__entry_id", "claim__field", "claim__qualifier_id", "claim__speaker_id", "claim__author_only")
    for observation in observations:
        source = observation.assertion or observation.claim
        if source.author_only:
            continue
        identities = {str(source.entry_id)}
        if observation.claim_id and source.speaker_id:
            identities.add(str(source.speaker_id))
        if source.qualifier_id:
            identities.add(str(source.qualifier_id))
        if FIELDS[source.field].target_kinds:
            identities.add(str(observation.value))
        evidence.append(identities)
    candidates = set().union(*evidence)
    if candidates:
        allowed = {
            str(pk) for pk in WikiEntry.objects.filter(
                wiki_id=observer.wiki_id, pk__in=candidates, author_only=False,
            ).values_list("pk", flat=True)
        }
        for identities in evidence:
            if identities <= allowed:
                known.update(identities)
    lessons = eligible_artifacts(observer, at, captured_at=captured_at).values_list("public_refs", flat=True).iterator(chunk_size=100)
    for identities in lessons:
        known.update(identities)
    from django.conf import settings
    if settings.WIKI_SIGNAL_WRITES:
        from .wiki_signals import eligible_samples
        samples = eligible_samples(observer, at, captured_at=captured_at)
        for identities in samples.values_list("capture__snapshot__refs", flat=True).iterator(chunk_size=100):
            known.update(identities)
    return known


def _id(value):
    return str(value) if value is not None else None


def _authored_unit_pin(record):
    from .wiki_unit_declarations import authored_unit_field

    if not authored_unit_field(record.field):
        return {}
    if record.unit_version_id:
        return {"unit_version_id": str(record.unit_version_id)}
    if record.unit_is_intrinsic:
        return {}
    return {"unit_review_required": True}


def _serialize_assertion(fact):
    return {
        "id": str(fact.pk), "field": fact.field, "value": fact.value,
        "unit": fact.recorded_unit, **_authored_unit_pin(fact),
        "from_tick": fact.from_tick, "until_tick": fact.until_tick, "source": fact.source,
        "citation_id": _id(fact.citation_id),
        "author_only": fact.author_only, "event_id": _id(fact.opened_by_id),
        "qualifier_id": _id(fact.qualifier_id),
    }


def _serialize_claim(claim):
    data = {
        "id": str(claim.pk), "field": claim.field, "value": claim.value,
        "unit": claim.recorded_unit, **_authored_unit_pin(claim),
        "tick": claim.tick, "speaker_id": _id(claim.speaker_id),
        "date_precision": claim.date_precision, "start_tick": claim.start_tick, "end_tick": claim.end_tick,
        "source": claim.source, "citation_id": _id(claim.citation_id), "author_only": claim.author_only,
        "qualifier_id": _id(claim.qualifier_id),
    }
    if claim.anchor_event_id:
        data["anchor_event_id"] = str(claim.anchor_event_id)
    citations = [str(entry.pk) for entry in claim.additional_citations.all() if entry.pk != claim.citation_id]
    if citations:
        data["additional_citation_ids"] = citations
    return data


def _observations_about(entry):
    return WikiObservation.objects.filter(
        Q(assertion__entry=entry) | Q(claim__entry=entry) | Q(observer=entry)
    ).select_related("assertion", "claim", "claim__speaker", "unit_source").order_by("learned_at", "id")


def _serialize_observation(observation, *, author=False, visible_ids=()):
    source = observation.assertion or observation.claim
    evidence = {
        "id": str(observation.pk), "field": source.field, "value": observation.value,
        "unit": observation.recorded_unit if author else visible_unit(observation),
        "about_tick": observation.about_tick, "learned_at": observation.learned_at,
        "observer_id": str(observation.observer_id),
        "source_kind": "claim" if observation.claim_id else "assertion",
        "entry_id": str(source.entry_id), "qualifier_id": _id(source.qualifier_id),
    }
    if observation.claim_id and source.speaker_id:
        evidence["speaker_id"] = str(observation.claim.speaker_id)
    if observation.learning_note:
        evidence["learning_note"] = observation.learning_note
    learning_source = _id(observation.learning_source_id)
    if learning_source and (author or learning_source in visible_ids):
        evidence["learning_source_id"] = learning_source
    if author:
        evidence["source_id"] = str(source.pk)
        if observation.author_only:
            evidence["author_only"] = True
    return evidence


def _serialize_event_report(report, *, author):
    data = {
        "id": str(report.pk), "observer_id": str(report.observer_id), "title": report.title,
        "account": report.account, "source": report.source, "learned_at": report.learned_at,
        "reported_tick": report.reported_tick, "earliest_tick": report.earliest_tick, "latest_tick": report.latest_tick,
        "known_entry_ids": sorted(str(entry.pk) for entry in report.known_entries.all()
                                  if entry.wiki_id == report.observer.wiki_id and (author or not entry.author_only)),
    }
    if author:
        data.update(event_id=str(report.event_id), author_only=report.author_only)
    return data


def _last_sightings(entry, at, observations):
    if at is None or entry.kind not in (*ACTORS, "item"):
        return []
    latest = {}
    sightings = []
    for observation in observations:
        when = observation["about_tick"]
        if (observation["field"] != "located_in" or observation["entry_id"] != str(entry.pk)
                or when is None or when > at or observation["learned_at"] > at):
            continue
        observer = observation["observer_id"]
        latest[observer] = max(when, latest.get(observer, when))
        sightings.append(observation)
    return sorted(
        (item for item in sightings if item["about_tick"] == latest[item["observer_id"]]),
        key=lambda item: (-item["about_tick"], item["observer_id"], item["id"]),
    )


def _event_outline(event):
    bounds = event_bounds(event)
    return {
        "id": str(event.pk), "tick": event.tick, "node_kind": event.node_kind,
        "date_precision": event.date_precision,
        "parent_id": _id(event.parent_id), "sort_order": event.sort_order,
        "start_tick": event.start_tick, "end_tick": event.end_tick,
        "display_start": bounds[0] if bounds else None, "display_end": bounds[1] if bounds else None,
    }


def _serialize_events(query, outline=None):
    from .wiki_discovery import describe_event_discovery
    events = query.prefetch_related(
        Prefetch("links", queryset=WikiEventLink.objects.order_by("role", "entry__name", "entry_id")),
        Prefetch("opened_assertions", queryset=WikiAssertion.objects.order_by("entry__name", "field", "id")),
        Prefetch("closed_assertions", queryset=WikiAssertion.objects.order_by("entry__name", "field", "id")),
        "cross_references", "cause_events",
        Prefetch("cause_assertions", queryset=WikiAssertion.objects.order_by("entry__name", "field", "from_tick", "id")),
    ).order_by("tick", "id")
    events = list(events)
    boundaries = defaultdict(list)
    if events:
        from .models import WikiAssertionEventBoundary
        from .wiki_temporal_reads import _current
        visible = WikiWorld.objects.get(pk=events[0].wiki_id).edit_counter
        for row in _current(WikiAssertionEventBoundary, "assertion_id", visible,
                assertion__entry__wiki_id=events[0].wiki_id).filter(active=True, event_id__in=[event.pk for event in events])\
                .select_related("assertion"):
            boundaries[row.event_id].append(row.assertion)
    records = []
    for event in events:
        records.append({
            **(_event_outline(event) if outline is None else outline[str(event.pk)]),
            "name": event.name,
            **({"significance": event.significance} if event.significance else {}),
            "source": event.source, "citation_id": _id(event.citation_id),
            "description": event.description, "summary": event.summary, "method": event.method,
            "cross_reference_ids": [str(target.pk) for target in event.cross_references.all()],
            "cause_event_ids": [str(target.pk) for target in event.cause_events.all()],
            "cause_state": [
                {**_serialize_assertion(fact), "entry_id": str(fact.entry_id)} for fact in event.cause_assertions.all()
            ],
            "links": [{"entry_id": str(link.entry_id), "role": link.role} for link in event.links.all()],
            "ability_use": (
                {"ability_id": str(event.ability_id), "actor_id": str(event.performed_by_id)}
                if event.ability_id else None
            ),
            "changes": _event_effects(event, boundaries[event.pk]),
            "rule_discovery": describe_event_discovery(event),
        })
    if outline is None:
        _derive_group_dates(records)
    return records


def _effect_slot(fact):
    return fact.entry_id, fact.field, *value_slot(fact.field, fact.qualifier_id, fact.value)


def _event_effects(event, boundary_assertions=()):
    closed = {_effect_slot(fact): fact for fact in event.closed_assertions.all()}
    closed.update({_effect_slot(fact): fact for fact in boundary_assertions})
    boundary_ids = {fact.pk for fact in boundary_assertions}
    result = []
    for fact in event.opened_assertions.all():
        previous = closed.pop(_effect_slot(fact), None)
        result.append({
            "id": str(fact.pk), "entry_id": str(fact.entry_id), "field": fact.field,
            "qualifier_id": _id(fact.qualifier_id), "value": fact.value,
            "unit": fact.recorded_unit, "previous_unit": previous.recorded_unit if previous else None,
            "previous_value": previous.value if previous else None,
            **({"intent": "canonical_history"} if fact.from_tick is None or (previous and previous.pk in boundary_ids) else {}),
        })
    for fact in closed.values():
        result.append({
            "id": str(fact.pk), "entry_id": str(fact.entry_id), "field": fact.field,
            "qualifier_id": _id(fact.qualifier_id), "value": None, "previous_value": fact.value,
            "unit": None, "previous_unit": fact.recorded_unit,
            **({"intent": "canonical_history"} if fact.pk in boundary_ids else {}),
        })
    return result


def _derive_group_dates(records):
    nodes = {node["id"]: node for node in records}
    children = Counter(node["parent_id"] for node in records)
    pending = deque(node for node in records if not children[node["id"]])
    while pending:
        node = pending.popleft()
        parent = nodes.get(node["parent_id"])
        if parent is None:
            continue
        if parent["start_tick"] is None and node["display_start"] is not None:
            if parent["display_start"] is None:
                parent["display_start"], parent["display_end"] = node["display_start"], node["display_end"]
            else:
                parent["display_start"] = min(parent["display_start"], node["display_start"])
                parent["display_end"] = max(parent["display_end"], node["display_end"])
        children[parent["id"]] -= 1
        if children[parent["id"]] == 0:
            pending.append(parent)


def _place_contents(place, at):
    locations = at_tick(WikiAssertion.objects.filter(entry__wiki_id=place.wiki_id, field="located_in"), at)
    here = locations.filter(value=str(place.pk)).values("entry_id")
    elsewhere = locations.exclude(value=str(place.pk)).values("entry_id")
    entries = WikiEntry.objects.filter(pk__in=here).exclude(pk__in=elsewhere).exclude(kind="group").order_by("name", "id")
    return [_describe_entry(item, author=True) for item in entries]


def _place_context(place, at):
    parents = at_tick(WikiAssertion.objects.filter(entry__wiki_id=place.wiki_id, field="located_in"), at)
    ancestors = []
    seen = {str(place.pk)}
    current = place
    review = False
    while True:
        candidates = list(parents.filter(entry=current).order_by().values_list("value", flat=True).distinct()[:2])
        if not candidates:
            break
        if len(candidates) > 1 or candidates[0] in seen:
            review = True
            break
        current = WikiEntry.objects.filter(wiki_id=place.wiki_id, kind="place", pk=candidates[0]).first()
        if current is None:
            review = True
            break
        ancestors.append(current)
        seen.add(str(current.pk))
    path = [str(entry.pk) for entry in reversed(ancestors)]
    scoped_territories = at_tick(WikiAssertion.objects.filter(
        entry_id__in=path, field="territory",
    ), at).order_by("entry_id", "value").values_list("entry_id", "value").distinct()
    territories_by_place = defaultdict(list)
    for entry_id, territory_id in scoped_territories:
        territories_by_place[str(entry_id)].append(territory_id)
    return {
        "place_path": path, "place_path_needs_review": review,
        "enclosing_territories": [
            {"place_id": entry_id, "territory_id": territory_id}
            for entry_id in path for territory_id in territories_by_place[entry_id]
        ],
    }


def _learned_abilities(character, at):
    from .wiki_grant_evidence import article_grant_phases
    from .wiki_rule_history import HISTORY_PAGE_SIZE
    from .wiki_retention_repair_history import history_page, repair_schema_available
    wiki = WikiWorld.objects.get(pk=character.wiki_id)
    base = wiki.edit_counter
    retention_repairs_available = repair_schema_available()
    latest_retention = WikiRetentionEvaluation.objects.filter(grant_id=OuterRef("pk"), source_edit__lte=base).order_by("-source_edit", "from_tick", "id")
    rules = WikiRuleRevision.objects.filter(family__entry_id=OuterRef("ability_id"), source_edit__lte=base)
    abilities = list(WikiLearnedAbility.objects.filter(character=character, learned_at__lte=at).annotate(
        current_retention_source=Subquery(latest_retention.values("source_edit")[:1]),
        current_retention_id=Subquery(latest_retention.values("id")[:1]),
        acquisition_required=Exists(rules.filter(definition__purpose="acquisition")),
        retention_required=Exists(rules.filter(definition__purpose="retention")),
    ).prefetch_related(
        Prefetch("evaluations", queryset=WikiGrantEvaluation.objects.filter(source_edit__lte=base).order_by("-source_edit", "id")[:HISTORY_PAGE_SIZE + 1], to_attr="history_acquisition"),
        Prefetch("assignments", queryset=WikiAbilityAssignment.objects.order_by("tick", "pk")),
        Prefetch("retention_evaluations", queryset=WikiRetentionEvaluation.objects.filter(source_edit__lte=base,
            from_tick__lte=at).filter(Q(until_tick__isnull=True) | Q(until_tick__gt=at)).order_by("-source_edit", "id")[:HISTORY_PAGE_SIZE + 1], to_attr="history_retention"),
    ).order_by("ability__name", "id"))
    current = article_grant_phases(wiki, abilities)
    return [
        {
            "id": str(item.pk), "ability_id": str(item.ability_id), "learned_at": item.learned_at, "source": item.source,
            "ended_at": item.ended_at,
            "retention_repair_history": history_page(item, base, available=retention_repairs_available),
            "current_acquisition": current[item.pk, "acquisition"],
            "current_retention": current[item.pk, "retention"],
            "repairs": [{"id": str(repair.pk), "source_edit": repair.source_edit, "receipt_id": str(repair.receipt_id),
                         "base_evaluation_id": str(repair.base_evaluation_id),
                         "successor_evaluation_id": str(repair.successor_evaluation_id),
                         "source_id": str(repair.source_id) if repair.source_id else None,
                         "edits": repair.edits, "policy": repair.policy,
                         **({"replacement_checks": repair.before_state[-1]["checks"]}
                            if repair.before_state and repair.before_state[-1].get("kind") == "replacement_checks" else {}),
                         **({"operational_goals": [{key: goal[key] for key in ("before", "after", "status")}
                             for goal in repair.before_state[0]["checks"]]}
                            if repair.before_state and repair.before_state[0].get("kind") == "operational_goals" else {}),
                         **{"feasibility_review": {"complete": group["complete"],
                             "checks": [{key: goal[key] for key in ("before", "after", "status")} for goal in group["checks"]]}
                            for group in repair.before_state if group["kind"] == "mandatory_rating_checks"}}
                        for repair in WikiRepairApplication.objects.filter(base_evaluation__grant=item).order_by("source_edit")],
            "assignments": [
                {"id": str(assignment.pk), "name": assignment.name, "tick": assignment.tick, "required": assignment.required,
                 "cancelled": assignment.cancelled}
                for assignment in item.assignments.all()
            ],
            "evaluations": [
                {
                    "id": str(evaluation.pk), "source_edit": evaluation.source_edit,
                    "learned_at": evaluation.learned_at, "source": evaluation.source,
                    "status": evaluation.status, "rules": evaluation.rules,
                    "temporal_proof_id": str(evaluation.temporal_proof_id) if evaluation.temporal_proof_id else None,
                }
                for evaluation in item.history_acquisition[:HISTORY_PAGE_SIZE]
            ],
            "retention_evaluations": [
                describe_retention(evaluation)
                for evaluation in item.history_retention[:HISTORY_PAGE_SIZE]
            ],
            "evaluation_history_pages": {phase: {"kind": "evaluation_history_page", "version": 1,
                "base_edit": base, "more": len(rows) > HISTORY_PAGE_SIZE,
                "next_after": str(rows[HISTORY_PAGE_SIZE - 1].pk) if len(rows) > HISTORY_PAGE_SIZE else None}
                for phase, rows in (("acquisition", item.history_acquisition), ("retention", item.history_retention))},
        }
        for item in abilities
    ]


def _article_events(entry):
    world_events = WikiEvent.objects.filter(wiki_id=entry.wiki_id)
    linked = world_events.filter(
        Q(opened_assertions__entry=entry) | Q(closed_assertions__entry=entry)
        | Q(assertion_boundaries__assertion__entry=entry)
        | Q(links__entry=entry) | Q(ability=entry) | Q(performed_by=entry) | Q(cause_assertions__entry=entry)
        | Q(anchored_claims__entry=entry)
    ).distinct()
    direct = {str(event_id) for event_id in linked.values_list("id", flat=True)}
    if not direct:
        return [], []
    nodes = [_event_outline(event) for event in world_events.only(
        "tick", "node_kind", "date_precision", "parent_id", "sort_order", "start_tick", "end_tick",
    )]
    _derive_group_dates(nodes)
    outline = {node["id"]: node for node in nodes}
    include = direct.copy()
    for event_id in direct:
        parent = outline[event_id]["parent_id"]
        while parent is not None and parent not in include:
            include.add(parent)
            parent = outline[parent]["parent_id"]
    records = _serialize_events(world_events.filter(pk__in=include), outline)
    return (
        [event for event in records if event["id"] in direct],
        [event for event in records if event["id"] not in direct],
    )


def _relationship_history(entry):
    matches = Q(entry=entry) | Q(value=str(entry.pk))
    filters = {"entry__wiki_id": entry.wiki_id, "field__in": RELATIONSHIP_FIELDS}
    history = []
    for model, start, end in ((WikiAssertion, "from_tick", "until_tick"), (WikiClaim, "start_tick", "end_tick")):
        is_claim = model is WikiClaim
        fields = ["id", "entry_id", "field", "value", "qualifier_id", "citation_id", start, end]
        if is_claim:
            fields += ["tick", "anchor_event_id"]
        records = model.objects.filter(matches, **filters).order_by(start, "field", "id").values(*fields)
        for record in records:
            outgoing = record["entry_id"] == entry.pk
            history.append({
                "id": str(record["id"]), "field": record["field"], "outgoing": outgoing,
                "other_id": record["value"] if outgoing else str(record["entry_id"]),
                "qualifier_id": _id(record["qualifier_id"]), "citation_id": _id(record["citation_id"]),
                "kind": "claim" if is_claim else "fact", "start": record[start], "end": record[end],
                "tick": record.get("tick"), "anchor_event_id": _id(record.get("anchor_event_id")),
            })
    return history


def _author_article(entry, at, identity, account_id):
    from .wiki_temporal_work import profile_error
    from .wiki_temporal import TemporalProfileExceeded
    from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, work_budget
    try:
        with work_budget(WorkBudget(profile())):
            return _author_article_body(entry, at, identity, account_id)
    except TemporalProfileExceeded as error:
        raise profile_error(error) from error
    except WorkBudgetExceeded as error:
        raise CgsError(503, "WIKI_READ_UNFINISHED",
                       f"The article exceeded its shared {error.boundary} budget. Narrow the question and retry; no conclusion was returned.") from error


def _author_article_body(entry, at, identity, account_id):
    from .models import WikiArtifactObservation
    from .wiki_artifact_knowledge import artifact_metadata
    facts = list(WikiAssertion.objects.filter(entry=entry).order_by("field", "from_tick", "id"))
    claims = WikiClaim.objects.filter(entry=entry).prefetch_related(Prefetch(
        "additional_citations", queryset=WikiEntry.objects.order_by("name", "id"),
    )).order_by("tick", "id")
    events, event_ancestors = _article_events(entry)
    findings = list(WikiFinding.objects.filter(entry=entry, resolved_at_edit__isnull=True).order_by("from_tick", "id"))
    evidence = {record_id for finding in findings if finding.details for record_id in finding.record_ids}
    linked_assertions = {
        str(record_id): (str(owner), field)
        for record_id, owner, field in WikiAssertion.objects.filter(
            entry__wiki_id=entry.wiki_id, pk__in=evidence,
        ).values_list("id", "entry_id", "field")
    }
    observations = [_serialize_observation(item, author=True) for item in _observations_about(entry)]
    article = {
        "entry": identity,
        "overview": entry.overview,
        "sections": entry.article_sections,
        "discoveries": [
            {"observer_id": str(item.observer_id), "learned_at": item.learned_at, "source": item.source}
            for item in WikiDiscovery.objects.filter(subject=entry).order_by("learned_at", "id")
        ],
        "assertions": [_serialize_assertion(fact) for fact in facts],
        "claims": [_serialize_claim(claim) for claim in claims],
        "events": events,
        "event_ancestors": event_ancestors,
        "observations": observations,
        "last_sightings": _last_sightings(entry, at, observations),
        "findings": [
            {
                "id": str(finding.pk), "code": finding.code, "field": finding.field,
                "record_ids": finding.record_ids, "from_tick": finding.from_tick, "until_tick": finding.until_tick,
                **({
                    "details": finding.details,
                    "record_entries": {record_id: linked_assertions[record_id][0] for record_id in finding.record_ids
                                       if record_id in linked_assertions},
                    "record_fields": {record_id: linked_assertions[record_id][1] for record_id in finding.record_ids
                                      if record_id in linked_assertions},
                } if finding.details else {}),
            }
            for finding in findings
        ],
    }
    if entry.kind == WikiEntry.Kind.ABILITY:
        article["acquisition_rules"] = latest_ability_rules(entry, "acquisition")
        article["retention_rules"] = latest_ability_rules(entry, "retention")
        article["activation_rules"] = latest_ability_rules(entry, "use")
    article["operational_rules"] = [revision for purpose in OPERATIONAL_PURPOSES for revision in latest_ability_rules(entry, purpose)]
    article["mechanism_rules"] = latest_ability_rules(entry, "mechanism")
    if entry.kind in ACTORS:
        lessons = WikiArtifactObservation.objects.filter(observer=entry).order_by("learned_at", "id")
        if at is not None:
            lessons = lessons.filter(learned_at__lte=at)
        article["artifact_knowledge"], article["more_artifact_knowledge"] = artifact_metadata(lessons, author=True)
    from .wiki_mechanisms import nodes, roots
    mechanism_ids = set()
    for revision in [*article["mechanism_rules"], *article.get("activation_rules", [])]:
        definition = revision["definition"]
        if definition.get("format_version") != 2:
            continue
        mechanism_ids.update(stage["mechanism_revision"] for stage in definition.get("stages", []))
        mechanism_ids.update(node["value"]["ref"]["id"] for root in roots(definition) for node in nodes(root)
            if node["kind"] == "const" and node["value"]["kind"] == "ref" and node["value"]["ref"]["kind"] == "definition_revision")
    article["mechanism_dependencies"] = [{"id": str(row.pk), "revision": row.revision, "definition": row.definition}
        for row in WikiRuleRevision.objects.filter(pk__in=mechanism_ids, family__entry__wiki_id=entry.wiki_id)]
    article["discovery_scopes"] = latest_ability_rules(entry, "discovery")
    article["library_definitions"] = [row for row in describe_library(entry.wiki_id) if row["definition"]["entry"] == str(entry.pk)]
    from .wiki_rule_history import response_history_page
    history = response_history_page(entry.wiki_id, entry.pk, WikiWorld.objects.get(pk=entry.wiki_id).edit_counter)
    article["response_history"] = history["history"]
    article["response_history_page"] = {key: value for key, value in history.items() if key != "history"}
    from .models import WikiPropertyValue
    article["property_values"] = [{"id": str(row.pk), "property_id": str(row.property_id), "value": row.value,
        "from_tick": row.from_tick, "until_tick": row.until_tick, "source_id": str(row.source_id),
        "author_only": row.author_only, "supersedes": str(row.supersedes_id) if row.supersedes_id else None,
        "replaced": hasattr(row, "successor")} for row in WikiPropertyValue.objects.filter(subject=entry)
        .select_related("successor").order_by("from_tick", "id")]
    from django.conf import settings
    if settings.WIKI_SIGNAL_WRITES:
        from .wiki_signals import author_signals
        article["signals"] = author_signals(entry)
    if settings.WIKI_PROPERTY_POLICY_WRITES:
        from .wiki_property_modifier_history import modifier_article_projection
        article["property_modifiers"], article["property_modifiers_history"] = modifier_article_projection(
            entry, history["base_edit"])
    from .wiki_rule_history import operational_article_history
    article["rule_evaluations"], article["rule_evaluations_page"] = operational_article_history(entry, history["base_edit"])
    if entry.kind == WikiEntry.Kind.GROUP:
        article["legacy_location_review"] = any(fact.field == "located_in" for fact in facts)
    if entry.kind == WikiEntry.Kind.MAP:
        image_map = describe_image_map(entry)
        if image_map is not None:
            article["image_map"] = image_map
    if entry.kind in ACTORS:
        article["variant_of_id"] = str(entry.variant_of_id) if entry.variant_of_id else None
        article["variant_ids"] = [
            str(entry_id) for entry_id in entry.variants.filter(wiki_id=entry.wiki_id, kind__in=ACTORS)
            .order_by("name", "id").values_list("id", flat=True)
        ]
    if settings.WIKI_POSITION_WRITES:
        article["route_choices"] = route_choices(entry)
        revisions = [row["id"] for row in (*article["mechanism_rules"], *article.get("activation_rules", []))]
        if revisions:
            from .models import WikiRuleWork
            from django.db.models import F, Window
            from django.db.models.functions import RowNumber
            saved = WikiRuleWork.objects.filter(wiki_id=entry.wiki_id, principal_id=account_id,
                kind="preview_rule", state="complete", payload__request__definition__kind="saved",
                payload__request__definition__revision__in=revisions,
                payload__request__frame__perspective__kind="canon").exclude(payload__has_key="actor_scope")
            saved = saved.annotate(rank=Window(RowNumber(), partition_by=[F("payload__request__definition__revision")],
                order_by=[F("created_at").desc(), F("pk").desc()])).filter(rank__lte=10).order_by("-created_at", "-pk")
            article["recent_proposals"] = [{"id": str(pk), "edit": edit, "revision": revision, "tick": tick}
                for pk, edit, revision, tick in saved.values_list("pk", "source_edit",
                    "payload__request__definition__revision", "payload__request__frame__time__terms__0__tick")]
    if at is None:
        article["relationship_history"] = _relationship_history(entry)
        return article
    from .wiki_temporal_consumers import dated_author_state
    state = dated_author_state(entry, account_id, history["base_edit"], at)
    values = state["values"]
    if settings.WIKI_POSITION_WRITES and entry.kind in FIELDS["located_in"].kinds:
        article["position_history"] = position_authoring(entry, at, values)
    article.update(values=values, propositions=propositions_for(entry, at),
                   incoming_links=state.get("incoming_links") if "incoming_links" in state else incoming_links(entry, at))
    if entry.kind in ACTORS:
        article["learned_abilities"] = _learned_abilities(entry, at)
        article["quest_awards"] = [
            {"id": str(award.pk), "ability_id": str(award.ability_id), "issuer_id": str(award.issuer_id),
             "source_id": str(award.source_id), "from_tick": award.from_tick, "until_tick": award.until_tick}
            for award in at_tick(entry.received_quest_awards.all(), at).order_by("from_tick", "id")
        ]
        article["family"] = state["family"] if "family" in state else family_links(entry, facts, at)
        article["causal_accounts"] = causal_accounts_for(entry, at)
    if entry.kind in (*ACTORS, *NONLIVING, "species"):
        article["age_years"] = derived_age(entry, values, at)
    if entry.kind == WikiEntry.Kind.PLACE:
        contents = ([_describe_entry(item, author=True) for item in WikiEntry.objects.filter(
            wiki_id=entry.wiki_id, pk__in=state["_content_ids"]).exclude(kind="group").order_by("name", "id")]
            if "_content_ids" in state else _place_contents(entry, at))
        article["contents"] = contents
        article["parts"] = [item for item in contents if item["kind"] == "place"]
        article["occupants"] = [item for item in contents if item["kind"] != "place"]
        article["layout"] = place_layout(entry, at)
        if "place_assessment" not in state:
            article.update(_place_context(entry, at))
    article.update({key: value for key, value in state.items() if key != "_content_ids"})
    return article


def read_artifact_knowledge(world_id, account_id, entry_id, at=None, view_as=None, offset=0, occurrences=False):
    from .models import WikiArtifactObservation
    from .wiki_actor_evidence import known_entries_for
    from .wiki_artifact_knowledge import artifact_metadata, eligible_artifacts
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        entries = WikiEntry.objects.filter(wiki_id=world_id, pk=entry_id, kind__in=ACTORS)
        if occurrences:
            if at is None:
                raise resource_unavailable()
            entries = entries.filter(author_only=False)
        if view_as is not None:
            if str(view_as) != str(entry_id) or at is None:
                raise resource_unavailable()
            entries = entries.filter(author_only=False)
        entry = entries.first()
        if entry is None:
            raise resource_unavailable()
        if occurrences:
            from .wiki_actor_temporal import known_occurrences
            return known_occurrences(entry, at, offset=offset)
        if view_as is not None:
            query = eligible_artifacts(entry, at)
            sources = list(query.values_list("learning_source_id", flat=True)[offset:offset + 101])
            available = known_entries_for(entry, at, [str(identity) for identity in sources if identity])
        else:
            query = WikiArtifactObservation.objects.filter(observer=entry).order_by("learned_at", "id")
            if at is not None:
                query = query.filter(learned_at__lte=at)
            available = ()
        rows, more = artifact_metadata(query, author=view_as is None, available=available, offset=offset)
        return {"lessons": rows, "more": more, "next_offset": offset + len(rows)}


def _character_article(entry, observer, at, visible_ids):
    from django.conf import settings
    from .wiki_signals import delivered_samples
    from .wiki_artifact_knowledge import artifact_metadata, eligible_artifacts
    observations = _observations_about(entry).filter(observer=observer, learned_at__lte=at)
    knowledge = [_serialize_observation(o, visible_ids=visible_ids) for o in observations if observation_visible(o, visible_ids)]
    lessons, more_lessons = [], False
    if entry.pk == observer.pk:
        lessons, more_lessons = artifact_metadata(eligible_artifacts(observer, at), available=visible_ids)
    return {
        "entry": _describe_entry(entry), "observations": knowledge,
        **({"sensor_samples": list(delivered_samples(observer, at, visible_ids))}
           if settings.WIKI_SIGNAL_WRITES and entry.pk == observer.pk else {}),
        "artifact_knowledge": lessons, "more_artifact_knowledge": more_lessons,
        "last_sightings": _last_sightings(entry, at, knowledge),
        "propositions": propositions_for(entry, at, observer, visible_ids),
        "causal_accounts": causal_accounts_for(entry, at, observer, visible_ids),
    }


def read_wiki(world_id, account_id, at, observer_id=None, entry_id=None, *, timeline=False):
    with transaction.atomic():
        _scoped_read()
        membership = wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.filter(world_id=world_id).first()
        directory = WikiEntry.objects.filter(wiki_id=world_id).order_by("name", "id")
        observer = None
        if observer_id is not None:
            observer = directory.filter(pk=observer_id, kind__in=ACTORS).first()
            if observer is None:
                raise resource_unavailable()
            directory = directory.filter(author_only=False, pk__in=_known_entries(observer, at))
        entries = list(directory)
        indexed = {str(entry.pk): entry for entry in entries}
        descriptions = (
            {entry_id: _describe_entry(entry) for entry_id, entry in indexed.items()}
            if observer else _describe_catalog(directory, entries)
        )
        selected = indexed.get(str(entry_id)) if entry_id is not None else None
        if entry_id is not None and selected is None:
            raise resource_unavailable()
        response = {
            "world_name": membership.world.title, "at": at,
            "viewpoint": _describe_entry(observer) if observer else None,
            "entries": list(descriptions.values()),
            "fields": [definition.describe() for definition in FIELDS.values()],
            "article": None,
        }
        if observer is None:
            from django.conf import settings
            response.update(
                can_edit=can_edit(membership), edit_counter=wiki.edit_counter if wiki else 0,
                history_authoring=bool(settings.WIKI_SYMBOLIC_HISTORY_WRITES),
                authority_authoring=bool(settings.WIKI_SCOPED_AUTHORITY_WRITES),
                authority_enactment_authoring=bool(settings.WIKI_AUTHORITY_ENACTMENT_WRITES),
                authority_knowledge_authoring=bool(getattr(settings, "WIKI_AUTHORITY_KNOWLEDGE_WRITES", False)),
                property_policy_authoring=bool(settings.WIKI_PROPERTY_POLICY_WRITES),
                response_model_authoring=bool(getattr(settings, "WIKI_RESPONSE_MODEL_WRITES", False)),
                modifier_support_authoring=bool(getattr(settings, "WIKI_MODIFIER_SUPPORT_WRITES", False)),
                world_law_authoring=bool(settings.WIKI_WORLD_LAW_WRITES),
                continuity_authoring=bool(getattr(settings, "WIKI_CONTINUITY_WRITES", False)),
                rule_policy=wiki.rule_policy if wiki else "flag",
                shared_library=describe_library(world_id),
                mechanisms=[{"id": str(row.pk), "revision": row.revision, "definition": row.definition}
                    for row in WikiRuleRevision.objects.filter(family__entry__wiki_id=world_id, definition__purpose="mechanism")
                    .order_by("family_id", "-revision").distinct("family_id")],
                checked_scope="temporal_and_references",
                days_per_year=wiki.days_per_year if wiki else None,
                world_introduction=wiki.introduction if wiki else "",
                operational_rules=[
                    {"id": str(row.pk), "revision": row.revision, "definition": row.definition}
                    for row in WikiRuleRevision.objects.filter(family__entry__wiki_id=world_id,
                        definition__purpose__in=OPERATIONAL_PURPOSES)
                    .order_by("family_id", "-revision").distinct("family_id")
                ],
            )
            from .wiki_rule_work import describe_analysis_indexes
            response["analysis_indexes"] = describe_analysis_indexes(wiki) if wiki else {"ready": True, "contexts": 0, "fallbacks": 0, "work": None}
            if at is None and entry_id is None and not timeline:
                response["world_home"] = _world_home(wiki)
                response["home_cover_ids"] = [
                    str(pk) for pk in WikiMapImage.objects.filter(
                        wiki_id=world_id, entry__author_only=False, entry__isnull=False,
                    ).values_list("entry_id", flat=True)
                ] if can_edit(membership) else []
        if selected is not None:
            response["article"] = (
                _character_article(selected, observer, at, indexed)
                if observer else _author_article(selected, at, descriptions[str(selected.pk)], account_id)
            )
        if timeline:
            response["timeline"] = _serialize_events(WikiEvent.objects.filter(wiki_id=world_id)) if observer is None else []
            reports = (_visible_event_reports(observer, at) if observer else WikiEventReport.objects.filter(event__wiki_id=world_id))
            response["event_reports"] = [
                _serialize_event_report(report, author=observer is None)
                for report in reports.select_related("observer").prefetch_related("known_entries").order_by("learned_at", "id")
            ]
        if observer is None:
            if wiki and timeline:
                from .wiki_continuity import related_assessments
                response["continuity_assessments"] = related_assessments(wiki)
            from .wiki_temporal_read_contract import capture_read_intervals
            response["_temporal_intervals"] = capture_read_intervals(wiki, response)
        return response
