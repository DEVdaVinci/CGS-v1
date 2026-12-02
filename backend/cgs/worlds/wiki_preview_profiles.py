"""Private compatible executors for author rating-preview tasks."""

AUTHOR_RATING_PROFILE = "cgs.author-rating-shared-history.v1"
LEGACY_AUTHOR_RATING_PROFILE = "cgs.author-rating-numeric.v1"
PREVIEW_RUNTIME_EPOCH = "author-rating-v1"


def author_rating_request(kind, request):
    return kind == "preview_rule" and request.get("purpose") in ("acquisition", "retention")


def legacy_rating_cursor_supported(cursor):
    return (isinstance(cursor, dict) and not set(cursor) - {"checks", "temporal"}
        and ("temporal" not in cursor or cursor["temporal"] in ({}, {"version": 1})))
