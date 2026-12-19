"""Source-pinned, paged author reads; catalogue work is explicit and bounded."""
from django.db import transaction
from django.db.models import F, OuterRef, Subquery

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiRuleRevision, WikiWorld
from .wiki import wiki_access
from .wiki_authority_definitions import AUTHORITY_REGISTRY
from .wiki_rule_revisions import describe_rule_revision
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile


def _source(world_id, account_id, source_edit):
    wiki_access(world_id, account_id)
    head = WikiWorld.objects.filter(pk=world_id).values_list("edit_counter", flat=True).first() or 0
    if source_edit != head:
        raise CgsError(409, "STALE_WIKI", "Reopen the Wiki before selecting current authority definitions.", conflict_revision=head)
    return head


def _bounded(packet):
    try:
        WorkBudget(profile()).retain(packet)
    except WorkBudgetExceeded as error:
        raise CgsError(413, "AUTHORITY_CATALOG_PAGE_TOO_LARGE", "Choose a smaller authority definition page or a compatible larger reader.") from error
    return packet


def read_authority_catalog(world_id, account_id, *, source_edit, after=None, entry_id=None, limit=20):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Read a bounded authority catalogue page.")
    with transaction.atomic():
        _scoped_read()
        head = _source(world_id, account_id, source_edit)
        latest = WikiRuleRevision.objects.filter(family_id=OuterRef("family_id"), source_edit__lte=head).order_by("-revision").values("pk")[:1]
        query = WikiRuleRevision.objects.filter(family__entry__wiki_id=world_id, source_edit__lte=head,
            definition__registry=AUTHORITY_REGISTRY).annotate(current_head=Subquery(latest)).filter(pk=F("current_head"))
        if after is not None:
            query = query.filter(family_id__gt=after)
        if entry_id is not None:
            query = query.filter(family__entry_id=entry_id)
        rows = list(query.order_by("family_id")[:limit + 1])
        page = rows[:limit]
        return _bounded({"kind": "authority_definition_catalog", "version": 1, "source_edit": head,
            "definitions": [describe_rule_revision(row, world_id) for row in page],
            "next": str(page[-1].family_id) if len(rows) > limit else None})


def read_authority_revision_history(world_id, account_id, family_id, *, source_edit, before=None, limit=20):
    if type(limit) is not int or not 1 <= limit <= 50 or before is not None and (type(before) is not int or before < 1):
        raise ValueError("Read a bounded authority revision page.")
    with transaction.atomic():
        _scoped_read()
        head = _source(world_id, account_id, source_edit)
        lineage = WikiRuleRevision.objects.filter(family_id=family_id, family__entry__wiki_id=world_id, source_edit__lte=head)
        if not lineage.filter(definition__registry=AUTHORITY_REGISTRY).exists():
            raise resource_unavailable()
        if lineage.exclude(definition__registry=AUTHORITY_REGISTRY).exists():
            raise CgsError(426, "AUTHORITY_DEFINITION_READER_REQUIRED", "This family needs its compatible registry migration reader.")
        query = lineage.filter(revision__lt=before) if before is not None else lineage
        rows = list(query.order_by("-revision")[:limit + 1])
        page = rows[:limit]
        corrected = set(lineage.filter(definition__revision_intent__kind="correction",
            definition__revision_intent__corrects__in=[str(row.pk) for row in page]).values_list("definition__revision_intent__corrects", flat=True))
        return _bounded({"kind": "authority_revision_history", "version": 1, "family": str(family_id), "source_edit": head,
            "revisions": [{**describe_rule_revision(row, world_id), "correctable": str(row.pk) not in corrected} for row in page],
            "next": page[-1].revision if len(rows) > limit else None})
