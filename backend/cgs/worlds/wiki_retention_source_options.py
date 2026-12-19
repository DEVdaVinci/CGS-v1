"""Bounded source-record alternatives checked over complete captured histories."""
from copy import deepcopy
from itertools import combinations, islice, product
from types import SimpleNamespace

from cgs.api import CgsError
from .models import WikiAssertion
from .services import digest_json
from .wiki_repairs import RepairTree, _rating_repairs, _ref
from .wiki_retention_source_questions import PROFILE, source_hypothesis, source_hypothesis_intervals
from .wiki_retention_source_writes import source_record_scope
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_grants import capture_grant_question
from .wiki_temporal_intervals import ProjectionProgress
from .wiki_temporal_regions import RegionProgress
from .wiki_temporal_work import temporal_continuation
from .wiki_work_budget import candidate_scope, remaining_checks


def _passed(rows, start, end):
    cursor = start
    for row in rows:
        if row["until_tick"] is not None and row["until_tick"] <= cursor:
            continue
        if end is not None and row["from_tick"] >= end:
            break
        if row["from_tick"] > cursor or row["conclusions"] != ["passed"] or row.get("conflict"):
            return False
        if row["until_tick"] is None or end is not None and row["until_tick"] >= end:
            return True
        cursor = row["until_tick"]
    return False


def _intervals(snapshot, overrides, cache):
    key = digest_json(overrides)
    completed = deepcopy(cache.state.get("source_results", {})) if cache else {}
    if key in completed:
        return completed[key]["intervals"]
    active = deepcopy(cache.state.get("active_source", {})) if cache else {}
    if active.get("key") != key:
        active = {"key": key}
    def store(name, value):
        active[name] = value
        if cache:
            cache.store("active_source", active)
    rows = source_hypothesis_intervals(source_hypothesis(snapshot, overrides),
        progress=RegionProgress(active.get("regions"), lambda value: store("regions", value)) if cache else None,
        projection_progress=ProjectionProgress(active.get("projection"), lambda value: store("projection", value)) if cache else None)
    compact = [{key: row[key] for key in ("from_tick", "until_tick", "conclusions", "conflict")} for row in rows]
    if cache:
        completed[key] = {"overrides": overrides, "intervals": compact}
        cache.store("source_results", completed)
        cache.store("active_source", {})
    return compact


def add_source_options(tree, root, wiki, evaluation, account_id, fixed_constraints, proposed_ratings, *, templates=None):
    cache = temporal_continuation()
    if cache:
        cache.bind({"kind": PROFILE, "world": str(wiki.pk), "principal": str(account_id),
            "source": wiki.edit_counter, "base_evaluation": str(evaluation.pk)})
    snapshot = cache.inventory() if cache else None
    if snapshot is None:
        snapshot = capture_grant_question(evaluation.grant, "retention", account_id, wiki.edit_counter, _cache=cache)
        if cache:
            cache.capture_inventory(snapshot)
    if snapshot["version"] != 1:
        marker = tree.issue("RETENTION_SOURCE_PROFILE_UNEXAMINED", "This source history needs its compatible repair analysis.")
        tree.option(root, "Further source analysis required", [], children=[marker])
        return
    if templates is None:
        temporary = RepairTree(evaluation, wiki.edit_counter)
        temporary_root = temporary.issue("RETENTION_SOURCE_CONDITIONS", "Check the proposed source values.")
        adapter = SimpleNamespace(grant=evaluation.grant, learned_at=evaluation.from_tick, rules=evaluation.rules)
        _rating_repairs(temporary, temporary_root, adapter, fixed_constraints, account_id, proposed_ratings, purpose="retention")
        templates = [option for option in temporary.data["options"] if temporary_root["id"] in option["fixed_issue_ids"]]
        tree.data["issues"].extend(row for row in temporary.data["issues"] if row["id"] != temporary_root["id"])
        tree.data["reasons"].extend(row for row in temporary.data["reasons"] if row["id"] not in temporary_root["reason_ids"])
        tree.limit_issue = temporary.limit_issue
    relevant = {check["trait_id"]: set() for rule in evaluation.rules for check in rule.get("checks", [])}
    for rule in evaluation.rules:
        for check in rule.get("checks", []):
            relevant[check["trait_id"]].update(row["id"] for row in check.get("evidence", []))
    identities = set().union(*relevant.values()) if relevant else set()
    facts = {str(row.pk): row for row in WikiAssertion.objects.filter(pk__in=identities,
        entry_id=evaluation.grant.character_id, field="actual_rating").select_related("entry", "opened_by", "closed_by")}
    scopes, seen, others = {}, set(), {}
    first = len(tree.data["options"])
    for template in templates:
        groups, all_sources = [], []
        for edit in template["edits"]:
            trait, value = edit["qualifier"]["id"], edit["value"]["decimal"]
            candidates = sorted(identity for identity in relevant.get(trait, ()) if identity in facts and facts[identity].value != value)
            if not candidates:
                groups = []
                break
            entire = tuple((identity, value) for identity in candidates)
            all_sources.extend(entire)
            choices = [tuple((identity, value) for identity in subset) for size in range(1, min(len(candidates), 6) + 1)
                for subset in islice(combinations(candidates, size), 64)]
            if entire not in choices:
                choices.append(entire)
            groups.append(choices[:64])
        if not groups:
            continue
        plans = [tuple(all_sources)]
        plans.extend(tuple(item for group in parts for item in group) for parts in islice(product(*groups), 64))
        for plan in plans:
            overrides = dict(plan)
            key = digest_json(overrides)
            if key in seen or len(overrides) > 128:
                continue
            if len(seen) >= 64 or not remaining_checks():
                marker = tree.issue("RETENTION_SOURCE_SEARCH_UNFINISHED", "Additional source-record alternatives remain unexamined.")
                tree.option(root, "Further source combinations need review", [], children=[marker])
                return
            seen.add(key)
            edits = []
            try:
                for identity, value in sorted(overrides.items()):
                    if identity not in scopes:
                        scopes[identity] = source_record_scope(facts[identity])
                    edits.append({"subject": _ref(facts[identity].entry_id, "character"), "field": "actual_rating",
                        "qualifier": _ref(facts[identity].qualifier_id, "trait"), "action": "correct_source",
                        "value": {"kind": "quantity", "decimal": value, "unit": "rating_level"}, "effective": scopes[identity]})
                with candidate_scope():
                    rows = _intervals(snapshot, overrides, cache)
            except (CgsError, TemporalProfileExceeded) as error:
                marker = tree.issue("RETENTION_SOURCE_SCOPE_UNEXAMINED", "This source correction needs further bounded history analysis.")
                detail = error.envelope["message"] if isinstance(error, CgsError) else f"The captured history exceeds its {error.boundary} profile."
                tree.option(root, "Source scope requires further review", [], children=[marker], assumptions=[detail])
                continue
            children = [next(row for row in tree.data["issues"] if row["id"] == identity)
                for identity in template["downstream_issue_ids"]]
            for row in rows:
                if row["conclusions"] in (["passed"], ["outside"]) and not row["conflict"]:
                    continue
                if (evaluation.until_tick is None or row["from_tick"] < evaluation.until_tick) and (row["until_tick"] is None or row["until_tick"] > evaluation.from_tick):
                    continue
                identity = (row["from_tick"], row["until_tick"], tuple(row["conclusions"]))
                if identity not in others:
                    end = "onward" if row["until_tick"] is None else f"until time {row['until_tick']} exclusive"
                    others[identity] = tree.issue("RETENTION_SOURCE_OTHER_INTERVAL", f"With this proposal, continuing eligibility from time {row['from_tick']} {end} still needs resolution before strict saving.", _ref(evaluation.grant_id, "grant"))
                children.append(others[identity])
            fixed = _passed(rows, evaluation.from_tick, evaluation.until_tick)
            option = tree.option(root, "Correct original records · " + template["description"], edits,
                fixed=[root] if fixed else [], children=children, requirements=template["requirements"],
                assumptions=["Provide evidence for each corrected record throughout its full existing scope.",
                    "The complete captured history, including uncertain event placements, was checked for this source-value proposal."])
            option["unexamined"].extend(template["unexamined"])
            option["unexamined"].append("Other affected grants, operational rules, availability and authorization remain for the save policy to check; no minimum is claimed.")
    if len(tree.data["options"]) == first:
        marker = tree.issue("RETENTION_SOURCE_EVIDENCE_REQUIRED", "Review the original producer or missing history evidence before choosing a source correction.")
        tree.option(root, "Source history needs further review", [], children=[marker])
