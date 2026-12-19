"""One shared eligibility graph for legacy ratings and scoped authority."""
from copy import deepcopy
import json

from cgs.api import CgsError
from .models import WikiRuleRevision
from .wiki_authority_definitions import AUTHORITY_REGISTRY
from .wiki_authority_temporal import prepare_temporal_authority
from .wiki_temporal import SharedPlacement, UpperBound, TemporalProfileExceeded
from .wiki_temporal_regions import RegionalValue


AUTHORITY_GRANT_PROFILE = "cgs.grant-authority-shared-history.v1"


def capture_authority_grant_question(grant, purpose, account_id, source_edit, *, tick=None, _cache=None):
    from .wiki_authority import authority_result
    from .wiki_temporal_grants import capture_grant_question
    from .wiki_temporal_work import TemporalContinuation
    legacy = capture_grant_question(grant, purpose, account_id, source_edit, tick=tick, _legacy_only=True, _cache=_cache)
    rows = deepcopy(_cache.state.get("authority_inventory")) if _cache is not None else None
    if rows is None:
        rows = [{"id": str(row.pk), "family": str(row.family_id), "definition": row.definition}
            for row in WikiRuleRevision.objects.filter(family__entry_id=grant.ability_id,
                definition__purpose=purpose, definition__registry=AUTHORITY_REGISTRY).order_by("family_id", "-revision")[:513]]
        if _cache is not None:
            _cache.store("authority_inventory", rows)
    if len(rows) > 512:
        raise TemporalProfileExceeded("grant authority revisions")
    chosen, captures = set(), []
    query = legacy["query"]
    frame = {"world": legacy["world"], "branch": legacy["world"], "source_edit": source_edit,
        "perspective": {"kind": "canon"}, "time": {"kind": "undefined"} if tick is None else
        {"kind": "constraints", "terms": [{"kind": "exact", "tick": tick}]}}
    for row in rows:
        family = row["family"]
        if family in chosen:
            continue
        chosen.add(family)
        completed = _cache.state.get("authority_families", {}) if _cache is not None else {}
        child = TemporalContinuation(completed.get(family), _cache.budget) if _cache is not None else None
        retained = child.state.get("capture") if child is not None else None
        if retained is not None:
            captures.append(deepcopy(retained))
            continue
        try:
            result, captured, dependencies = authority_result(grant.character.wiki_id, account_id, row["definition"],
                {"holder": {"id": str(grant.character_id), "kind": "character"}}, frame, [row["id"]], _query=query, _cache=child)
        finally:
            if child is not None and child.state != {"version": 1}:
                _cache.store("authority_families", {**completed, family: child.state})
        if result["computation"] != "complete":
            raise CgsError(422, "GRANT_AUTHORITY_INCOMPLETE", "The grant needs its compatible complete authority provider.")
        captures.append(captured[0])
    return {"kind": "canonical_grant_phase_proof", "version": 2, "profile": AUTHORITY_GRANT_PROFILE,
        "world": legacy["world"], "source_edit": legacy["source_edit"], "purpose": purpose,
        "grant": legacy["grant"], "query": query, "legacy": legacy, "authorities": captures}


def prepare_authority_grant_question(snapshot):
    from .wiki_temporal_grants import prepare_grant_question
    from .wiki_temporal_rating_questions import _status
    if (snapshot.get("kind"), snapshot.get("version"), snapshot.get("profile")) != (
            "canonical_grant_phase_proof", 2, AUTHORITY_GRANT_PROFILE):
        raise ValueError("Retain the compatible authority grant reader.")
    legacy = snapshot["legacy"]
    if (legacy["world"], legacy["source_edit"], legacy["query"], legacy["grant"], legacy["purpose"]) != (
            snapshot["world"], snapshot["source_edit"], snapshot["query"], snapshot["grant"], snapshot["purpose"]):
        raise ValueError("Keep one source, grant, phase and query for joint eligibility.")
    base_graph, base_evaluate = prepare_grant_question(legacy)
    providers = []
    for captured in snapshot["authorities"]:
        if (captured["frame"]["world"], captured["source_edit"], captured["query"], captured["definition"]["purpose"]) != (
                snapshot["world"], snapshot["source_edit"], snapshot["query"], snapshot["purpose"]):
            raise ValueError("Authority and rating questions must share their exact source and placement.")
        if captured["bindings"] != {"holder": {"id": snapshot["grant"]["holder"], "kind": "character"}} or captured["definition"]["entry"] != snapshot["grant"]["ability"]:
            raise ValueError("Retain the same explicitly bound holder and ability across the grant proof.")
        providers.append((captured, *prepare_temporal_authority(captured)))
    points, constraints = set(), {}
    for graph in (base_graph, *(row[1] for row in providers)):
        points.update(graph.points)
        for term in graph.constraints:
            constraints.setdefault((term.left, term.right, term.upper), set()).update(term.evidence)
    graph = SharedPlacement(points, [UpperBound(*key, tuple(sorted(refs))) for key, refs in sorted(constraints.items())])

    def evaluate(frame):
        base = base_evaluate(frame)
        packet = json.loads(base.value_json)
        if snapshot["purpose"] == "retention" and packet["status"] == "outside":
            # Outside the grant lifetime cannot be made eligible by a waiver.
            from .wiki_temporal_reads import QUERY
            from .wiki_temporal import ZERO
            grant = snapshot["grant"]
            if (not frame.test(UpperBound(ZERO, QUERY, -grant["learned_at"])) or
                    grant["ended_at"] is not None and not frame.test(UpperBound(QUERY, ZERO, grant["ended_at"] - 1))):
                return base
        rules, evidence = list(packet["rules"]), set(base.evidence)
        for captured, unused, provider in providers:
            value = provider(frame)
            evidence.update(value.evidence)
            if value.state == "absent":
                continue
            result = value.details["result"]
            conclusion = result["outcome"]["value"]
            status = ("passed" if conclusion["value"] else "failed") if conclusion["kind"] == "boolean" and value.state == "value" else "unresolved"
            selected = value.details["precedence"].get("governing_revision")
            rules.append({"revision_id": selected["id"] if selected else captured["selected_revisions"][-1], "status": status,
                "rating_status": status, "quest_award": None, "mode": "authority",
                "clause": selected["clause"] if selected else captured["definition"]["expression"]["clause"], "checks": [],
                "authority": {"outcome": deepcopy(result["outcome"]), "reasons": deepcopy(result["reasons"]),
                    "revisions": list(result["revisions"]), "precedence": deepcopy(value.details["precedence"])}})
        packet = {"status": _status({row["status"] for row in rules}), "rules": rules}
        return RegionalValue("value", json.dumps(packet, sort_keys=True, separators=(",", ":")),
            tuple(sorted(evidence)), {"legacy": base.details})
    return graph, evaluate
