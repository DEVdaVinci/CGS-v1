"""Evaluate and record acquisition checks inside the Wiki write transaction."""

from .models import WikiGrantEvaluation, WikiRuleRevision
from .wiki import reject
from .wiki_rule_eligibility import check_ratings, compile_rating_requirements
from .wiki_rule_reads import read_effective_ratings
from .wiki_rule_revisions import matches_rule_time


def record_grant_evaluation(wiki, grant, policy):
    candidates = list(WikiRuleRevision.objects.filter(
        family__ability=grant.ability,
    ).order_by("family_id", "-revision"))
    if not candidates:
        return
    applicable = {}
    for revision in candidates:
        if revision.family_id not in applicable and matches_rule_time(
            revision.definition["effective"]["terms"], grant.learned_at,
        ):
            applicable[revision.family_id] = revision

    ratings = read_effective_ratings(grant.character, grant.learned_at) if applicable else {}
    rules = []
    for revision in applicable.values():
        result = check_ratings(compile_rating_requirements(revision.definition["expression"]), ratings.get)
        rules.append({
            "revision_id": str(revision.pk),
            "status": result.status,
            "mode": result.requirements.mode,
            "clause": result.requirements.clause,
            "checks": [
                {
                    "clause": check.requirement.clause,
                    "trait_id": check.requirement.trait_id,
                    "minimum": format(check.requirement.minimum, "f"),
                    "actual": format(check.actual, "f") if check.actual is not None else None,
                    "status": check.status,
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
