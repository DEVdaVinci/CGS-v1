"""Versioned article/effect projection, separate from immutable evaluator messages."""

from cgs.api import CgsError


WIKI_READ_VERSION_HEADER = "X-CGS-Wiki-Read-Version"
WIKI_READ_VERSION = "10"
POSITION_KNOWLEDGE_HEADER = "X-CGS-Position-Knowledge"


def project_artifact_knowledge(lessons, *, supports_positions):
    if supports_positions:
        return lessons

    from .wiki_ordered_rate_knowledge import ORDERED_RATE_PROFILE
    from .wiki_position_knowledge import POSITION_LESSON_PROFILE

    # Keep the authorized row and its offset. Older readers already display
    # this marker and would otherwise render the lesson as a whole event or rate.
    return [
        {"id": row["id"], "kind": "unsupported_artifact", "learned_at": row["learned_at"],
         **({"author_only": True} if row.get("author_only") else {})}
        if row.get("profile") in (POSITION_LESSON_PROFILE, ORDERED_RATE_PROFILE) else row
        for row in lessons
    ]


def require_compatible_reader(request):
    # Call only after ordinary world authorization. This is a uniform interface
    # cutover, never a signal that a particular world has symbolic data.
    if request.headers.get(WIKI_READ_VERSION_HEADER) != WIKI_READ_VERSION:
        raise CgsError(426, "WIKI_READER_UPDATE_REQUIRED",
                       f"Update the Wiki reader to version {WIKI_READ_VERSION} and reopen this page.")


def _assertion(record, intervals):
    start, end = record["from_tick"], record["until_tick"]
    overlay = intervals.get(record["id"], {})
    effective_end = overlay.get("end", {"kind": "tick", "tick": end} if end is not None else {"kind": "unbounded"})
    if effective_end["kind"] == "occurrence" and end is not None:
        effective_end = {**effective_end, "same_declared_tick": end}
    derived = overlay.get("derived_end")
    if derived and "boundary" not in overlay:
        effective_end = derived if end is None else {"kind": "earlier_of", "bounds": [{"kind": "tick", "tick": end}, derived]}
    return {
        **{key: value for key, value in record.items() if key not in ("from_tick", "until_tick")},
        "declared_interval": {"from_tick": start, "until_tick": end},
        "effective_interval": {
            "start": overlay.get("start", {"kind": "tick", "tick": start}),
            "end": effective_end,
            "start_inclusive": True, "end_inclusive": False,
        },
        **({"history_declaration": {"intent": "canonical_history", **{key: overlay[key]
            for key in ("anchor", "boundary") if key in overlay}}} if "anchor" in overlay or "boundary" in overlay else {}),
        **({"applied_transition_end": overlay["applied_end"]} if "applied_end" in overlay else {}),
    }


def _events(events, intervals):
    return [{**event, "cause_state": [_assertion(row, intervals) for row in event["cause_state"]]}
            for event in events]


def project_wiki_read(response, *, supports_positions=False):
    """Project only live article records, never captured reasons or saved results.

    Undated Overview deliberately retains its existing open-ended declaration
    selection. It is not an assertion about a fabricated present-day tick.
    """
    intervals = response.get("_temporal_intervals", {})
    result = {**{key: value for key, value in response.items() if key != "_temporal_intervals"}, "read_version": int(WIKI_READ_VERSION)}
    # Authority operands have their own typed authoring/reader path. A legacy
    # rating/operational editor cannot retain their issuer, scope and targets.
    def legacy_rules(rows):
        from .wiki_continuity import REGISTRY
        return [row for row in rows if row["definition"]["registry"] not in
            ("00000000-0000-4000-8000-000000000021", REGISTRY)]
    if "operational_rules" in result:
        from .wiki_continuity import REGISTRY
        result["continuity_questions"] = [row for row in result["operational_rules"] if row["definition"]["registry"] == REGISTRY]
        result["operational_rules"] = legacy_rules(result["operational_rules"])
    article = response.get("article")
    if article is not None:
        article = dict(article)
        if "artifact_knowledge" in article:
            article["artifact_knowledge"] = project_artifact_knowledge(
                article["artifact_knowledge"], supports_positions=supports_positions,
            )
        for key in ("operational_rules", "acquisition_rules", "retention_rules"):
            if key in article:
                article[key] = legacy_rules(article[key])
        if "assertions" in article:
            article["assertions"] = [_assertion(row, intervals) for row in article["assertions"]]
            article["overview_assertion_ids"] = [row["id"] for row in article["assertions"]
                                                 if row["effective_interval"]["end"]["kind"] == "unbounded"]
        if "relationship_history" in article:
            article["relationship_history"] = [{**row, **({"effective_interval": _assertion({**row,
                "from_tick": row["start"], "until_tick": row["end"]}, intervals)["effective_interval"]}
                if row["kind"] == "fact" else {})} for row in article["relationship_history"]]
        for key in ("events", "event_ancestors"):
            if key in article:
                article[key] = _events(article[key], intervals)
        result["article"] = article
    if "timeline" in response:
        result["timeline"] = _events(response["timeline"], intervals)
    return result
