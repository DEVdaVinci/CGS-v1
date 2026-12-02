"""Capture author-only symbolic interval metadata inside the read transaction."""

from .models import WikiAssertionAnchor, WikiAssertionEventBoundary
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
    if any(row["from_tick"] is None and row["id"] not in anchors for row in records):
        _bad_source()
    return result
