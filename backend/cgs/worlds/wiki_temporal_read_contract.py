"""Capture author-only symbolic interval metadata inside the read transaction."""

from .models import WikiAppliedTransitionEnd, WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary
from .wiki_temporal_reads import _bad_source, _current, _source


def capture_read_intervals(wiki, response):
    article = response.get("article") or {}
    records = list(article.get("assertions", []))
    for event in [*article.get("events", []), *article.get("event_ancestors", []), *response.get("timeline", [])]:
        records.extend(event["cause_state"])
    identities = {row["id"] for row in records}
    identities.update(row["id"] for row in article.get("relationship_history", []) if row["kind"] == "fact")
    if not identities or wiki is None:
        return {}
    anchors = {str(row.assertion_id): row for row in WikiAssertionAnchor.objects.filter(
        assertion_id__in=identities, assertion__entry__wiki=wiki, source_edit__lte=wiki.edit_counter)
        .select_related("source", "assertion__opened_by")}
    boundaries = {str(row.assertion_id): row for row in _current(WikiAssertionEventBoundary, "assertion_id",
        wiki.edit_counter, assertion__entry__wiki=wiki, assertion_id__in=identities)
        .filter(active=True).select_related("source", "event")}
    result = {}
    for identity in anchors.keys() | boundaries.keys():
        anchor, boundary = anchors.get(identity), boundaries.get(identity)
        metadata = {}
        if anchor:
            _source(anchor, wiki.pk)
            if anchor.assertion.from_tick is not None or anchor.assertion.opened_by_id is None:
                _bad_source()
            metadata["start"] = {"kind": "occurrence", "id": str(anchor.assertion.opened_by_id),
                                 "name": anchor.assertion.opened_by.name}
            metadata["anchor"] = {"source_id": str(anchor.source_id), "basis": anchor.basis,
                                  "persistence": anchor.persistence, "source_edit": anchor.source_edit}
        if boundary:
            _source(boundary, wiki.pk)
            metadata["end"] = {"kind": "occurrence", "id": str(boundary.event_id), "name": boundary.event.name}
            metadata["boundary"] = {"id": str(boundary.pk), "source_id": str(boundary.source_id),
                                    "basis": boundary.basis, "source_edit": boundary.source_edit}
        result[identity] = metadata
    derived_ids = list(WikiAppliedTransitionEnd.objects.filter(assertion_id__in=identities,
        source_edit__lte=wiki.edit_counter).values_list("assertion_id", flat=True))
    if derived_ids:
        from .wiki_applied_ends import compile_temporal_source
        facts = list(WikiAssertion.objects.filter(pk__in=derived_ids, entry__wiki=wiki).select_related("entry").order_by("id"))
        _, _, _, events, _, _, derived = compile_temporal_source(wiki, wiki.edit_counter, facts,
            {row.assertion_id: row for row in anchors.values()},
            {row.assertion_id: row for row in boundaries.values()}, set(), unbound_query=True)
        event_names = {str(row.pk): row.name for row in events}
        for end in derived:
            identity = end["assertion_id"]
            if identity not in identities:
                continue
            metadata = result.setdefault(identity, {})
            metadata["applied_end"] = end
            boundary = end["boundary"]
            if end["state"] == "selected":
                metadata["derived_end"] = ({"kind": "tick", "tick": boundary["tick"]} if boundary["kind"] == "tick" else
                    {"kind": "occurrence", "id": boundary["event_id"], "name": event_names[boundary["event_id"]]})
            elif end["state"] == "undetermined":
                metadata["derived_end"] = {"kind": "unresolved", "message": "The next recorded change is unresolved."}
    if any(row["from_tick"] is None and row["id"] not in anchors for row in records):
        _bad_source()
    return result
