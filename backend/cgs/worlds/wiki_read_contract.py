"""Versioned article/effect projection, separate from immutable evaluator messages."""

from cgs.api import CgsError


WIKI_READ_VERSION_HEADER = "X-CGS-Wiki-Read-Version"
WIKI_READ_VERSION = "2"


def require_compatible_reader(request):
    # Call only after ordinary world authorization. This is a uniform interface
    # cutover, never a signal that a particular world has symbolic data.
    if request.headers.get(WIKI_READ_VERSION_HEADER) != WIKI_READ_VERSION:
        raise CgsError(426, "WIKI_READER_UPDATE_REQUIRED",
                       "Update the Wiki reader to version 2 and reopen this page.")


def _assertion(record):
    start, end = record["from_tick"], record["until_tick"]
    return {
        **{key: value for key, value in record.items() if key not in ("from_tick", "until_tick")},
        "declared_interval": {"from_tick": start, "until_tick": end},
        "effective_interval": {
            "start": {"kind": "tick", "tick": start},
            "end": {"kind": "tick", "tick": end} if end is not None else {"kind": "unbounded"},
            "start_inclusive": True, "end_inclusive": False,
        },
    }


def _events(events):
    return [{**event, "cause_state": [_assertion(row) for row in event["cause_state"]]}
            for event in events]


def project_wiki_read(response):
    """Project only live article records, never captured reasons or saved results.

    Undated Overview deliberately retains its existing open-ended declaration
    selection. It is not an assertion about a fabricated present-day tick.
    """
    result = {**response, "read_version": 2}
    article = response.get("article")
    if article is not None:
        article = dict(article)
        if "assertions" in article:
            article["overview_assertion_ids"] = [row["id"] for row in article["assertions"]
                                                 if row["until_tick"] is None]
            article["assertions"] = [_assertion(row) for row in article["assertions"]]
        for key in ("events", "event_ancestors"):
            if key in article:
                article[key] = _events(article[key])
        result["article"] = article
    if "timeline" in response:
        result["timeline"] = _events(response["timeline"])
    return result
