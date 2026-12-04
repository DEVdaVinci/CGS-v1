"""Evaluate and record acquisition checks inside the Wiki write transaction."""

from dataclasses import asdict

from .models import WikiEntry, WikiGrantEvaluation, WikiLearnedAbility, WikiQuestAward, WikiRuleRevision
from .wiki import check_interval, entry_for, reject
from .wiki_rule_eligibility import check_ratings, compile_rating_requirements
from .wiki_rule_reads import read_effective_ratings, read_quest_evidence
from .wiki_rule_revisions import matches_rule_time
from .wiki_schema import ACTORS
from .wiki_work_budget import candidate_check


def record_quest_award(wiki, command):
    ability = entry_for(wiki, command["ability_id"], WikiEntry.Kind.ABILITY)
    holder = entry_for(wiki, command["holder_id"])
    issuer = entry_for(wiki, command["issuer_id"])
    source = entry_for(wiki, command["source_id"], WikiEntry.Kind.SOURCE)
    if holder.kind not in ACTORS or issuer.kind not in (*ACTORS, "group"):
        reject("INVALID_QUEST_PARTY", "Choose a character or organism as recipient and an actor or group as issuer.")
    start, end = command["from_tick"], command.get("until_tick")
    check_interval(start, end)
    award = WikiQuestAward.objects.create(
        ability=ability, holder=holder, issuer=issuer, source=source, from_tick=start, until_tick=end,
    )
    return award.pk, set()


@candidate_check
def evaluate_grant_rules(grant, purpose, at, *, account_id=None, include_proof=False):
    """Share typed evaluation between acquisition and continuing eligibility."""
    if purpose == "retention" and grant.ended_at is not None and at >= grant.ended_at:
        return ("outside", [], None) if include_proof else ("outside", [])
    from .wiki_temporal_grants import compute_grant_question, grant_needs_history, summarize_grant_interval
    if grant_needs_history(grant, purpose, at):
        if account_id is None:
            raise ValueError("An author grant history read requires its authenticated principal.")
        intervals, proof = compute_grant_question(grant, purpose, account_id, grant.character.wiki.edit_counter, tick=at)
        status, rules = summarize_grant_interval(proof, intervals[0])
        return (status, rules, proof) if include_proof else (status, rules)
    candidates = list(WikiRuleRevision.objects.filter(
        family__entry=grant.ability, definition__purpose=purpose,
    ).order_by("family_id", "-revision"))
    if not candidates:
        return ("outside", [], None) if include_proof else ("outside", [])
    applicable = {}
    for revision in candidates:
        if revision.family_id not in applicable and matches_rule_time(
            revision.definition["effective"]["terms"], at,
        ):
            applicable[revision.family_id] = revision

    plans = [(revision, compile_rating_requirements(revision.definition["expression"])) for revision in applicable.values()]
    traits = {item.trait_id for _, plan in plans for item in plan.conditions}
    ratings, evidence = read_effective_ratings(grant.character, at, traits) if plans else ({}, {})
    rules = []
    for revision, requirements in plans:
        award = read_quest_evidence(requirements, grant.ability_id, grant.character, at)
        result = check_ratings(requirements, ratings.get, award, evidence=evidence)
        rules.append({
            "revision_id": str(revision.pk),
            "status": result.status,
            "rating_status": result.rating_status,
            "quest_award": asdict(award) if award else None,
            "mode": result.requirements.mode,
            "clause": result.requirements.clause,
            "checks": [
                {
                    "clause": check.requirement.clause,
                    "trait_id": check.requirement.trait_id,
                    "minimum": format(check.requirement.minimum, "f"),
                    "actual": format(check.actual, "f") if check.actual is not None else None,
                    "status": check.status,
                    "evidence": [asdict(fact) for fact in check.evidence],
                }
                for check in result.checks
            ],
        })

    statuses = {rule["status"] for rule in rules}
    status = next((status for status in ("failed", "unresolved", "passed") if status in statuses), "outside")
    return (status, rules, None) if include_proof else (status, rules)


def blocks_rating_save(status, rules, *, proof=None, interval=None):
    """Completed absent ratings may be recorded, but cannot certify eligibility."""
    if status != "unresolved":
        return status == "failed"
    if proof is not None:
        from .wiki_temporal_grants import GRANT_PROOF_PROFILE
        import json
        if proof["profile"] != GRANT_PROOF_PROFILE or interval["conflict"] or not interval["cases"]:
            return True
        # A merged summary can hide a failing placement or conflicting evidence.
        for index in interval["cases"]:
            region = proof["regions"][index]
            if region["state"] != "value" or region["details"].get("conflicting_traits"):
                return True
            packet = json.loads(region["value_json"])
            if packet["status"] != "unresolved" or blocks_rating_save(packet["status"], packet["rules"]):
                return True
        return False
    unresolved = [rule for rule in rules if rule["status"] == "unresolved"]
    if not unresolved:
        return True
    for rule in unresolved:
        missing = [check for check in rule["checks"] if check["status"] == "unresolved"]
        if not missing or any(check["evidence"] for check in missing):
            return True
    return False


def record_grant_evaluation(wiki, grant, policy, *, recheck=False, account_id=None):
    _record_grant_evaluation(wiki, grant, policy, recheck=recheck, account_id=account_id)
    from .wiki_analysis_indexes import publish_context
    publish_context(wiki, "acquisition", grant)


def _record_grant_evaluation(wiki, grant, policy, *, recheck=False, account_id=None):
    status, rules, proof = evaluate_grant_rules(grant, "acquisition", grant.learned_at, account_id=account_id, include_proof=True)
    previous = grant.evaluations.select_related("temporal_proof").order_by("-source_edit").first()
    if not rules and previous is None and not WikiRuleRevision.objects.filter(
        family__entry=grant.ability, definition__purpose="acquisition",
    ).exists():
        return
    unchanged = previous and (previous.learned_at, previous.source, previous.status, previous.rules) == (
        grant.learned_at, grant.source, status, rules,
    )
    from .wiki_temporal_grants import persist_grant_proof, same_grant_proof
    unchanged = unchanged and ((proof is None and previous.temporal_proof_id is None) or
        (proof is not None and previous.temporal_proof_id is not None and same_grant_proof(previous.temporal_proof.snapshot, proof)))
    if unchanged and recheck:
        return
    if policy == "strict" and blocks_rating_save(status, rules, proof=proof,
            interval=proof["intervals"][0] if proof is not None else None):
        reject(
            "GRANT_REQUIREMENT_FAILED" if status == "failed" else "GRANT_REQUIREMENT_UNRESOLVED",
            "Resolve the rating requirements or save with a flag to keep the grant and its finding.",
        )
    if unchanged:
        return
    WikiGrantEvaluation.objects.create(
        grant=grant, source_edit=wiki.edit_counter + 1, learned_at=grant.learned_at,
        source=grant.source, status=status, rules=rules,
        temporal_proof=persist_grant_proof(wiki, grant, "acquisition", proof) if proof is not None else None,
    )


def grant_recheck_scope(wiki, command, affected, impact=None):
    grants = WikiLearnedAbility.objects.filter(character__wiki=wiki).select_related("character", "ability")
    if command["op"] == "record_artifact_observation":
        return grants.none(), wiki.rule_policy
    operation = command["op"]
    if operation == "save_definition_revision":
        from .wiki_authority_definitions import AUTHORITY_REGISTRY
        if command["definition"]["purpose"] == "instrument" and command["definition"]["registry"] == AUTHORITY_REGISTRY:
            abilities = WikiRuleRevision.objects.filter(family__entry__wiki=wiki,
                definition__purpose__in=("acquisition", "retention"), definition__registry=AUTHORITY_REGISTRY).values("family__entry_id")
            grants = grants.filter(ability_id__in=abilities)
        elif command["definition"]["purpose"] not in ("acquisition", "retention"):
            return grants.none(), wiki.rule_policy
        else:
            grants = grants.filter(ability_id=command["definition"]["entry"])
        policy = command["policy"]
    elif operation == "record_quest_award":
        grants = grants.filter(ability_id=command["ability_id"], character_id=command["holder_id"])
        policy = wiki.rule_policy
    elif operation in ("apply_repair", "apply_retention_repair", "apply_operational_repair"):
        policy = command["policy"]
    elif operation in ("record_learned_ability", "correct_learned_ability"):
        grants = grants.filter(pk=command["learned_ability_id"]) if operation == "correct_learned_ability" else grants.filter(
            character_id=command["character_id"], ability_id=command["ability_id"],
        )
        policy = command.get("policy", "strict")
    elif any(field in ("actual_rating", "character_class", "species", "extra_class", "inherits_from") for _, field in affected):
        policy = wiki.rule_policy
    else:
        from .wiki_authority_definitions import AUTHORITY_REGISTRY
        abilities = WikiRuleRevision.objects.filter(family__entry__wiki=wiki,
            definition__purpose__in=("acquisition", "retention"), definition__registry=AUTHORITY_REGISTRY).values("family__entry_id")
        grants = grants.filter(ability_id__in=abilities)
        policy = wiki.rule_policy
    if impact is not None:
        grants = impact.grants(grants)
    return grants, policy


def refresh_grant_evaluations(wiki, command, affected, impact=None, *, account_id=None):
    """Publish selected checks and their reverse indexes under the world lock."""
    grants, policy = grant_recheck_scope(wiki, command, affected, impact)
    for grant in grants.order_by("pk"):
        from .wiki_retention_work import grant_continuation
        continuation = grant_continuation(grant)
        if continuation is not None:
            continuation.run(wiki, grant, policy, account_id=account_id)
            continue
        record_grant_evaluation(wiki, grant, policy, recheck=True, account_id=account_id)
        from .wiki_retention import record_retention_evaluations
        record_retention_evaluations(wiki, grant, policy, account_id=account_id)
