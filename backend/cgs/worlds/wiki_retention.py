"""Immutable continuing-eligibility intervals, independent of acquisition."""

from .models import WikiAssertion, WikiQuestAward, WikiRetentionEvaluation, WikiRuleRevision
from .wiki import reject
from .wiki_grant_evaluations import evaluate_grant_rules
from .wiki_rule_revisions import _rule_bounds
from .wiki_schema import MAX_CLOCK
from heapq import merge
from itertools import groupby
from .wiki_work_budget import charge_nodes


def retention_at(grant, tick):
    newest = grant.retention_evaluations.order_by("-source_edit").first()
    if newest is None:
        return None
    return grant.retention_evaluations.filter(
        source_edit=newest.source_edit, from_tick__lte=tick,
    ).order_by("-from_tick").first()


def record_retention_evaluations(wiki, grant, policy):
    _record_retention_evaluations(wiki, grant, policy)
    from .wiki_analysis_indexes import publish_context
    publish_context(wiki, "retention", grant)


def _record_retention_evaluations(wiki, grant, policy):
    revisions = WikiRuleRevision.objects.filter(family__entry=grant.ability, definition__purpose="retention")
    if not revisions.exists():
        return
    ticks = list(retention_ticks(wiki, grant))
    intervals = []
    for index, tick in enumerate(ticks):
        status, rules = evaluate_grant_rules(grant, "retention", tick)
        end = ticks[index + 1] if index + 1 < len(ticks) else None
        if intervals and (intervals[-1]["status"], intervals[-1]["rules"]) == (status, rules):
            intervals[-1]["until_tick"] = end
        else:
            intervals.append({"from_tick": tick, "until_tick": end, "status": status, "rules": rules})
    newest = grant.retention_evaluations.order_by("-source_edit").first()
    previous = list(grant.retention_evaluations.filter(source_edit=newest.source_edit).order_by("from_tick").values(
        "from_tick", "until_tick", "status", "rules",
    )) if newest else []
    if previous == intervals:
        return
    if policy == "strict" and any(item["status"] in ("failed", "unresolved") for item in intervals):
        reject("RETENTION_REQUIREMENT_FAILED", "Resolve continuing eligibility or save with a flag to preserve its findings.")
    WikiRetentionEvaluation.objects.bulk_create([
        WikiRetentionEvaluation(grant=grant, source_edit=wiki.edit_counter + 1, **item)
        for item in intervals
    ])


def retention_ticks(wiki, grant, after=None):
    """Merge indexed fact/award cut points without loading or replaying their prefix."""
    revisions = WikiRuleRevision.objects.filter(family__entry=grant.ability, definition__purpose="retention")
    boundaries = {grant.learned_at}
    if grant.ended_at is not None:
        boundaries.add(grant.ended_at)
    for revision in revisions.iterator(chunk_size=256):
        charge_nodes(1 + len(revision.definition["effective"]["terms"]))
        start, end = _rule_bounds(revision.definition["effective"]["terms"])
        boundaries.update((start, end + 1))
    from .wiki_analysis_indexes import retention_sources
    sources = retention_sources(wiki, grant)
    facts = WikiAssertion.objects.filter(entry__wiki=wiki, field__in=(
        "actual_rating", "character_class", "species", "extra_class", "inherits_from",
    ))
    if sources is not None:
        facts = facts.filter(entry_id__in=sources)
    awards = WikiQuestAward.objects.filter(holder=grant.character, ability=grant.ability)
    queries = []
    for query in (facts, awards):
        for field in ("from_tick", "until_tick"):
            limits = {field + "__gte": grant.learned_at, field + "__lte": MAX_CLOCK}
            if after is not None:
                limits[field + "__gt"] = after
            queries.append(query.filter(**limits).order_by().values_list(field, flat=True))
    points = queries[0].union(*queries[1:]).order_by("from_tick")
    fixed = sorted(tick for tick in boundaries if grant.learned_at <= tick <= MAX_CLOCK and (after is None or tick > after))
    rows = points.iterator(chunk_size=256)
    try:
        yield from (tick for tick, _ in groupby(merge(fixed, rows)))
    finally:
        rows.close()


def describe_retention(item):
    return {
        "id": str(item.pk), "source_edit": item.source_edit, "from_tick": item.from_tick,
        "until_tick": item.until_tick, "status": item.status, "rules": item.rules,
    }
