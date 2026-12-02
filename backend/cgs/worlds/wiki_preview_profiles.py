"""Private compatible executors for author rating-preview tasks."""

AUTHOR_RATING_PROFILE = "cgs.author-rating-shared-history.v1"
LEGACY_AUTHOR_RATING_PROFILE = "cgs.author-rating-numeric.v1"
AUTHOR_FRAME_PROFILE = "cgs.author-working-frame-shared-history.v1"
LEGACY_AUTHOR_FRAME_PROFILE = "cgs.author-working-frame-numeric.v1"
PREVIEW_RUNTIME_EPOCH = "author-frame-v1"


def author_rating_request(kind, request):
    return kind == "preview_rule" and request.get("purpose") in ("acquisition", "retention")


def legacy_rating_cursor_supported(cursor):
    return (isinstance(cursor, dict) and not set(cursor) - {"checks", "temporal"}
        and ("temporal" not in cursor or cursor["temporal"] in ({}, {"version": 1})))


def preview_providers(purpose):
    if purpose in ("acquisition", "retention"):
        return AUTHOR_RATING_PROFILE, LEGACY_AUTHOR_RATING_PROFILE
    if purpose in ("use", "mechanism"):
        return AUTHOR_FRAME_PROFILE, LEGACY_AUTHOR_FRAME_PROFILE
    return None, None


def author_preview_provider(kind, request):
    return preview_providers(request.get("purpose"))[0] if kind == "preview_rule" else None
