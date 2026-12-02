"""Author-only, source-pinned eligibility over shared canonical histories."""
from dataclasses import asdict
from copy import deepcopy
from decimal import Decimal
import json

from django.db import connection, transaction

from cgs.api import CgsError
from .models import WikiQuestAward, WikiRuleRevision, WikiWorld
from .wiki import wiki_access
from .wiki_rule_eligibility import QuestEvidence, RatingEvidence, check_ratings, compile_rating_requirements
from .wiki_rule_revisions import _rule_bounds
from .wiki_schema import MAX_CLOCK
from .wiki_temporal import ZERO, SharedPlacement, TemporalProfileExceeded, UpperBound
from .wiki_temporal_intervals import ProjectionProgress, project_region_intervals
from .wiki_temporal_inventory import prepare_captured_temporal_slot, read_author_inherited_temporal_slot
from .wiki_temporal_reads import QUERY, _term
from .wiki_temporal_regions import RegionalValue, evaluate_regions
from .wiki_temporal_source import temporal_visible_source
from .wiki_work_budget import candidate_check, retain_output


GRANT_PROOF_PROFILE = "cgs.grant-shared-history.v1"
MAX_RULE_REVISIONS = 512
MAX_AWARDS = 512


def grant_needs_history(grant, purpose, tick=None):
    from .wiki_fixed_temporal import slot_has_history, world_has_history
    wiki = grant.character.wiki
    if not world_has_history(wiki):
        return False
    revisions = list(WikiRuleRevision.objects.filter(family__entry_id=grant.ability_id,
        definition__purpose=purpose).order_by("family_id", "-revision")[:MAX_RULE_REVISIONS + 1])
    if len(revisions) > MAX_RULE_REVISIONS:
        raise TemporalProfileExceeded("grant rule revisions")
    traits = {item.trait_id for row in revisions for item in compile_rating_requirements(row.definition["expression"]).conditions}
    return any(slot_has_history(wiki, grant.character, "actual_rating", trait, tick=tick) for trait in sorted(traits))


def _status(values):
    return next((state for state in ("failed", "unresolved", "passed") if state in values), "outside")


@candidate_check
def capture_grant_question(grant, purpose, account_id, source_edit, *, tick=None, _cache=None):
    """Capture a complete phase; range mode leaves the query position free."""
    if purpose not in ("acquisition", "retention") or (purpose == "acquisition" and tick != grant.learned_at):
        raise ValueError("Assess acquisition at its grant time and retention at its explicit query scope.")
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            from .drafts import _scoped_read
            _scoped_read()
        world_id = grant.character.wiki_id
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        if wiki.edit_counter != source_edit:
            raise CgsError(409, "STALE_WIKI", "Reopen the current grant assessment.")
        visible = temporal_visible_source(world_id, source_edit, nested=nested)
        query = {"kind": "range"} if tick is None else {"kind": "tick", "tick": tick}
        snapshot = deepcopy(_cache.state.get("grant_inputs")) if _cache is not None else None
        if snapshot is None:
            revisions = list(WikiRuleRevision.objects.filter(family__entry_id=grant.ability_id,
                definition__purpose=purpose).select_related("family").order_by("family_id", "-revision")[:MAX_RULE_REVISIONS + 1])
            if len(revisions) > MAX_RULE_REVISIONS:
                raise TemporalProfileExceeded("grant rule revisions")
            plans = [compile_rating_requirements(row.definition["expression"]) for row in revisions]
            issuers = {plan.quest_issuer[0] for plan in plans if plan.quest_issuer}
            awards = list(WikiQuestAward.objects.filter(holder_id=grant.character_id, ability_id=grant.ability_id,
                issuer_id__in=issuers, issuer__wiki_id=world_id, source__wiki_id=world_id, source__kind="source")
                .order_by("-from_tick", "pk").values("id", "issuer_id", "issuer__kind", "source_id", "from_tick", "until_tick")[:MAX_AWARDS + 1])
            if len(awards) > MAX_AWARDS:
                raise TemporalProfileExceeded("grant award inventory")
            snapshot = {"kind": "canonical_grant_phase_proof", "version": 1, "profile": GRANT_PROOF_PROFILE,
                "world": str(world_id), "source_edit": visible, "purpose": purpose,
                "grant": {"id": str(grant.pk), "holder": str(grant.character_id), "ability": str(grant.ability_id),
                    "learned_at": grant.learned_at, "ended_at": grant.ended_at}, "query": query,
                "revisions": [{"id": str(row.pk), "family": str(row.family_id), "revision": row.revision,
                    "definition": row.definition} for row in revisions], "reads": [],
                "awards": [{key: str(value) if key in ("id", "issuer_id", "source_id") else value
                    for key, value in row.items()} for row in awards]}
            if _cache is not None:
                _cache.store("grant_inputs", snapshot)
        elif (snapshot.get("kind"), snapshot.get("version"), snapshot["world"], snapshot["source_edit"], snapshot["purpose"], snapshot["grant"]["id"], snapshot["query"], snapshot["profile"]) != (
                "canonical_grant_phase_proof", 1, str(world_id), visible, purpose, str(grant.pk), query, GRANT_PROOF_PROFILE):
            raise ValueError("A grant capture prefix cannot cross its authorized source or question.")
        plans = [compile_rating_requirements(row["definition"]["expression"]) for row in snapshot["revisions"]]
        traits = sorted({item.trait_id for plan in plans for item in plan.conditions})
        if [row["trait"] for row in snapshot["reads"]] != traits[:len(snapshot["reads"])]:
            raise ValueError("Retain the exact completed grant input prefix.")
        for trait in traits[len(snapshot["reads"]):]:
            _, captured = read_author_inherited_temporal_slot(world_id, account_id, grant.character_id, "actual_rating",
                qualifier_id=trait, source_edit=source_edit, tick=tick, _unbound_query=tick is None)
            snapshot["reads"].append({"trait": trait, "snapshot": captured})
            if _cache is not None:
                _cache.store("grant_inputs", snapshot)
        retain_output(snapshot)
        if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
            raise CgsError(409, "STALE_WIKI", "The grant source changed while it was read.")
        return snapshot


def prepare_grant_question(snapshot):
    if (snapshot.get("kind"), snapshot.get("version"), snapshot.get("profile")) != (
            "canonical_grant_phase_proof", 1, GRANT_PROOF_PROFILE):
        raise ValueError("Retain the compatible grant history proof reader.")
    query = snapshot["query"]
    if query["kind"] not in ("tick", "range"):
        raise ValueError("Choose the captured exact or complete free-query scope.")
    plans = [(row, compile_rating_requirements(row["definition"]["expression"])) for row in snapshot["revisions"]]
    expected = {item.trait_id for _, plan in plans for item in plan.conditions}
    if len(snapshot["reads"]) != len(expected) or {row["trait"] for row in snapshot["reads"]} != expected:
        raise ValueError("A captured grant input prefix is not a complete eligibility proof.")
    points, constraints, readers, evidence = {QUERY}, {}, {}, {}
    for read in snapshot["reads"]:
        captured = read["snapshot"]
        if (captured["world"], captured["source_edit"], captured["query"]) != (
                snapshot["world"], snapshot["source_edit"], query):
            raise ValueError("A grant proof must retain one source and query across all fields.")
        graph, reader = prepare_captured_temporal_slot(captured)
        points.update(graph.points)
        for term in graph.constraints:
            constraints.setdefault((term.left, term.right, term.upper), set()).update(term.evidence)
        readers[read["trait"]] = reader
        for inventory in captured["captures"]:
            evidence.update((row["id"], row) for row in inventory.get("declarations", []))
    if query["kind"] == "tick":
        constraints.setdefault((QUERY, ZERO, query["tick"]), set())
        constraints.setdefault((ZERO, QUERY, -query["tick"]), set())
    graph = SharedPlacement(points, [UpperBound(*key, tuple(sorted(refs))) for key, refs in sorted(constraints.items())])

    def within(frame, start, end):
        return frame.test(UpperBound(ZERO, QUERY, -start)) and (end is None or frame.test(UpperBound(QUERY, ZERO, end - 1)))

    def evaluate(frame):
        grant = snapshot["grant"]
        if snapshot["purpose"] == "retention" and not within(frame, grant["learned_at"], grant["ended_at"]):
            return RegionalValue.known({"status": "outside", "rules": []})
        rules, chosen, values, captured_evidence, conflicts = [], set(), {}, {}, []
        for revision, requirements in plans:
            if revision["family"] in chosen:
                continue
            lower, upper = _rule_bounds(revision["definition"]["effective"]["terms"])
            if not within(frame, lower, None if upper == MAX_CLOCK else upper + 1):
                continue
            chosen.add(revision["family"])
            for condition in requirements.conditions:
                trait = condition.trait_id
                if trait in values:
                    continue
                result = readers[trait](frame)
                values[trait] = Decimal(json.loads(result.value_json)["value"]) if result.state == "value" else None
                if result.state == "conflict":
                    conflicts.append(trait)
                captured_evidence[trait] = tuple(RatingEvidence(row["id"], row["entry_id"], row["value"],
                    row["from_tick"], row["until_tick"], row["source"], row["citation_id"])
                    for identity in result.evidence if (row := evidence.get(identity)) is not None)
            award = None
            for row in snapshot["awards"]:
                if requirements.quest_issuer != (row["issuer_id"], row["issuer__kind"]) or not within(frame, row["from_tick"], row["until_tick"]):
                    continue
                award = QuestEvidence(row["id"], row["issuer_id"], row["source_id"], row["from_tick"], row["until_tick"])
                break
            checked = check_ratings(requirements, values.get, award, evidence=captured_evidence)
            rules.append({"revision_id": revision["id"], "status": checked.status, "rating_status": checked.rating_status,
                "quest_award": asdict(award) if award else None, "mode": requirements.mode, "clause": requirements.clause,
                "checks": [{"clause": check.requirement.clause, "trait_id": check.requirement.trait_id,
                    "minimum": format(check.requirement.minimum, "f"), "actual": format(check.actual, "f") if check.actual is not None else None,
                    "status": check.status, "evidence": [asdict(item) for item in check.evidence]} for check in checked.checks]})
        refs = {item["id"] for rule in rules for check in rule["checks"] for item in check["evidence"]}
        refs.update(rule["quest_award"]["award_id"] for rule in rules if rule["quest_award"])
        return RegionalValue("value", json.dumps({"status": _status({rule["status"] for rule in rules}), "rules": rules},
            sort_keys=True, separators=(",", ":")), tuple(sorted(refs)), {"conflicting_traits": sorted(conflicts)})

    return graph, evaluate


def replay_grant_question(snapshot, *, progress=None):
    graph, evaluate = prepare_grant_question(snapshot)
    resolution = evaluate_regions(graph, evaluate, progress=progress)
    return graph, resolution


def grant_answer_intervals(snapshot, *, progress=None, projection_progress=None):
    graph, resolution = replay_grant_question(snapshot, progress=progress)
    query = snapshot["query"]
    intervals = project_region_intervals(graph, resolution, QUERY,
        lambda row: json.loads(row.value_json)["status"] if row.state == "value" else "unresolved",
        minimum=query["tick"] if query["kind"] == "tick" else 0,
        maximum=query["tick"] if query["kind"] == "tick" else MAX_CLOCK, progress=projection_progress)
    proof = {**snapshot, "graph": graph.snapshot(), "regions": [{"conditions": [_term(term) for term in row.conditions],
        "state": row.value.state, "value_json": row.value.value_json, "evidence": list(row.value.evidence),
        "details": row.value.details} for row in resolution.alternatives], "intervals": intervals}
    retain_output(proof)
    return intervals, proof


def compute_grant_question(grant, purpose, account_id, source_edit, *, tick=None):
    """Retain source, region and projection prefixes inside the existing grant work."""
    from .wiki_retention_work import grant_continuation
    from .wiki_temporal_work import TemporalContinuation
    continuation = grant_continuation(grant)
    cache = TemporalContinuation(continuation.state.get("temporal_" + purpose), continuation.budget) if continuation else None
    try:
        if cache is not None:
            cache.bind({"kind": "grant_phase", "principal": str(account_id), "world": str(grant.character.wiki_id),
                "source": source_edit, "grant": str(grant.pk), "purpose": purpose, "tick": tick})
        snapshot = cache.inventory() if cache is not None else None
        if snapshot is None:
            snapshot = capture_grant_question(grant, purpose, account_id, source_edit, tick=tick, _cache=cache)
            if cache is not None:
                cache.capture_inventory(snapshot)
        projections = ProjectionProgress(cache.state.get("projection"), lambda state: cache.store("projection", state)) if cache is not None else None
        return grant_answer_intervals(snapshot, progress=cache.progress() if cache is not None else None, projection_progress=projections)
    finally:
        if continuation is not None:
            continuation.state["temporal_" + purpose] = cache.state


def temporal_retention_intervals(wiki, grant, account_id):
    intervals, proof = compute_grant_question(grant, "retention", account_id, wiki.edit_counter)
    rows = []
    for interval in intervals:
        end = interval["until_tick"]
        if end is not None and end <= grant.learned_at:
            continue
        status, rules = summarize_grant_interval(proof, interval)
        rows.append({"from_tick": max(grant.learned_at, interval["from_tick"]), "until_tick": end, "status": status, "rules": rules})
    return rows, proof


def summarize_grant_interval(proof, interval):
    """Report only actuals/awards shared by every retained feasible case."""
    packets = [json.loads(proof["regions"][index]["value_json"]) for index in interval["cases"]
        if proof["regions"][index]["state"] == "value"]
    grouped = {}
    for packet in packets:
        for rule in packet["rules"]:
            grouped.setdefault(rule["revision_id"], []).append(rule)
    summaries = []
    for identity, alternatives in grouped.items():
        first = alternatives[0]
        checks = []
        varying = []
        for original in first["checks"]:
            rows = [next(item for item in rule["checks"] if item["clause"] == original["clause"]) for rule in alternatives]
            actuals = {row["actual"] for row in rows}
            statuses = {row["status"] for row in rows}
            if len(actuals) > 1:
                varying.append(original["clause"])
            facts = {item["id"]: item for row in rows for item in row["evidence"]}
            checks.append({**original, "actual": next(iter(actuals)) if len(actuals) == 1 else None,
                "status": next(iter(statuses)) if len(statuses) == 1 else "unresolved",
                "evidence": [facts[key] for key in sorted(facts)]})
        awards = {json.dumps(row["quest_award"], sort_keys=True) for row in alternatives}
        statuses = {row["status"] for row in alternatives}
        rating_statuses = {row["rating_status"] for row in alternatives}
        summaries.append({**first, "status": next(iter(statuses)) if len(statuses) == 1 and len(alternatives) == len(packets) else "unresolved",
            "rating_status": next(iter(rating_statuses)) if len(rating_statuses) == 1 else "unresolved",
            "quest_award": first["quest_award"] if len(awards) == 1 else None, "checks": checks,
            "temporal": {"cases": interval["cases"], "varying_actuals": varying,
                "applicability_varies": len(alternatives) != len(packets), "quest_varies": len(awards) > 1}})
    status = interval["conclusions"][0] if len(interval["conclusions"]) == 1 and not interval["conflict"] else "unresolved"
    return status, summaries


def same_grant_proof(first, second):
    def stable(value):
        if isinstance(value, dict):
            return {key: stable(item) for key, item in value.items() if key not in ("source_edit", "source_mode")}
        if isinstance(value, list):
            return [stable(item) for item in value]
        return value
    return stable(first) == stable(second)


def persist_grant_proof(wiki, grant, phase, snapshot):
    from .models import WikiGrantTemporalProof
    row, created = WikiGrantTemporalProof.objects.get_or_create(grant=grant, phase=phase, source_edit=wiki.edit_counter + 1,
        defaults={"profile": GRANT_PROOF_PROFILE, "snapshot": snapshot})
    if not created and row.snapshot != snapshot:
        raise ValueError("One grant phase generation cannot contain incompatible captured proofs.")
    return row


def read_grant_proof(world_id, account_id, proof_id):
    from cgs.api import resource_unavailable
    from .models import WikiGrantTemporalProof
    from .drafts import _scoped_read
    from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, work_budget
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        head = WikiWorld.objects.get(pk=world_id).edit_counter
        proof = WikiGrantTemporalProof.objects.filter(pk=proof_id, grant__character__wiki_id=world_id,
            source_edit__lte=head).first()
        if proof is None:
            raise resource_unavailable()
        if (proof.profile != GRANT_PROOF_PROFILE or
                (proof.snapshot.get("kind"), proof.snapshot.get("version"), proof.snapshot.get("profile")) !=
                ("canonical_grant_phase_proof", 1, GRANT_PROOF_PROFILE)):
            raise CgsError(426, "GRANT_PROOF_READER_UPDATE_REQUIRED", "Retain the compatible captured grant reader.")
        result = {"kind": "grant_temporal_proof", "version": 1, "id": str(proof.pk),
            "source_edit": proof.source_edit, "snapshot": proof.snapshot}
        try:
            with work_budget(WorkBudget(profile())) as budget:
                budget.retain(result)
        except WorkBudgetExceeded as error:
            raise CgsError(413, "HISTORY_RECORD_TOO_LARGE", "This saved grant proof needs a compatible larger history reader.") from error
        return result
