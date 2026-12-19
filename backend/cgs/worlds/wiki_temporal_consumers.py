"""Dated author article projections; actor reads never enter this adapter."""

from django.db.models import Exists, OuterRef, Q

from .models import WikiAppliedTransitionEnd, WikiAssertion, WikiAssertionEventBoundary
from .wiki_records import PLAN_ORDERS
from .wiki_schema import ACTORS, FIELDS
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_article_values import read_author_article_values
from .wiki_temporal_family import read_author_family_assessment
from .wiki_temporal_incoming import read_author_incoming_assessments
from .wiki_temporal_place_context import read_author_place_context
from .wiki_temporal_reads import _rows


def _symbolic(rows):
    # Retired metadata may take the compatible path too. The actual provider
    # selects its current source; this conservative dispatch changes no fact.
    ends = WikiAssertionEventBoundary.objects.filter(assertion_id=OuterRef("pk"))
    derived = WikiAppliedTransitionEnd.objects.filter(assertion_id=OuterRef("pk"))
    return rows.annotate(_symbolic_end=(Exists(ends) | Exists(derived))).filter(Q(from_tick__isnull=True) | Q(_symbolic_end=True)).exists()


def _incoming_affected(entry):
    inverse = [key for key, field in FIELDS.items() if field.inverse or (key == "located_in" and entry.kind == "place")]
    candidates = WikiAssertion.objects.filter(entry__wiki_id=entry.wiki_id, field__in=inverse, value=str(entry.pk))
    # Check complete forward slots, including competing destinations and the
    # metadata used for ordering, party scopes and primary-goal precedence.
    related = WikiAssertion.objects.filter(entry__wiki_id=entry.wiki_id, entry_id__in=candidates.values("entry_id"),
        field__in=[*inverse, *PLAN_ORDERS.values(), "term_party"])
    return _symbolic(related)


def _family_affected(entry):
    relations = WikiAssertion.objects.filter(entry__wiki_id=entry.wiki_id, field__in=("parent", "sibling"))
    parents = relations.filter(entry=entry, field="parent").values("value")
    candidates = relations.filter(Q(entry=entry) | Q(value=str(entry.pk)) | Q(field="parent", value__in=parents))
    return _symbolic(relations.filter(Q(entry=entry) | Q(entry_id__in=candidates.values("entry_id"))))


def _place_affected(entry):
    pending, visited = {str(entry.pk)}, set()
    while pending:
        if len(visited | pending) > 128:
            raise TemporalProfileExceeded("article containment inventory")
        rows = WikiAssertion.objects.filter(entry__wiki_id=entry.wiki_id, entry_id__in=pending,
                                            field__in=("located_in", "territory"))
        if _symbolic(rows):
            return True
        parents = set(_rows(rows.filter(field="located_in").values_list("value", flat=True).distinct(),
                            128, "article containment parents"))
        visited.update(pending)
        pending = parents - visited
    return False


def dated_author_state(entry, account_id, source_edit, at):
    query = {"kind": "tick", "tick": at}
    arguments = {"source_edit": source_edit, "query": query}
    values, retained = read_author_article_values(entry.wiki_id, account_id, entry.pk, **arguments)
    result = {"values": values}
    if retained is not None:
        result["temporal_values"] = {"computation": "complete", "query": query}
    if _incoming_affected(entry):
        report, _ = read_author_incoming_assessments(entry.wiki_id, account_id, entry.pk, **arguments)
        result["incoming_assessment"] = {key: value for key, value in report.items() if key != "cases"}
        result["incoming_assessment"]["links"] = [{**row, "assessment": True, "query": query} for row in report["links"]]
        result["incoming_links"] = [row for row in result["incoming_assessment"]["links"]
            if row["state"] not in ("absent", "shadowed_by_primary")]
    if entry.kind in ACTORS and _family_affected(entry):
        report, _ = read_author_family_assessment(entry.wiki_id, account_id, entry.pk, **arguments)
        result["family_assessment"] = {key: value for key, value in report.items() if key != "cases"}
        result["family"] = {
            "parents": [row["entry_id"] for row in report["parents"] if row["state"] == "present"],
            "children": [row["entry_id"] for row in report["children"] if row["state"] == "present"],
            "siblings": [{"entry_id": row["entry_id"], "declared": row["declared_state"] == "present",
                          "shared_parent_ids": row["shared_parent_ids"]}
                         for row in report["siblings"] if row["state"] == "present"],
        }
    if entry.kind == "place":
        if "incoming_assessment" in result:
            result["_content_ids"] = [row["entry_id"] for row in result["incoming_assessment"]["links"]
                                      if row["field"] == "located_in" and row["state"] == "present"]
        if _place_affected(entry):
            report, _ = read_author_place_context(entry.wiki_id, account_id, entry.pk, **arguments)
            result["place_assessment"] = {key: value for key, value in report.items() if key != "cases"}
            result.update(place_path=report["known_path"], place_path_needs_review=report["state"] != "value",
                enclosing_territories=[{key: row[key] for key in ("place_id", "territory_id")}
                                      for row in report["territories"] if row["state"] == "present"])
    return result
