"""Resolve an exact published Wiki identity to the caller's private draft."""

from uuid import UUID

from cgs.api import CgsError, resource_unavailable
from cgs.worlds.models import WikiEntry, WikiEvent
from .access import authority
from .models import AuthoringRecord, AuthoringSession, AuthoringSource


def _identifier(value):
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _allowed_source_sessions(record, owner_id, authority_cache):
    """Verify actual source ownership and current authority, not locator metadata.

    Return local sessions that can reopen this record. A reused private source
    can live in the caller's personal workspace and remains authorized there;
    it must never be selected as the destination session for the world record.
    """
    source_ids = set()
    for anchor in record.evidence:
        if not isinstance(anchor, dict):
            return None
        if "source_id" not in anchor:
            if "quote" in anchor or "source_session_id" in anchor:
                return None
            continue
        source_id = _identifier(anchor["source_id"])
        if source_id is None:
            return None
        source_ids.add(source_id)
    sources = {source_id: (session_id, workspace_id, world_id)
               for source_id, session_id, workspace_id, world_id in AuthoringSource.objects.filter(
        pk__in=source_ids, session__workspace__owner_id=owner_id,
    ).values_list("pk", "session_id", "session__workspace_id", "session__workspace__world_id")}
    if source_ids != sources.keys():
        return None
    sessions = []
    for anchor in reversed(record.evidence):
        if "source_id" not in anchor:
            continue
        session_id, workspace_id, world_id = sources[_identifier(anchor["source_id"])]
        declared = anchor.get("source_session_id")
        if declared is not None and _identifier(declared) != session_id:
            return None
        if world_id not in authority_cache:
            try:
                authority(owner_id, world_id, capability={"read_source"})
            except CgsError:
                authority_cache[world_id] = False
            else:
                authority_cache[world_id] = True
        if not authority_cache[world_id]:
            return None
        if workspace_id == record.workspace_id and session_id not in sessions:
            sessions.append(session_id)
    return sessions


def _record_session(record, source_sessions):
    if source_sessions:
        return source_sessions[0]
    # Reuse and manually authored records may lack a local source session.
    # Prefer attributable, actual destination history over unrelated sessions.
    proposal_session = record.history.filter(
        proposal__run__session__workspace_id=record.workspace_id,
    ).order_by("-revision").values_list("proposal__run__session_id", flat=True).first()
    if proposal_session:
        return proposal_session
    for result in record.history.filter(
        receipt__operation="reuse_personal", receipt__workspace_id=record.workspace_id,
    ).order_by("-revision").values_list("receipt__result", flat=True):
        destination = _identifier(result.get("session_id"))
        if destination and AuthoringSession.objects.filter(pk=destination, workspace_id=record.workspace_id).exists():
            return destination
    return AuthoringSession.objects.filter(workspace_id=record.workspace_id).order_by(
        "-updated_at", "id",
    ).values_list("id", flat=True).first()


def authoring_origins(owner, world_id, canonical_kind, canonical_id):
    """Return only active, authorized records with exact canonical mappings."""
    authority(owner.pk, world_id, capability={"read_source"})
    if canonical_kind == "entry":
        record_kind = WikiEntry.objects.filter(pk=canonical_id, wiki_id=world_id).values_list("kind", flat=True).first()
        if record_kind is None:
            raise resource_unavailable()
    elif canonical_kind == "event":
        if not WikiEvent.objects.filter(pk=canonical_id, wiki_id=world_id).exists():
            raise resource_unavailable()
        record_kind = "event"
    else:
        raise resource_unavailable()
    # WikiEntry/Event's public manager applies the normal author-view publication
    # visibility. Character-view results are never sources for this endpoint.
    records = AuthoringRecord.objects.filter(
        workspace__owner_id=owner.pk, workspace__world_id=world_id, active=True,
        canonical_id=canonical_id, canonical_kind=canonical_kind, kind=record_kind,
    ).order_by("id")
    known_authority = {world_id: True}
    origins = []
    for record in records:
        source_sessions = _allowed_source_sessions(record, owner.pk, known_authority)
        if source_sessions is None:
            continue
        session_id = _record_session(record, source_sessions)
        if session_id is None:
            continue
        origins.append({"id": str(record.pk), "title": record.payload["title"], "kind": record.kind,
                        "session_id": str(session_id), "revision": record.revision})
    return {"records": origins}
