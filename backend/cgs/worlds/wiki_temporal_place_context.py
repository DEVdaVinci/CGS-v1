"""Source-pinned containment paths and territory membership in one history."""

from copy import deepcopy
import json

from django.db import connection, transaction

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiWorld
from .wiki import wiki_access
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_positions import validate_query_position
from .wiki_temporal_query import CanonicalReadPlan, TemporalReadKey, evaluate_author_read_plan
from .wiki_temporal_reads import _rows
from .wiki_temporal_regions import RegionalValue
from .wiki_temporal_work import bounded_temporal_profile
from .wiki_work_budget import WorkBudget, charge_nodes, profile, retain_output, work_budget


PLACE_CONTEXT_PROFILE = "cgs.shared-place-context.v1"


class _NeedTerritoryInventory(Exception):
    def __init__(self, identity):
        self.identity = identity


def _operation(parameters):
    def operation(view):
        path, seen, current, terminal = [], {parameters["place_id"]}, parameters["place_id"], "undetermined"
        while True:
            charge_nodes()
            key = TemporalReadKey.capture(current, "located_in", parameters["query"])
            view.require_reference(key)
            parent = view.read(key)
            if parent.state != "value":
                terminal = parent.state
                break
            current = json.loads(parent.value_json)["value"]
            if current in seen:
                terminal = "conflict"
                break
            if len(path) >= 64:
                raise TemporalProfileExceeded("containment path depth")
            seen.add(current)
            path.append(current)
        territories = []
        for identity in path:
            if identity not in parameters["territory_candidates"]:
                raise _NeedTerritoryInventory(identity)
            for target in parameters["territory_candidates"][identity]:
                value = view.read(TemporalReadKey.capture(identity, "territory", parameters["query"], member_value=target))
                state = ("present" if json.loads(value.value_json)["value"] == target else "absent") if value.state == "value" else value.state
                territories.append({"place_id": identity, "territory_id": target, "state": state})
        return RegionalValue.known({"path": list(reversed(path)), "terminal": terminal, "territories": territories})
    return operation


def _report(result):
    cases = [{"conditions": [{"left": term.left, "right": term.right, "upper": term.upper, "evidence": list(term.evidence)}
                             for term in leaf.conditions], **json.loads(leaf.value.value_json), "evidence": list(leaf.value.evidence)}
             for leaf in result.alternatives]
    if result.state == "conflict":
        return {"kind": "canonical_place_context", "version": 1, "computation": "complete", "state": "conflict",
                "known_path": [], "territories": [], "territory_coverage": "partial", "cases": []}
    # Paths are stored outside-in for display; compare their inside-out prefix
    # so an uncertain outer ancestor cannot erase the known immediate parent.
    paths = [list(reversed(case["path"])) for case in cases]
    common = []
    for values in zip(*paths):
        if len(set(values)) != 1:
            break
        common.append(values[0])
    terminal = {case["terminal"] for case in cases}
    if terminal == {"conflict"}:
        state = "conflict"
    elif "conflict" in terminal:
        state = "conditional_conflict"
    elif len({tuple(case["path"]) for case in cases}) == 1 and terminal == {"absent"}:
        state = "value"
    else:
        state = "undetermined"
    candidates = {(row["place_id"], row["territory_id"]) for case in cases for row in case["territories"]}
    territories = []
    for identity, target in sorted(candidates):
        states = {next((row["state"] for row in case["territories"] if (row["place_id"], row["territory_id"]) == (identity, target)),
                       "not_on_path") for case in cases}
        membership = next(iter(states)) if len(states) == 1 else "conditional_conflict" if "conflict" in states else "undetermined"
        territories.append({"place_id": identity, "territory_id": target, "state": membership})
    return {"kind": "canonical_place_context", "version": 1, "computation": "complete", "state": state,
        "known_path": list(reversed(common)) if "conflict" not in terminal else [],
        "territories": territories, "territory_coverage": "partial", "cases": cases}


def replay_place_context(snapshot):
    if (snapshot.get("kind") != "canonical_place_context_capture" or snapshot.get("version") != 1
            or snapshot.get("profile") != PLACE_CONTEXT_PROFILE):
        raise ValueError("Retain the compatible containment and territory provider.")
    plan = CanonicalReadPlan.reopen(snapshot["inputs"])
    if (plan.world, plan.source_edit) != (snapshot["world"], snapshot["source_edit"]):
        raise ValueError("Retain one source for containment and its territory evidence.")
    return _report(plan.evaluate(_operation(snapshot["parameters"])))


@bounded_temporal_profile
def read_author_place_context(world_id, account_id, place_id, *, source_edit, query):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            wiki = WikiWorld.objects.filter(pk=world_id).first()
            if wiki is None or not WikiEntry.objects.filter(wiki=wiki, pk=place_id, kind="place").exists():
                raise resource_unavailable()
            if type(source_edit) is not int or source_edit < 0:
                raise CgsError(422, "INVALID_TEMPORAL_SOURCE", "Choose an explicit source revision.")
            if wiki.edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "Reopen the current containment inputs.")
            validate_query_position(wiki, query)
            parameters = {"place_id": str(place_id), "query": deepcopy(query), "territory_candidates": {}}
            while True:
                charge_nodes()
                try:
                    result, inputs = evaluate_author_read_plan(world_id, account_id, source_edit=source_edit,
                        initial_keys=[TemporalReadKey.capture(place_id, "located_in", query)], operation=_operation(parameters))
                    break
                except _NeedTerritoryInventory as missing:
                    if missing.identity in parameters["territory_candidates"]:
                        raise ValueError("The containment collector failed to provide its territory inventory.")
                    if len(parameters["territory_candidates"]) >= 64:
                        raise TemporalProfileExceeded("containment territory subjects")
                    values = _rows(WikiAssertion.objects.filter(entry__wiki=wiki, entry_id=missing.identity,
                        field="territory").values_list("value", flat=True).distinct().order_by("value"), 64, "containment territory candidates")
                    parameters["territory_candidates"][missing.identity] = values
                    # No SQL occurs in a region. Added metadata changes the
                    # input inventory, so no prior region prefix is accepted.
            report = _report(result)
            snapshot = {"kind": "canonical_place_context_capture", "version": 1, "profile": PLACE_CONTEXT_PROFILE,
                "world": str(world_id), "source_edit": inputs["source_edit"], "parameters": parameters, "inputs": inputs}
            retain_output(report)
            retain_output(snapshot)
            if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "The containment inputs changed while they were read.")
            return report, snapshot
