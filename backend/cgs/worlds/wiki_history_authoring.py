"""Bounded author-only catalogs for explicit canonical history editing."""
from functools import wraps
from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import (WikiAssertion, WikiAssertionEventBoundary, WikiEntry, WikiEvent,
                     WikiEventOrderEvidence, WikiEventStep, WikiSlotHistoryCoverage, WikiWorld)
from .wiki import entry_for, wiki_access
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, retain_output, work_budget


def bounded_catalog(function):
    @wraps(function)
    def checked(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except WorkBudgetExceeded as error:
            raise CgsError(503, "HISTORY_CATALOG_UNFINISHED", f"The history catalog exceeded its shared {error.boundary} budget.") from error
    return checked


@bounded_catalog
def read_history_evidence(world_id, account_id, *, kind, subject=None, event=None, boundary=None, field=None, qualifier=None, offset=0, q=""):
    with transaction.atomic():
        _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            wiki = WikiWorld.objects.filter(pk=world_id).first()
            if wiki is None:
                raise resource_unavailable()
            if subject:
                if not WikiEntry.objects.filter(pk=subject, wiki=wiki).exists():
                    raise resource_unavailable()
            if event and not WikiEvent.objects.filter(pk=event, wiki=wiki).exclude(node_kind="group").exists():
                raise resource_unavailable()
            if kind == "steps":
                rows = list(WikiEventStep.objects.filter(event_id=event, event__wiki=wiki, source_edit__lte=wiki.edit_counter)
                    .order_by("ordinal", "id").values("id", "event_id", "name", "ordinal", "source_id", "source_edit")[:64])
                items = [{"kind": "step", **row, "id": str(row["id"]), "source_id": str(row["source_id"]),
                          "event_id": str(row["event_id"])} for row in rows]
                sources = set(item["source_id"] for item in items)
                result = {"kind": kind, "version": 1, "source_edit": wiki.edit_counter, "items": items,
                          "more": False, "next_offset": len(items), "occurrences": [],
                          "references": list(WikiEntry.objects.filter(wiki=wiki, id__in=sources)
                                             .order_by("pk").values("id", "name", "kind"))}
                retain_output(result)
                return result
            if kind == "occurrences":
                query = WikiEvent.objects.filter(wiki=wiki).exclude(node_kind="group")
                if q:
                    query = query.filter(name__icontains=q)
                rows = list(query.order_by("name", "pk").values("id", "name", "date_precision", "tick", "start_tick", "end_tick")[offset:offset + 21])
                result = {"kind": kind, "version": 1, "source_edit": wiki.edit_counter,
                    "items": [{**row, "id": str(row["id"])} for row in rows[:20]],
                    "more": len(rows) > 20, "next_offset": offset + min(20, len(rows)), "occurrences": [], "references": []}
                retain_output(result)
                return result
            if kind == "assertions":
                query = WikiAssertion.objects.filter(entry__wiki=wiki)
                if field:
                    query = query.filter(field=field, qualifier_id=qualifier)
                if subject:
                    query = query.filter(entry_id=subject)
                if event:
                    query = query.filter(opened_by_id=event)
                fields = ("id", "entry_id", "field", "qualifier_id", "value", "from_tick", "until_tick",
                          "opened_by_id", "citation_id", "source", "author_only", "event_anchor__source_id",
                          "event_anchor__persistence", "event_anchor__step_id", "event_anchor__step__name")
                rows = list(query.order_by("field", "pk").values(*fields)[offset:offset + 21])
                items = [{**{key: str(row[key]) if key.endswith("_id") and row[key] is not None or key == "id" else row[key]
                              for key in fields if not key.startswith("event_anchor__")},
                    "kind": "assertion", "canonical_source_id": str(row["event_anchor__source_id"]) if row["event_anchor__source_id"] else None,
                    "persistence": row["event_anchor__persistence"],
                    **({"step_id": str(row["event_anchor__step_id"]), "step_name": row["event_anchor__step__name"]}
                       if row["event_anchor__step_id"] else {})} for row in rows[:20]]
            else:
                model = {"boundaries": WikiAssertionEventBoundary, "orders": WikiEventOrderEvidence, "coverages": WikiSlotHistoryCoverage}[kind]
                query = model.objects.filter(**{"assertion__entry__wiki" if kind == "boundaries" else "wiki" if kind == "orders" else "entry__wiki": wiki},
                                             source_edit__lte=wiki.edit_counter)
                if kind == "boundaries":
                    if field:
                        query = query.filter(assertion__field=field, assertion__qualifier_id=qualifier)
                    if subject:
                        query = query.filter(assertion__entry_id=subject)
                    if event:
                        query = query.filter(event_id=event)
                    if boundary:
                        query = query.filter(pk=boundary)
                    fields = ("id", "assertion_id", "assertion__entry_id", "assertion__field", "assertion__value",
                              "event_id", "source_id", "source_edit", "active", "supersedes_id", "step_id", "step__name")
                elif kind == "orders":
                    if subject:
                        # Only orders actually connected to a declaration or
                        # coverage of this subject belong to this catalog.
                        events = WikiEvent.objects.filter(wiki=wiki).filter(
                            Q(opened_assertions__entry_id=subject) | Q(assertion_boundaries__assertion__entry_id=subject) |
                            Q(coverage_started__entry_id=subject) | Q(coverage_through__entry_id=subject)).values("pk")
                        query = query.filter(Q(before_id__in=events) | Q(after_id__in=events))
                    if event:
                        query = query.filter(Q(before_id=event) | Q(after_id=event))
                    fields = ("id", "order_id", "before_id", "after_id", "source_id", "source_edit", "active", "supersedes_id")
                else:
                    if field:
                        query = query.filter(field=field, qualifier_id=qualifier)
                    if subject:
                        query = query.filter(entry_id=subject)
                    if event:
                        query = query.filter(Q(from_event_id=event) | Q(through_event_id=event))
                    fields = ("id", "coverage_id", "entry_id", "field", "qualifier_id", "member_value", "selection",
                        "initial_state_complete", "from_tick", "from_event_id", "through_tick", "through_event_id",
                        "source_id", "scope", "source_edit", "active", "supersedes_id", "from_step_id", "through_step_id",
                        "from_step__name", "through_step__name")
                rows = list(query.annotate(_superseded=Exists(model.objects.filter(supersedes_id=OuterRef("pk"))))
                    .order_by("-source_edit", "pk").values(*fields, "_superseded")[offset:offset + 21])
                items = [{**{key: str(row[key]) if key.endswith("_id") and row[key] is not None or key == "id" else row[key]
                              for key in fields}, "kind": kind[:-3] + "y" if kind == "boundaries" else kind[:-1],
                    "current": not row["_superseded"]} for row in rows[:20]]
                if boundary and not items:
                    raise resource_unavailable()
            event_ids, reference_ids = set(), set()
            for row in items:
                for key in ("event_id", "opened_by_id", "before_id", "after_id", "from_event_id", "through_event_id"):
                    if row.get(key):
                        event_ids.add(row[key])
                for key in ("entry_id", "assertion__entry_id", "source_id", "citation_id", "canonical_source_id", "qualifier_id"):
                    if row.get(key):
                        reference_ids.add(row[key])
            occurrences = [{"id": str(row.pk), "name": row.name, "date_precision": row.date_precision, "tick": row.tick,
                            "start_tick": row.start_tick, "end_tick": row.end_tick}
                           for row in WikiEvent.objects.filter(wiki=wiki, pk__in=event_ids).order_by("pk")]
            references = [{"id": str(row.pk), "name": row.name, "kind": row.kind}
                          for row in WikiEntry.objects.filter(wiki=wiki, pk__in=reference_ids).order_by("pk")]
            result = {"kind": kind, "version": 1, "source_edit": wiki.edit_counter, "items": items,
                "more": len(rows) > 20, "next_offset": offset + min(20, len(rows)),
                "occurrences": occurrences, "references": references}
            retain_output(result)
            return result
