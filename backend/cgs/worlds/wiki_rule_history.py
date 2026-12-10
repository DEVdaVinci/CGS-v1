"""Read immutable canonical evaluations in bounded, source-pinned pages."""
from django.db import transaction
from cgs.api import CgsError, resource_unavailable
from django.db.models import Q, Subquery
from .drafts import _scoped_read
from .models import WikiEntry, WikiWorld, WikiGrantEvaluation, WikiRetentionEvaluation, WikiLearnedAbility, WikiRuleEvaluation, WikiResponseEvaluation
from .wiki import wiki_access
from .wiki_responses import response_history_rows
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, work_budget, profile


HISTORY_PAGE_SIZE = 20


def _page(query, describe, base_edit, after=None, kind="evaluation_history_page", focus=None):
    try:
        with work_budget(WorkBudget(profile())) as budget:
            return _bounded_page(query, describe, base_edit, after, kind, budget, focus)
    except WorkBudgetExceeded as error:
        raise CgsError(503, "HISTORY_READ_UNFINISHED", "This saved history page could not finish. Retry the same captured page.") from error


def _bounded_page(query, describe, base_edit, after, kind, budget, focus):
    # Reserve list/key punctuation as well as the retained rows and metadata.
    budget.charge("bytes", 64)
    if focus:
        query = query.filter(pk=focus)
    if after:
        anchor = query.filter(pk=after).values("source_edit", "id").first()
        if anchor is None:
            raise resource_unavailable()
        query = query.filter(Q(source_edit__lt=anchor["source_edit"])
            | Q(source_edit=anchor["source_edit"], pk__gt=anchor["id"]))
    rows, more = [], False
    for row in query[:HISTORY_PAGE_SIZE + 1].iterator(chunk_size=1):
        if len(rows) == HISTORY_PAGE_SIZE:
            more = True
            break
        value, retained = describe(row), budget.bytes
        try:
            budget.retain(value)
        except WorkBudgetExceeded as error:
            if error.boundary != "bytes":
                raise
            budget.bytes = retained
            if not rows:
                raise CgsError(413, "HISTORY_RECORD_TOO_LARGE", "This saved record is too large for this history reader.") from error
            more = True
            break
        rows.append(value)
    if focus and not rows:
        raise resource_unavailable()
    result = {"kind": kind, "version": 1, "base_edit": base_edit, "history": rows,
        "more": more, "next_after": rows[-1]["id"] if more else None}
    budget.retain({key: value for key, value in result.items() if key != "history"})
    return result


def response_history_page(wiki_id, entry_id, base_edit, after=None, focus=None):
    def describe(row):
        value = {"id": str(row.pk), "check_id": str(row.check_id), "source_edit": row.source_edit,
            "tick": row.tick, "resource": row.result}
        if focus:
            value["archived"] = WikiResponseEvaluation.objects.filter(check_id=row.check_id,
                emission__family__entry__wiki_id=wiki_id, source_edit__gt=row.source_edit, source_edit__lte=base_edit).exists()
        return value
    return _page(response_history_rows(wiki_id, entry_id, base_edit, focus), describe, base_edit, after, "response_history_page", focus)


def grant_history_page(grant, phase, at, base_edit, after=None, focus=None):
    from .wiki_retention import describe_retention
    if phase == "acquisition":
        query = WikiGrantEvaluation.objects.filter(grant=grant, source_edit__lte=base_edit)
        describe = lambda row: {"id": str(row.pk), "source_edit": row.source_edit,
            "learned_at": row.learned_at, "source": row.source, "status": row.status, "rules": row.rules,
            "temporal_proof_id": str(row.temporal_proof_id) if row.temporal_proof_id else None}
    else:
        query = WikiRetentionEvaluation.objects.filter(grant=grant, source_edit__lte=base_edit)
        if not focus:
            query = query.filter(from_tick__lte=at).filter(Q(until_tick__isnull=True) | Q(until_tick__gt=at))
        describe = describe_retention
    return _page(query.order_by("-source_edit", "id"), describe, base_edit, after, focus=focus)


def operational_history_rows(entry, base_edit):
    from .wiki_continuity import REGISTRY
    return WikiRuleEvaluation.objects.filter(
        Q(subject=entry) | Q(revision__family__entry=entry) |
        Q(subject__wiki_id=entry.wiki_id, revision__definition__registry=REGISTRY,
            snapshots__0__derived_subject=str(entry.pk)), source_edit__lte=base_edit)


def operational_article_history(entry, base_edit):
    from .wiki_operational_rules import describe_check
    from .wiki_authority_evidence import operational_evidence_query
    scoped = operational_history_rows(entry, base_edit)
    current = scoped.order_by("check_id", "-source_edit", "id").distinct("check_id").values("pk")
    page = _page(scoped.only("id", "source_edit").order_by("-source_edit", "id"),
        lambda row: {"id": str(row.pk)}, base_edit)
    page_ids = [row["id"] for row in page["history"]]
    query = scoped.filter(Q(pk__in=Subquery(current)) | Q(pk__in=page_ids)).select_related("revision__family").order_by("-source_edit", "id")
    output = []
    seen = set()
    for row in operational_evidence_query(query):
        check = describe_check(row)
        if (row.check_id not in seen and row.subject_id == entry.pk and row.tick is not None
                and row.result.get("applicability") == "applies" and row.revision.definition.get("purpose") == "compliance"):
            traits = {item["qualifier"]["id"] for item in row.dependencies
                      if item.get("field") == "actual_rating" and item.get("subject", {}).get("id") == str(entry.pk)
                      and (item.get("qualifier") or {}).get("kind") == "trait"}
            if traits:
                check["repair_traits"] = sorted(traits)
        seen.add(row.check_id)
        output.append(check)
    return output, {key: value for key, value in page.items() if key != "history"}


def operational_history_page(entry, base_edit, after=None, focus=None):
    from .wiki_operational_rules import describe_check
    from .wiki_authority_evidence import operational_evidence_query
    query = operational_history_rows(entry, base_edit).select_related("revision__family").order_by("-source_edit", "id")
    return _page(operational_evidence_query(query), describe_check, base_edit, after, focus=focus)


def read_saved_evaluation(world_id, account_id, evaluation_id):
    from .wiki_authority_evidence import operational_evidence_query
    from .wiki_operational_rules import describe_check
    from .wiki_retention import describe_retention
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        source = WikiWorld.objects.filter(pk=world_id).values_list("edit_counter", flat=True).first()
        if source is None:
            raise resource_unavailable()
        choices = (
            ("operational", operational_evidence_query(WikiRuleEvaluation.objects.filter(
                subject__wiki_id=world_id, revision__family__entry__wiki_id=world_id).select_related("revision__family")), describe_check),
            ("acquisition", WikiGrantEvaluation.objects.filter(grant__character__wiki_id=world_id, grant__ability__wiki_id=world_id),
                lambda row: {"id": str(row.pk), "source_edit": row.source_edit, "learned_at": row.learned_at,
                    "source": row.source, "status": row.status, "rules": row.rules,
                    "temporal_proof_id": str(row.temporal_proof_id) if row.temporal_proof_id else None}),
            ("retention", WikiRetentionEvaluation.objects.filter(grant__character__wiki_id=world_id, grant__ability__wiki_id=world_id),
                describe_retention),
            ("response", WikiResponseEvaluation.objects.filter(emission__family__entry__wiki_id=world_id),
                lambda row: {"id": str(row.pk), "check_id": str(row.check_id), "source_edit": row.source_edit,
                    "tick": row.tick, "resource": row.result}),
        )
        for purpose, query, describe in choices:
            rows = _page(query.filter(pk=evaluation_id, source_edit__lte=source), describe, source)["history"]
            if rows:
                return {"kind": "saved_evaluation", "version": 1, "purpose": purpose, "evaluation": rows[0]}
        raise resource_unavailable()


def scoped_history_world(world_id, account_id):
    wiki_access(world_id, account_id)
    wiki = WikiWorld.objects.only("edit_counter").filter(pk=world_id).first()
    if wiki is None:
        raise resource_unavailable()
    return wiki


def _source(world_id, account_id, base_edit):
    wiki = scoped_history_world(world_id, account_id)
    if base_edit > wiki.edit_counter:
        raise CgsError(409, "FUTURE_HISTORY_SOURCE", "Choose a captured Wiki revision that already exists.")
    return wiki


def read_grant_history(world_id, account_id, grant_id, phase, at, base_edit, after=None, focus=None):
    with transaction.atomic():
        _scoped_read()
        wiki = _source(world_id, account_id, base_edit)
        grant = WikiLearnedAbility.objects.filter(pk=grant_id, character__wiki=wiki, ability__wiki=wiki).first()
        if grant is None:
            raise resource_unavailable()
        return grant_history_page(grant, phase, at, base_edit, after, focus)


def read_operational_history(world_id, account_id, entry_id, base_edit, after=None, focus=None):
    with transaction.atomic():
        _scoped_read()
        wiki = _source(world_id, account_id, base_edit)
        entry = WikiEntry.objects.filter(wiki=wiki, pk=entry_id).first()
        if entry is None:
            raise resource_unavailable()
        return operational_history_page(entry, base_edit, after, focus)


def read_response_history(world_id, account_id, entry_id, base_edit, after=None, focus=None):
    with transaction.atomic():
        _scoped_read()
        wiki = _source(world_id, account_id, base_edit)
        if not WikiEntry.objects.filter(wiki=wiki, pk=entry_id).exists():
            raise resource_unavailable()
        return response_history_page(world_id, entry_id, base_edit, after, focus)
