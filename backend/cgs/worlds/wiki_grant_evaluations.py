"""Evaluate and record acquisition checks inside the Wiki write transaction."""

from dataclasses import asdict

from .models import WikiEntry, WikiGrantEvaluation, WikiQuestAward, WikiRuleRevision
from .wiki import check_interval, entry_for, reject
from .wiki_rule_eligibility import check_ratings, compile_rating_requirements
from .wiki_rule_reads import read_effective_ratings, read_quest_evidence
from .wiki_rule_revisions import matches_rule_time
from .wiki_schema import ACTORS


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


def record_grant_evaluation(wiki, grant, policy):
    candidates = list(WikiRuleRevision.objects.filter(
        family__ability=grant.ability, definition__purpose="acquisition",
    ).order_by("family_id", "-revision"))
    if not candidates:
        return
    applicable = {}
    for revision in candidates:
        if revision.family_id not in applicable and matches_rule_time(
            revision.definition["effective"]["terms"], grant.learned_at,
        ):
            applicable[revision.family_id] = revision

    plans = [(revision, compile_rating_requirements(revision.definition["expression"])) for revision in applicable.values()]
    traits = {item.trait_id for _, plan in plans for item in plan.conditions}
    ratings, evidence = read_effective_ratings(grant.character, grant.learned_at, traits) if plans else ({}, {})
    rules = []
    for revision, requirements in plans:
        award = read_quest_evidence(requirements, grant.ability_id, grant.character, grant.learned_at)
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
    if policy == "strict" and status in ("failed", "unresolved"):
        reject(
            "GRANT_REQUIREMENT_FAILED" if status == "failed" else "GRANT_REQUIREMENT_UNRESOLVED",
            "Resolve the rating requirements or save with a flag to keep the grant and its finding.",
        )
    WikiGrantEvaluation.objects.create(
        grant=grant, source_edit=wiki.edit_counter + 1, learned_at=grant.learned_at,
        source=grant.source, status=status, rules=rules,
    )
