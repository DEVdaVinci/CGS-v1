"""Private compatible executors for author rating-preview tasks."""

AUTHOR_RATING_PROFILE = "cgs.author-rating-shared-history.v1"
LEGACY_AUTHOR_RATING_PROFILE = "cgs.author-rating-numeric.v1"
AUTHOR_FRAME_PROFILE = "cgs.author-working-frame-shared-history.v1"
LEGACY_AUTHOR_FRAME_PROFILE = "cgs.author-working-frame-numeric.v1"
AUTHOR_RESPONSE_PROFILE = "cgs.author-response-shared-history.v1"
PROPERTY_RESPONSE_PROFILE = "cgs.author-response-property-history.v2"
LEGACY_AUTHOR_RESPONSE_PROFILE = "cgs.author-response-numeric.v1"
AUTHOR_AUTHORITY_PROFILE = "cgs.author-scoped-authority.v1"
LEGACY_AUTHOR_RETENTION_SOURCE_PROFILE = "cgs.retention-source-repair.v1"
PREVIOUS_AUTHOR_RETENTION_SOURCE_PROFILE = "cgs.retention-source-repair.v2"
RETAINED_AUTHOR_RETENTION_SOURCE_PROFILE_V3 = "cgs.retention-source-repair.v3"
AUTHOR_RETENTION_SOURCE_PROFILE = "cgs.retention-source-repair.v4"
PREVIEW_RUNTIME_EPOCH = "author-knowledge-v17"


def author_rating_request(kind, request):
    return kind == "preview_rule" and request.get("purpose") in ("acquisition", "retention")


def legacy_rating_cursor_supported(cursor):
    return (isinstance(cursor, dict) and not set(cursor) - {"checks", "temporal"}
        and ("temporal" not in cursor or cursor["temporal"] in ({}, {"version": 1})))


def authority_cursor_supported(cursor):
    from .wiki_authority_profiles import authority_capture_supported
    if not isinstance(cursor, dict) or set(cursor) - {"checks", "temporal"}:
        return False
    temporal = cursor.get("temporal", {})
    return (temporal == {} or isinstance(temporal, dict) and type(temporal.get("version")) is int and temporal["version"] == 1
        and not set(temporal) - {"version", "input", "inventory", "regions", "capture"}
        and all(key not in temporal or authority_capture_supported(temporal[key]) for key in ("inventory", "capture")))


def preview_providers(purpose):
    if purpose in ("acquisition", "retention"):
        return AUTHOR_RATING_PROFILE, LEGACY_AUTHOR_RATING_PROFILE
    if purpose in ("use", "mechanism"):
        return AUTHOR_FRAME_PROFILE, LEGACY_AUTHOR_FRAME_PROFILE
    return None, None


def author_preview_provider(kind, request, *, authority=False):
    if authority:
        return AUTHOR_AUTHORITY_PROFILE
    if kind == "preview_response":
        return AUTHOR_RESPONSE_PROFILE
    if kind == "preview_repair_ranges" and request.get("assessment_kind") == "retention" and request.get("repair_version") == 2:
        return AUTHOR_RETENTION_SOURCE_PROFILE
    return preview_providers(request.get("purpose"))[0] if kind == "preview_rule" else None


def authority_preview_request(world_id, account_id, kind, request, source_edit):
    if kind != "preview_rule" or request.get("kind") != "preview":
        return False
    selection = request.get("definition", {})
    if selection.get("kind") == "saved":
        from .wiki_rule_revisions import read_rule_revision
        definition = read_rule_revision(world_id, account_id, selection["revision"], source_edit=source_edit)["definition"]
    elif selection.get("kind") == "candidate":
        definition = selection["definition"]
    else:
        return False
    return definition["registry"] == "00000000-0000-4000-8000-000000000021"


def legacy_response_cursor_supported(cursor):
    if not isinstance(cursor, dict) or set(cursor) - {"checks", "cache"}:
        return False
    cache = cursor.get("cache")
    if cache is None or cache == {}:
        return True
    return (isinstance(cache, dict) and not set(cache) - {"pieces", "retained_bytes"}
        and isinstance(cache.get("pieces"), dict) and not set(cache["pieces"]) - {"contacts", "profiles", "invocations", "unsupported"}
        and type(cache.get("retained_bytes")) is int and cache["retained_bytes"] >= 0)
