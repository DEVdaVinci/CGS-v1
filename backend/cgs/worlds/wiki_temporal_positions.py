"""Validate exact or occurrence questions without inventing a clock position."""

from cgs.api import CgsError, resource_unavailable
from .models import WikiEvent
from .wiki_schema import MAX_CLOCK


def validate_query_position(wiki, query):
    if isinstance(query, dict) and query.get("kind") == "tick" and set(query) == {"kind", "tick"}:
        if type(query["tick"]) is int and 0 <= query["tick"] <= MAX_CLOCK:
            return
    elif isinstance(query, dict) and query.get("kind") == "occurrence" and set(query) == {"kind", "id"}:
        if WikiEvent.objects.filter(wiki=wiki, pk=query["id"]).exclude(node_kind="group").exists():
            return
        raise resource_unavailable()
    raise CgsError(422, "INVALID_TEMPORAL_POSITION", "Choose one exact world-clock tick or occurrence.")
