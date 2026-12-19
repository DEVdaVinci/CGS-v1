"""Author state assessments for explicit slots over one captured history.

This adapter retains correlations between requested outputs while reporting
each output's own knowledge state. It supplies no all-member or population
closure beyond the exact slots requested and their authored evidence.
"""

from copy import deepcopy
import json

from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_query import MAX_PLAN_READS, CanonicalReadPlan, TemporalReadKey, evaluate_author_read_plan
from .wiki_temporal_regions import RegionalValue
from .wiki_temporal_work import bounded_temporal_profile
from .wiki_work_budget import WorkBudget, charge_nodes, profile, retain_output, work_budget


STATE_PROFILE = "cgs.canonical-requested-slot-states.v1"


def preview_requested_states(world_id, account_id, request):
    """Read-only Wiki adapter run through the existing isolated preview worker."""
    keys = []
    for row in request["questions"]:
        query = row["query"]
        position = ({"kind": "tick", "tick": query["tick"]} if query["kind"] == "tick" else
                    {"kind": "occurrence", "id": query["event_id"],
                     **({"step_id": query["step_id"]} if query["kind"] == "event_step" else {})})
        keys.append(TemporalReadKey.capture(row["entry_id"], row["field"], position,
            qualifier_id=row["qualifier_id"], member_value=row["member_value"]))
    report, capture = read_author_slot_states(world_id, account_id, source_edit=request["source_edit"], keys=keys)
    return {**report, "source_edit": capture["source_edit"], "capture": capture}


def _descriptor(key):
    return {"entry_id": key.entry_id, "field": key.field, "qualifier_id": key.qualifier_id,
            "member_value": json.loads(key.member_json), "query": json.loads(key.query_json)}


def _key(row):
    return TemporalReadKey.capture(row["entry_id"], row["field"], row["query"],
        qualifier_id=row["qualifier_id"], member_value=row["member_value"])


def _operation(keys):
    def operation(view):
        packets = []
        for key in keys:
            value = view.read(key)
            packets.append({"state": value.state,
                "value": json.loads(value.value_json) if value.state == "value" else None,
                "evidence": list(value.evidence)})
        return RegionalValue.known(packets)
    return operation


def _report(resolution, keys):
    cases = [{"conditions": [{"left": term.left, "right": term.right, "upper": term.upper,
                 "evidence": list(term.evidence)} for term in leaf.conditions],
              "slots": json.loads(leaf.value.value_json), "evidence": list(leaf.value.evidence)}
             for leaf in resolution.alternatives]
    slots = []
    for index, key in enumerate(keys):
        packets = [case["slots"][index] for case in cases]
        alternatives = {(row["state"], json.dumps(row["value"], sort_keys=True, separators=(",", ":"))) for row in packets}
        if resolution.state == "conflict":
            state, value = "conflict", None
        elif len(alternatives) == 1:
            state, encoded = next(iter(alternatives))
            value = json.loads(encoded)
        else:
            state = "conditional_conflict" if any(row["state"] == "conflict" for row in packets) else "undetermined"
            value = None
        slots.append({"slot": _descriptor(key), "state": state, "value": value,
            "evidence": sorted({ref for row in packets for ref in row["evidence"]} |
                               (set(resolution.evidence) if state == "conflict" else set()))})
    return {"kind": "canonical_slot_states", "version": 1, "computation": "complete",
            "inventory_coverage": "requested_slots", "slots": slots, "cases": cases}


@bounded_temporal_profile
def read_author_slot_states(world_id, account_id, *, source_edit, keys):
    with work_budget(WorkBudget(profile())):
        requested = []
        for key in keys:
            charge_nodes()
            if not isinstance(key, TemporalReadKey):
                raise ValueError("Request explicit typed canonical slots.")
            if key.collection:
                raise ValueError("Use the explicit collection assessment rather than a scalar/member state.")
            if key not in requested:
                if len(requested) >= MAX_PLAN_READS:
                    raise TemporalProfileExceeded("requested state slots")
                requested.append(key)
        if not requested:
            raise ValueError("An empty request cannot establish canonical state or collection closure.")
        result, inputs = evaluate_author_read_plan(world_id, account_id, source_edit=source_edit,
            initial_keys=requested, operation=_operation(requested))
        snapshot = {"kind": "canonical_slot_states_capture", "version": 1, "profile": STATE_PROFILE,
            "world": str(world_id), "source_edit": inputs["source_edit"],
            "slots": [_descriptor(key) for key in requested], "inputs": inputs}
        report = _report(result, requested)
        retain_output(snapshot)
        retain_output(report)
        return report, snapshot


def replay_slot_states(snapshot):
    """Pure replay; callers reauthorize historical access before using it."""
    if (snapshot.get("kind") != "canonical_slot_states_capture" or snapshot.get("version") != 1
            or snapshot.get("profile") != STATE_PROFILE):
        raise ValueError("Retain the compatible requested-slot state provider.")
    snapshot = deepcopy(snapshot)
    keys = [_key(row) for row in snapshot["slots"]]
    plan = CanonicalReadPlan.reopen(snapshot["inputs"])
    if not keys or (plan.world, plan.source_edit) != (snapshot["world"], snapshot["source_edit"]):
        raise ValueError("Retain the exact requested slots and captured source.")
    return _report(plan.evaluate(_operation(keys)), keys)
