"""An explicitly taught conversion application at one reviewed occurrence position."""
from hmac import compare_digest

from django.db import transaction
from django.utils import timezone

from cgs.api import CgsError, resource_unavailable

from .drafts import _scoped_read
from .models import WikiEntry, WikiWorld
from .services import digest_json
from .wiki import reject, wiki_access
from .wiki_schema import ACTORS
from .wiki_temporal_knowledge import _bounded_review
from .wiki_unit_conversions import MAX_CONVERSION_REVISIONS, apply_captured_conversion, capture_conversion
from .wiki_unit_knowledge import UNIT_RATE_LESSON, load_unit_rate_source, rate_record
from .wiki_work_budget import WorkBudget, charge_nodes, profile, work_budget


ORDERED_RATE_PROFILE = "cgs.captured-unit-conversion-at-position.v1"


def _position(lesson, packet):
    query = packet["assessment"]["query"]
    return {"lesson_id": str(lesson.pk), "event_id": query["id"], "step_id": query["step_id"],
        "event_name": query["name"], "step_name": query["step_name"]}


def _position_evidence(actor, learned_by, lesson_id, *, captured_at):
    from .wiki_position_knowledge import permitted_position_lesson

    lesson, packet = permitted_position_lesson(actor, learned_by, lesson_id, captured_at=captured_at)
    position = _position(lesson, packet)
    return position, digest_json({"snapshot": lesson.snapshot, "position": position})


def _review(wiki, actor, command, *, captured_at):
    row, refs = load_unit_rate_source(wiki, command["source_id"], command["author_only"])
    if not command["author_only"] and WikiEntry.objects.filter(wiki=wiki, pk__in=refs, author_only=True).exists():
        reject("PRIVATE_KNOWLEDGE_REFERENCE", "Mark this lesson author only to include a protected identity.")
    if not any(boundary and boundary["kind"] == "event_step" for boundary in row.effective.values()):
        reject("UNIT_RATE_REVIEW_NOT_NEEDED", "Use the dated rate lesson for a conversion with numeric bounds.")
    position, position_digest = _position_evidence(actor, command["learned_at"], command["unit_position_lesson_id"],
        captured_at=captured_at)
    query = {"kind": "event_step", "event_id": position["event_id"], "step_id": position["step_id"]}
    proof = capture_conversion(wiki, wiki.edit_counter, row.from_unit_id, row.to_unit_id, row.context, query)
    if proof["state"] != "value" or proof["revision_id"] != str(row.pk):
        reject("UNIT_RATE_POSITION_UNRESOLVED", "This rate is not uniquely established at the reviewed named position.")
    snapshot = {"kind": "unit_conversion", "profile": ORDERED_RATE_PROFILE,
        "rate": {**rate_record(row), "position_mode": "reviewed"},
        "_audit": {"source_id": str(row.source_id), "rate_edit": row.source_edit,
            "position": position, "position_digest": position_digest, "source_support": proof["evidence"]}}
    digest = digest_json({"world": str(wiki.pk), "observer": str(actor.pk), "source_edit": wiki.edit_counter,
        "learned_at": command["learned_at"], "author_only": command["author_only"], "snapshot": snapshot})
    return row, snapshot, refs, digest


@_bounded_review
def preview_ordered_rate_lesson(world_id, account_id, actor_id, command):
    with transaction.atomic():
        _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id, writing=True)
            wiki = WikiWorld.objects.filter(pk=world_id).first()
            actor = WikiEntry.objects.filter(wiki=wiki, pk=actor_id, kind__in=ACTORS).first() if wiki else None
            if actor is None:
                raise resource_unavailable()
            if wiki.edit_counter != command["expected_edit"]:
                raise CgsError(409, "STALE_WIKI", "Reload the current Wiki before reviewing this lesson.")
            row, snapshot, _, digest = _review(wiki, actor, command, captured_at=timezone.now())
            return {"kind": "ordered_unit_rate_review", "version": 1, "digest": digest,
                "rate": snapshot["rate"], "position": snapshot["_audit"]["position"], "source_id": str(row.source_id)}


@_bounded_review
def prepare_ordered_rate_lesson(wiki, actor, command):
    with work_budget(WorkBudget(profile())):
        row, snapshot, refs, digest = _review(wiki, actor, command, captured_at=timezone.now())
        if not compare_digest(command["disclosure_digest"], digest):
            raise CgsError(409, "STALE_UNIT_RATE_REVIEW", "Review the exact rate and named position again before teaching.")
        return row, snapshot, refs


def _permitted_pair(actor, learned_by, candidate, captured_at):
    audit = candidate.snapshot.get("_audit")
    if not isinstance(audit, dict) or not isinstance(audit.get("position"), dict):
        return None
    lesson_id = audit["position"].get("lesson_id")
    expected_digest = audit.get("position_digest")
    if not isinstance(lesson_id, str) or not isinstance(expected_digest, str):
        return None
    try:
        position, digest = _position_evidence(actor, learned_by, lesson_id, captured_at=captured_at)
    except CgsError as error:
        if error.status_code == 404:
            return None
        raise
    if position == audit["position"] and compare_digest(digest, expected_digest):
        return position
    return None


@_bounded_review
def actor_ordered_rate(world_id, account_id, actor_id, request):
    """Read a hypothetical amount from the permitted paired records only."""
    from .wiki_artifact_knowledge import eligible_artifacts
    from .wiki_expressions import UnsupportedCalculation

    unresolved = {"kind": "actor_ordered_unit_rate", "version": 1, "state": "unresolved"}
    with transaction.atomic():
        _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            actor = WikiEntry.objects.filter(wiki_id=world_id, pk=actor_id, author_only=False, kind__in=ACTORS).first()
            if actor is None:
                raise resource_unavailable()
            captured_at = timezone.now()
            learned_by = request["learned_by"]
            permitted = eligible_artifacts(actor, learned_by, captured_at=captured_at).filter(
                format_version=UNIT_RATE_LESSON, snapshot__profile=ORDERED_RATE_PROFILE, snapshot__kind="unit_conversion",
                snapshot__rate__position_mode="reviewed", unit_conversion_revision__isnull=False)
            lesson = permitted.filter(pk=request["rate_lesson_id"]).first()
            if lesson is None:
                return unresolved
            pair = _permitted_pair(actor, learned_by, lesson, captured_at)
            if pair is None or pair["lesson_id"] != request["position_lesson_id"]:
                return unresolved
            rate = lesson.snapshot["rate"]
            candidates = list(permitted.filter(snapshot__rate__from_unit_id=rate["from_unit_id"],
                snapshot__rate__to_unit_id=rate["to_unit_id"], snapshot__rate__context_ids=rate["context_ids"],
                snapshot___audit__position__event_id=pair["event_id"], snapshot___audit__position__step_id=pair["step_id"])
                [:MAX_CONVERSION_REVISIONS + 1])
            if len(candidates) > MAX_CONVERSION_REVISIONS:
                return unresolved
            latest = {}
            for candidate in candidates:
                charge_nodes()
                exact = candidate.snapshot["rate"]
                if exact["revision_id"] != str(candidate.unit_conversion_revision_id):
                    return unresolved
                if candidate.pk != lesson.pk and _permitted_pair(actor, learned_by, candidate, captured_at) is None:
                    continue
                identity = exact["conversion_id"]
                source_edit = candidate.snapshot["_audit"]["rate_edit"]
                if identity not in latest or source_edit > latest[identity][0]:
                    latest[identity] = (source_edit, exact["revision_id"])
            if len(latest) != 1:
                return {**unresolved, "state": "conflict"}
            if next(iter(latest.values()))[1] != rate["revision_id"]:
                return {**unresolved, "state": "superseded"}
            try:
                converted = apply_captured_conversion(request["amount"], {**rate, "state": "value"})
            except UnsupportedCalculation:
                return {**unresolved, "state": "unsupported"}
            return {**unresolved, "state": "value", "amount": converted,
                "unit_version_id": rate["to_unit_id"], "unit_label": rate["to_label"], "position": pair,
                "rate_lesson_id": str(lesson.pk), "rate_revision_id": rate["revision_id"], "learned_by": learned_by}
