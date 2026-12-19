"""Canonical incoming-link and location assessments over a shared history."""

from collections import defaultdict
from copy import deepcopy
import json
from uuid import NAMESPACE_URL, uuid5

from django.db import connection, transaction

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiWorld
from .wiki import wiki_access
from .wiki_records import PLAN_ORDERS
from .wiki_schema import FIELDS
from .wiki_temporal_query import CanonicalReadPlan, TemporalReadKey, evaluate_author_read_plan, reference_membership
from .wiki_temporal_reads import _rows
from .wiki_temporal_regions import RegionalValue
from .wiki_temporal_positions import validate_query_position
from .wiki_temporal_source import temporal_visible_source
from .wiki_temporal_work import bounded_temporal_profile
from .wiki_work_budget import WorkBudget, profile, retain_output, work_budget


INCOMING_PROFILE = "cgs.canonical-incoming-assessments.v1"


def _key(row, parameters, *, field=None, qualifier=None):
    return TemporalReadKey.capture(row["entry_id"], field or row["field"], parameters["query"],
        qualifier_id=qualifier if field else row["qualifier_id"],
        member_value=parameters["target_id"] if not field and row["many"] else None)


def _operation(parameters):
    def operation(view):
        answers = []
        for row in parameters["candidates"]:
            value = reference_membership(view, _key(row, parameters), parameters["target_id"])
            answer = {"state": ("present" if json.loads(value.value_json) else "absent") if value.state == "value" else value.state}
            if answer["state"] == "present":
                if row["order_field"]:
                    order = view.read(_key(row, parameters, field=row["order_field"],
                        qualifier=parameters["target_id"] if row["order_field"] == "shared_goal_order" else None))
                    answer.update(order_state=order.state, order=json.loads(order.value_json)["value"] if order.state == "value" else None)
                if row["field"] == "term_for":
                    scope = view.read(_key(row, parameters, field="term_party"))
                    answer.update(scope_state=scope.state, party_scope=json.loads(scope.value_json)["value"] if scope.state == "value" else None)
            answers.append(answer)
        for row, answer in zip(parameters["candidates"], answers):
            if row["field"] == "shared_parent_goal" and answer["state"] == "present":
                primary = reference_membership(view, _key(row, parameters, field="parent_goal"), parameters["target_id"])
                if primary.state == "value":
                    if json.loads(primary.value_json):
                        answer["state"] = "shadowed_by_primary"
                else:
                    answer["state"] = primary.state
        return RegionalValue.known(answers)
    return operation


def _report(resolution, parameters, world, source_edit):
    cases = [{"conditions": [{"left": term.left, "right": term.right, "upper": term.upper, "evidence": list(term.evidence)}
                             for term in leaf.conditions],
              "links": json.loads(leaf.value.value_json), "evidence": list(leaf.value.evidence)} for leaf in resolution.alternatives]
    links = []
    for index, candidate in enumerate(parameters["candidates"]):
        alternatives = [case["links"][index] for case in cases]
        states = {row["state"] for row in alternatives}
        state = ("conflict" if resolution.state == "conflict" else next(iter(states)) if len(states) == 1 else
                 "conditional_conflict" if "conflict" in states else "undetermined")
        identity = str(uuid5(NAMESPACE_URL, json.dumps([INCOMING_PROFILE, world, source_edit, parameters["target_id"],
            candidate["entry_id"], candidate["field"], candidate["qualifier_id"], parameters["query"]], sort_keys=True)))
        link = {"id": identity, **deepcopy(candidate), "state": state}
        for value_key, state_key in (("order", "order_state"), ("party_scope", "scope_state")):
            if any(state_key in row for row in alternatives):
                values = {(row.get(state_key, "undetermined"), json.dumps(row.get(value_key))) for row in alternatives}
                metadata_state, value = next(iter(values)) if len(values) == 1 else ("undetermined", "null")
                link.update({state_key: metadata_state, value_key: json.loads(value) if metadata_state == "value" else None})
        links.append(link)
    return {"kind": "canonical_incoming_assessments", "version": 1, "computation": "complete",
        "population_coverage": "partial", "query": deepcopy(parameters["query"]), "links": links, "cases": cases}


def replay_incoming_assessments(snapshot):
    """Replay the captured authored relationships; reauthorize before reading."""
    if (snapshot.get("kind") != "canonical_incoming_capture" or snapshot.get("version") != 1
            or snapshot.get("profile") != INCOMING_PROFILE):
        raise ValueError("Retain the compatible incoming-assessment provider.")
    parameters = snapshot["parameters"]
    if snapshot["inputs"] is None:
        if parameters["candidates"]:
            raise ValueError("A nonempty incoming inventory needs captured inputs.")
        return {"kind": "canonical_incoming_assessments", "version": 1, "computation": "complete",
                "population_coverage": "partial", "query": deepcopy(parameters["query"]), "links": [], "cases": []}
    plan = CanonicalReadPlan.reopen(snapshot["inputs"])
    if (plan.world, plan.source_edit) != (snapshot["world"], snapshot["source_edit"]):
        raise ValueError("Retain one source for incoming relationships and their metadata.")
    return _report(plan.evaluate(_operation(parameters)), parameters, plan.world, plan.source_edit)


@bounded_temporal_profile
def read_author_incoming_assessments(world_id, account_id, target_id, *, source_edit, query):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            wiki = WikiWorld.objects.filter(pk=world_id).first()
            target = WikiEntry.objects.filter(wiki_id=world_id, pk=target_id).first()
            if wiki is None or target is None:
                raise resource_unavailable()
            if type(source_edit) is not int or source_edit < 0:
                raise CgsError(422, "INVALID_TEMPORAL_SOURCE", "Choose an explicit source revision.")
            if wiki.edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "Reopen the current incoming relationships.")
            validate_query_position(wiki, query)
            fields = {key: definition.inverse for key, definition in FIELDS.items()
                      if definition.inverse and target.kind in definition.target_kinds}
            if target.kind == "place":
                fields["located_in"] = "Located here"
            rows = _rows(WikiAssertion.objects.filter(entry__wiki=wiki, field__in=fields, value=str(target.pk)).order_by("id"),
                         256, "incoming relationship declarations")
            grouped = defaultdict(list)
            for row in rows:
                grouped[(str(row.entry_id), row.field, str(row.qualifier_id) if row.qualifier_id else None)].append(str(row.pk))
            candidates = [{"entry_id": identity, "field": field, "qualifier_id": qualifier,
                "label": fields[field], "many": FIELDS[field].many, "order_field": PLAN_ORDERS.get(field),
                "history_record_ids": sorted(ids)} for (identity, field, qualifier), ids in sorted(grouped.items(), key=lambda item: str(item[0]))]
            parameters = {"target_id": str(target_id), "query": deepcopy(query), "candidates": candidates}
            inputs = None
            visible = temporal_visible_source(wiki.pk, source_edit, nested=nested)
            if candidates:
                result, inputs = evaluate_author_read_plan(world_id, account_id, source_edit=source_edit,
                    initial_keys=[_key(row, parameters) for row in candidates], operation=_operation(parameters))
                visible = inputs["source_edit"]
                report = _report(result, parameters, str(world_id), visible)
            else:
                report = {"kind": "canonical_incoming_assessments", "version": 1, "computation": "complete",
                    "population_coverage": "partial", "query": deepcopy(query), "links": [], "cases": []}
            snapshot = {"kind": "canonical_incoming_capture", "version": 1, "profile": INCOMING_PROFILE,
                "world": str(world_id), "source_edit": visible, "parameters": parameters, "inputs": inputs}
            retain_output(snapshot)
            retain_output(report)
            if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "The incoming relationships changed while they were read.")
            return report, snapshot
