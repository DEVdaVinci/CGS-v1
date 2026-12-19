"""Author-only inverse membership assessments over explicit subject scopes."""

from copy import deepcopy
import json

from django.db import connection, transaction

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiEntry, WikiEvent, WikiWorld
from .wiki import wiki_access
from .wiki_schema import FIELDS, MAX_CLOCK
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_query import (MAX_PLAN_READS, CanonicalReadPlan, TemporalReadKey,
    evaluate_author_read_plan, reference_membership)
from .wiki_temporal_regions import RegionalValue
from .wiki_temporal_work import bounded_temporal_profile
from .wiki_work_budget import WorkBudget, charge_nodes, profile, retain_output, work_budget


INVERSE_PROFILE = "cgs.asserted-reference-memberships.v1"


def _keys(parameters):
    return {identity: TemporalReadKey.capture(identity, parameters["field"], parameters["query"],
        qualifier_id=parameters["qualifier_id"], member_value=parameters["target_id"] if parameters["many"] else None)
        for identity in parameters["subject_ids"]}


def _operation(parameters, keys):
    def operation(view):
        states = {}
        for identity, key in keys.items():
            result = reference_membership(view, key, parameters["target_id"])
            states[identity] = ("present" if json.loads(result.value_json) else "absent") if result.state == "value" else result.state
        return RegionalValue.known(states)
    return operation


def _empty_report():
    return {"kind": "canonical_reference_memberships", "version": 1, "computation": "complete",
            "population_coverage": "partial", "memberships": [], "cases": []}


def replay_reference_memberships(snapshot):
    """Replay private captured inputs; the caller reauthorizes historical access."""
    if (snapshot.get("kind") != "canonical_reference_membership_snapshot" or snapshot.get("version") != 1
            or snapshot.get("profile") != INVERSE_PROFILE):
        raise ValueError("Retain the compatible asserted-inverse projection provider.")
    parameters = snapshot["parameters"]
    keys = _keys(parameters)
    if snapshot["inputs"] is None:
        if keys:
            raise ValueError("A nonempty subject scope needs its captured inputs.")
        return _empty_report()
    plan = CanonicalReadPlan.reopen(snapshot["inputs"])
    if (plan.world, plan.source_edit) != (snapshot["world"], snapshot["source_edit"]):
        raise ValueError("Retain one source for the inverse assessment.")

    result = plan.evaluate(_operation(parameters, keys))
    return _report(result, keys)


def _report(result, keys):
    cases = [{"conditions": [{"left": term.left, "right": term.right, "upper": term.upper,
                "evidence": list(term.evidence)} for term in leaf.conditions],
              "states": json.loads(leaf.value.value_json), "evidence": list(leaf.value.evidence)}
             for leaf in result.alternatives]
    memberships = []
    for identity in keys:
        states = {case["states"][identity] for case in cases}
        state = ("conflict" if result.state == "conflict" else next(iter(states)) if len(states) == 1 else
                 "conditional_conflict" if "conflict" in states else "undetermined")
        memberships.append({"subject_id": identity, "state": state})
    return {"kind": "canonical_reference_memberships", "version": 1, "computation": "complete",
        # The supplied subjects and their field history never certify that no
        # other fictional subject can be a member of the target collection.
        "population_coverage": "partial", "memberships": memberships, "cases": cases}


@bounded_temporal_profile
def read_author_reference_memberships(world_id, account_id, *, source_edit, field, target_id,
                                     query, subject_ids, qualifier_id=None):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            wiki = WikiWorld.objects.filter(pk=world_id).first()
            if wiki is None:
                raise resource_unavailable()
            if type(source_edit) is not int or source_edit < 0:
                raise CgsError(422, "INVALID_TEMPORAL_SOURCE", "Choose an explicit source revision.")
            if wiki.edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "Reopen the current inverse assessment inputs.")
            definition = FIELDS.get(field)
            if definition is None or definition.value_kind != "reference" or definition.inherited:
                raise CgsError(422, "INVALID_INVERSE_FIELD", "Choose an asserted reference field with its own stored links.")
            if not WikiEntry.objects.filter(wiki=wiki, pk=target_id, kind__in=definition.target_kinds).exists():
                raise resource_unavailable()
            subjects = set()
            for identity in subject_ids:
                charge_nodes()
                subjects.add(str(identity))
                if len(subjects) > MAX_PLAN_READS:
                    raise TemporalProfileExceeded("inverse subject scope")
            if WikiEntry.objects.filter(wiki=wiki, pk__in=subjects, kind__in=definition.kinds).count() != len(subjects):
                raise resource_unavailable()
            if definition.qualifier_required and qualifier_id is None:
                raise CgsError(422, "INVALID_INVERSE_QUALIFIER", "Choose the reference slot's required qualifier.")
            if qualifier_id is not None and (definition.qualifier_kind is None or not WikiEntry.objects.filter(
                    wiki=wiki, pk=qualifier_id, kind=definition.qualifier_kind).exists()):
                raise resource_unavailable()
            if query.get("kind") == "tick" and set(query) == {"kind", "tick"}:
                if type(query["tick"]) is not int or not 0 <= query["tick"] <= MAX_CLOCK:
                    raise CgsError(422, "INVALID_TEMPORAL_POSITION", "Choose an exact world-clock tick.")
            elif query.get("kind") == "occurrence" and set(query) == {"kind", "id"}:
                if not WikiEvent.objects.filter(wiki=wiki, pk=query["id"]).exclude(node_kind="group").exists():
                    raise resource_unavailable()
            else:
                raise CgsError(422, "INVALID_TEMPORAL_POSITION", "Choose one exact tick or occurrence.")
            parameters = {"field": field, "target_id": str(target_id), "subject_ids": sorted(subjects),
                "query": deepcopy(query), "qualifier_id": str(qualifier_id) if qualifier_id else None, "many": definition.many}
            keys = _keys(parameters)
            from .wiki_temporal_source import temporal_visible_source
            inputs, visible = None, temporal_visible_source(world_id, source_edit, nested=nested)
            result = _empty_report()
            if keys:
                resolution, inputs = evaluate_author_read_plan(world_id, account_id, source_edit=source_edit,
                    initial_keys=keys.values(), operation=_operation(parameters, keys))
                result = _report(resolution, keys)
                visible = inputs["source_edit"]
            snapshot = {"kind": "canonical_reference_membership_snapshot", "version": 1, "profile": INVERSE_PROFILE,
                "world": str(world_id), "source_edit": visible, "parameters": parameters, "inputs": inputs}
            retain_output(snapshot)
            if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "The inverse assessment inputs changed.")
            return result, snapshot
