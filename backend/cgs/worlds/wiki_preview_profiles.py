"""Private compatible executors for author rating-preview tasks."""

AUTHOR_RATING_PROFILE = "cgs.author-rating-shared-history.v1"
LEGACY_AUTHOR_RATING_PROFILE = "cgs.author-rating-numeric.v1"
AUTHOR_FRAME_PROFILE = "cgs.author-working-frame-shared-history.v1"
LEGACY_AUTHOR_FRAME_PROFILE = "cgs.author-working-frame-numeric.v1"
AUTHOR_RESPONSE_PROFILE = "cgs.author-response-shared-history.v1"
LEGACY_AUTHOR_RESPONSE_PROFILE = "cgs.author-response-numeric.v1"
PREVIEW_RUNTIME_EPOCH = "author-response-v1"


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
    if kind == "preview_response":
        return AUTHOR_RESPONSE_PROFILE
    return preview_providers(request.get("purpose"))[0] if kind == "preview_rule" else None


def legacy_response_cursor_supported(cursor):
    if not isinstance(cursor, dict) or set(cursor) - {"checks", "cache"}:
        return False
    cache = cursor.get("cache")
    if cache is None or cache == {}:
        return True
    return (isinstance(cache, dict) and not set(cache) - {"pieces", "retained_bytes"}
        and isinstance(cache.get("pieces"), dict) and not set(cache["pieces"]) - {"contacts", "profiles", "invocations", "unsupported"}
        and type(cache.get("retained_bytes")) is int and cache["retained_bytes"] >= 0)
