"""Author assessment of an exact property and tick, with a private replay packet."""

from copy import deepcopy
from decimal import Decimal
import json

from django.db import connection, transaction
from django.conf import settings

from cgs.api import CgsError

from .drafts import _scoped_read
from .models import WikiRuleRevision, WikiWorld
from .services import digest_json
from .wiki import entry_for, wiki_access
from .wiki_property_policy_capture import capture_property_sources, prepare_property_sources
from .wiki_responses import kinds, property_definition
from .wiki_temporal import SharedPlacement, UpperBound
from .wiki_temporal_regions import RegionalValue, evaluate_regions
from .wiki_temporal_work import bounded_temporal_profile
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, charge_nodes, profile, retain_output, work_budget


ASSESSMENT_PROFILE = "cgs.captured-effective-property.v1"


def replay_effective_property(capture):
    if capture.get("profile") != ASSESSMENT_PROFILE:
        raise ValueError("Retain the compatible effective-property assessment reader.")
    packet = capture["inputs"]
    graphs, resolve = prepare_property_sources(packet, world=packet["world"],
        source_edit=packet["source_edit"], tick=packet["tick"])
    points, constraints = set(), {}
    for graph in graphs:
        points.update(graph.points)
        for term in graph.constraints:
            constraints.setdefault((term.left, term.right, term.upper), set()).update(term.evidence)
    combined = SharedPlacement(points, [UpperBound(*key, tuple(sorted(refs))) for key, refs in sorted(constraints.items())])
    resolution = evaluate_regions(combined, lambda region: RegionalValue.known(resolve(region)))
    cases = [json.loads(case.value.value_json) for case in resolution.alternatives]
    numbers = set()
    states = set()
    for case in cases:
        charge_nodes()
        states.add(case["state"])
        if case["state"] == "value":
            value = case["value"]
            numbers.add((value["unit"], Decimal(value["decimal"])))
    if not cases or states == {"conflict"}:
        state = "conflict"
    elif states == {"value"} and len(numbers) == 1:
        state = "value"
    elif states <= {"missing", "absent"}:
        state = "missing"
    else:
        state = "undetermined"
    return {"state": state, "value": deepcopy(cases[0]["value"]) if state == "value" else None}


@bounded_temporal_profile
def assess_effective_property(world_id, account_id, subject_id, property_id, tick, expected_edit):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            wiki = WikiWorld.objects.get(pk=world_id)
            if wiki.edit_counter != expected_edit:
                raise CgsError(409, "STALE_WIKI", "Reopen the property before assessing its effective value.")
            subject = entry_for(wiki, subject_id)
            prop = entry_for(wiki, property_id, "property")
            declaration = property_definition(wiki.pk, prop.pk, tick)
            if declaration.definition.get("format_version") != 5 or subject.kind not in kinds(declaration.definition):
                raise CgsError(422, "UNSUPPORTED_PROPERTY_ASSESSMENT", "Choose a subject and its compatible authored property policy.")
            from .wiki_temporal_source import temporal_visible_source
            visible = temporal_visible_source(world_id, expected_edit, nested=nested)
            inputs = capture_property_sources(wiki, account_id, subject, declaration, tick, visible)
            capture = {"profile": ASSESSMENT_PROFILE, "inputs": inputs, "definition_revision": str(declaration.pk)}
            assessment = {"kind": "effective_property_assessment", "profile": ASSESSMENT_PROFILE,
                "subject": {"kind": subject.kind, "id": str(subject.pk)}, "property": str(prop.pk), "about_tick": tick,
                **replay_effective_property(capture)}
            if WikiWorld.objects.get(pk=world_id).edit_counter != expected_edit:
                raise CgsError(409, "STALE_WIKI", "The property source changed while it was assessed.")
            review = {"assessment": assessment, "digest": digest_json(assessment), "source_edit": expected_edit,
                "requires_author_only": subject.author_only or prop.author_only}
            retain_output(capture)
            retain_output(review)
            return review, capture


def preview_effective_property_disclosure(world_id, account_id, subject_id, property_id, tick, expected_edit):
    if not settings.WIKI_PROPERTY_POLICY_WRITES:
        raise CgsError(503, "PROPERTY_POLICY_AUTHORING_UNAVAILABLE", "Property policies require their compatible deployment.")
    try:
        review, _ = assess_effective_property(world_id, account_id, subject_id, property_id, tick, expected_edit)
    except WorkBudgetExceeded as error:
        raise CgsError(413, "PROPERTY_ASSESSMENT_LIMIT", "The property assessment is unfinished within its current limits.") from error
    result = {"kind": "effective_property_disclosure", "version": 1, **review}
    from .wiki_rule_wire import actor_validator
    actor_validator("EffectivePropertyDisclosure").validate(result)
    return result


def prepare_effective_property_lesson(wiki, command, account_id):
    if not settings.WIKI_PROPERTY_POLICY_WRITES:
        raise CgsError(503, "PROPERTY_POLICY_AUTHORING_UNAVAILABLE", "Property policies require their compatible deployment.")
    review, capture = assess_effective_property(wiki.pk, account_id, command["property_subject_id"], command["source_id"],
        command["about_tick"], wiki.edit_counter)
    if review["requires_author_only"] and not command["author_only"]:
        raise CgsError(422, "PRIVATE_EVIDENCE", "Mark this assessment author only to include a protected identity.")
    if review["digest"] != command["disclosure_digest"]:
        raise CgsError(409, "DISCLOSURE_CHANGED", "The effective property assessment changed. Review it again before saving.")
    assessment = review["assessment"]
    revision = WikiRuleRevision.objects.get(pk=capture["definition_revision"], family__entry__wiki=wiki)
    return revision, {**assessment, "_audit": capture}, sorted((assessment["subject"]["id"], assessment["property"]))
