"""Declared and shared-parent family projections over one captured history."""

from copy import deepcopy
import json

from django.db import connection, transaction
from django.db.models import Q

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiWorld
from .wiki import wiki_access
from .wiki_schema import ACTORS
from .wiki_temporal_positions import validate_query_position
from .wiki_temporal_query import CanonicalReadPlan, TemporalReadKey, evaluate_author_read_plan, reference_membership
from .wiki_temporal_reads import _rows
from .wiki_temporal_regions import RegionalValue
from .wiki_temporal_source import temporal_visible_source
from .wiki_temporal_work import bounded_temporal_profile
from .wiki_work_budget import WorkBudget, profile, retain_output, work_budget


FAMILY_PROFILE = "cgs.shared-family-links.v1"


def _key(subject, field, target, parameters):
    return TemporalReadKey.capture(subject, field, parameters["query"], member_value=target)


def _or(values):
    if True in values:
        return True
    if "conflict" in values:
        return "conflict"
    return None if None in values else False


def _and(first, second):
    if first is False or second is False:
        return False
    if "conflict" in (first, second):
        return "conflict"
    return None if None in (first, second) else True


def _operation(parameters):
    def operation(view):
        def membership(subject, field, target):
            value = reference_membership(view, _key(subject, field, target, parameters), target)
            return json.loads(value.value_json) if value.state == "value" else "conflict" if value.state == "conflict" else None
        root = parameters["subject_id"]
        collection = view.read(TemporalReadKey.capture(root, "parent", parameters["query"], collection=True))
        if collection.state != "value":
            return collection
        packet = json.loads(collection.value_json)
        known_parents = {member["value"] for member in packet["members"]}
        unresolved = {member["value"] for member in packet["unresolved_members"]}
        complete = packet["coverage"] == "complete"
        parents = {target: True if target in known_parents else False if complete and target not in unresolved else None
                   for target in parameters["parents"]}
        children = {identity: membership(identity, "parent", root) for identity in parameters["children"]}
        siblings = {}
        for identity in parameters["siblings"]:
            direct = membership(root, "sibling", identity)
            if direct is not True:
                direct = _or([direct, membership(identity, "sibling", root)])
            shared = {}
            for target in parameters["shared_parents"].get(identity, []):
                if parents[target] is not False:
                    shared[target] = _and(parents[target], membership(identity, "parent", target))
            siblings[identity] = {"value": _or([direct, *shared.values(), False if complete else None]),
                                  "declared": direct, "shared_parents": shared}
        return RegionalValue.known({"parents": parents, "parent_coverage": packet["coverage"], "children": children, "siblings": siblings})
    return operation


def _state(values):
    if values == {True}:
        return "present"
    if values == {False}:
        return "absent"
    if values == {"conflict"}:
        return "conflict"
    return "conditional_conflict" if "conflict" in values else "undetermined"


def _report(result, parameters):
    cases = [{"conditions": [{"left": term.left, "right": term.right, "upper": term.upper, "evidence": list(term.evidence)}
                             for term in leaf.conditions], **json.loads(leaf.value.value_json), "evidence": list(leaf.value.evidence)}
             for leaf in result.alternatives]
    def state(values):
        return "conflict" if result.state == "conflict" else _state(set(values))
    parents = [{"entry_id": identity, "state": state(case["parents"][identity] for case in cases)} for identity in parameters["parents"]]
    children = [{"entry_id": identity, "state": state(case["children"][identity] for case in cases)} for identity in parameters["children"]]
    siblings = [{"entry_id": identity,
        "state": state(case["siblings"][identity]["value"] for case in cases),
        "declared_state": state(case["siblings"][identity]["declared"] for case in cases),
        "shared_parent_ids": [target for target in parameters["shared_parents"].get(identity, [])
            if cases and all(case["siblings"][identity]["shared_parents"].get(target) is True for case in cases)]}
        for identity in parameters["siblings"]]
    coverage = {case["parent_coverage"] for case in cases}
    return {"kind": "canonical_family_assessment", "version": 1, "computation": "complete",
            "parent_coverage": "complete" if coverage == {"complete"} else "partial",
            "population_coverage": "partial", "parents": parents, "children": children, "siblings": siblings, "cases": cases}


def replay_family_assessment(snapshot):
    if (snapshot.get("kind") != "canonical_family_capture" or snapshot.get("version") != 1
            or snapshot.get("profile") != FAMILY_PROFILE):
        raise ValueError("Retain the compatible family projection provider.")
    parameters = snapshot["parameters"]
    if snapshot["inputs"] is None:
        if parameters["parents"] or parameters["children"] or parameters["siblings"]:
            raise ValueError("A nonempty family question needs captured inputs.")
        return {"kind": "canonical_family_assessment", "version": 1, "computation": "complete", "population_coverage": "partial",
                "parents": [], "children": [], "siblings": [], "cases": []}
    plan = CanonicalReadPlan.reopen(snapshot["inputs"])
    if (plan.world, plan.source_edit) != (snapshot["world"], snapshot["source_edit"]):
        raise ValueError("Retain one source for declared and derived family links.")
    return _report(plan.evaluate(_operation(parameters)), parameters)


@bounded_temporal_profile
def read_author_family_assessment(world_id, account_id, subject_id, *, source_edit, query):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            wiki = WikiWorld.objects.filter(pk=world_id).first()
            if wiki is None or not WikiEntry.objects.filter(wiki=wiki, pk=subject_id, kind__in=ACTORS).exists():
                raise resource_unavailable()
            if type(source_edit) is not int or source_edit < 0:
                raise CgsError(422, "INVALID_TEMPORAL_SOURCE", "Choose an explicit source revision.")
            if wiki.edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "Reopen the current family evidence.")
            validate_query_position(wiki, query)
            related = WikiAssertion.objects.filter(entry__wiki=wiki, field__in=("parent", "sibling"))
            own = _rows(related.filter(entry_id=subject_id).order_by("id"), 256, "family declarations")
            parents = sorted({row.value for row in own if row.field == "parent"})
            candidates = _rows(related.filter(Q(value=str(subject_id)) | Q(field="parent", value__in=parents))
                .exclude(entry_id=subject_id).order_by("id"), 256, "family candidates")
            outgoing = {row.value for row in own if row.field == "sibling"}
            incoming = {str(row.entry_id) for row in candidates if row.field == "sibling" and row.value == str(subject_id)}
            children = {str(row.entry_id) for row in candidates if row.field == "parent" and row.value == str(subject_id)}
            shared = {}
            for row in candidates:
                if row.field == "parent" and row.value in parents:
                    shared.setdefault(str(row.entry_id), set()).add(row.value)
            parameters = {"subject_id": str(subject_id), "query": deepcopy(query), "parents": parents,
                "children": sorted(children), "siblings": sorted(outgoing | incoming | shared.keys()),
                "outgoing_siblings": sorted(outgoing), "incoming_siblings": sorted(incoming),
                "shared_parents": {key: sorted(values) for key, values in sorted(shared.items())}}
            keys = [TemporalReadKey.capture(subject_id, "parent", query, collection=True)]
            keys.extend(_key(identity, "parent", subject_id, parameters) for identity in sorted(children))
            keys.extend(_key(subject_id, "sibling", identity, parameters) for identity in sorted(outgoing))
            keys.extend(_key(identity, "sibling", subject_id, parameters) for identity in sorted(incoming))
            inputs = None
            visible = temporal_visible_source(world_id, source_edit, nested=nested)
            if keys:
                result, inputs = evaluate_author_read_plan(world_id, account_id, source_edit=source_edit,
                    initial_keys=keys, operation=_operation(parameters))
                visible = inputs["source_edit"]
                report = _report(result, parameters)
            else:
                report = {"kind": "canonical_family_assessment", "version": 1, "computation": "complete", "population_coverage": "partial",
                          "parents": [], "children": [], "siblings": [], "cases": []}
            snapshot = {"kind": "canonical_family_capture", "version": 1, "profile": FAMILY_PROFILE,
                "world": str(world_id), "source_edit": visible, "parameters": parameters, "inputs": inputs}
            retain_output(report)
            retain_output(snapshot)
            if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "The family inputs changed while they were read.")
            return report, snapshot
