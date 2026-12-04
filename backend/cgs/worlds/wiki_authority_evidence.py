"""Owned, paged reads of saved author evidence; never rerun a question."""
from django.db import transaction
from django.db.models import F, Func, IntegerField

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiRuleWork, WikiRuleWorkChunk, WikiRuleEvaluation
from .wiki_authority_profiles import authority_capture_supported, shared_authority_capture
from .wiki_preview_profiles import AUTHOR_AUTHORITY_PROFILE
from .wiki_temporal_evidence import RegionPage, CapturedAuthorityEvents


def read_authority_preview_key(world_id, account_id, request_key, **query):
    from .wiki import wiki_access
    wiki_access(world_id, account_id)
    identity = WikiRuleWork.objects.filter(wiki_id=world_id, principal_id=account_id, kind="preview_rule",
        payload__authority_scope=True, payload__preview_key=str(request_key)).exclude(payload__has_key="actor_scope").values_list("pk", flat=True).first()
    if identity is None:
        raise resource_unavailable()
    from .wiki_preview_work import _owned, describe_preview
    work = _owned(world_id, account_id, identity)
    if work.state != "complete":
        return describe_preview(work)
    return read_authority_preview_evidence(world_id, account_id, identity, **query)


def read_authority_preview_evidence(world_id, account_id, work_id, *, historical=False, section="cases", offset=0, limit=5):
    from .wiki_preview_work import _owned, _authority_scope, _provider
    if (section not in ("cases", "revisions", "reads", "temporal_reads") or type(offset) is not int
            or not 0 <= offset <= 512 or type(limit) is not int or not 1 <= limit <= 10):
        raise ValueError("Read a bounded page of saved authority evidence.")
    with transaction.atomic():
        _scoped_read()
        work = _owned(world_id, account_id, work_id)
        if (work.control_actor_scope or not _authority_scope(work) or work.state != "complete"
                or _provider(work) != AUTHOR_AUTHORITY_PROFILE):
            raise resource_unavailable()
        if not historical and work.source_edit != work.control_source_edit:
            raise CgsError(409, "STALE_WIKI", "Explicitly reopen this preview's saved historical evidence.")
        query = WikiRuleWork.objects.filter(pk=work.pk)
        return _capture_page(query, "cursor__temporal__capture", world_id, work.source_edit,
            {"kind": "canonical_authority_preview_evidence", "work": str(work.pk)},
            lambda: WikiRuleWorkChunk.objects.values_list("outputs", flat=True).get(work=work, position=0), section, offset, limit)


def read_authority_finding_evidence(world_id, account_id, evaluation_id, *, historical=False, section="cases", offset=0, limit=5):
    from .wiki import wiki_access
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        query = WikiRuleEvaluation.objects.filter(pk=evaluation_id, subject__wiki_id=world_id)
        row = query.values("source_edit", "subject__wiki__edit_counter", "snapshots__0__kind").first()
        if row is None or row["snapshots__0__kind"] != "canonical_authority_question_snapshot":
            raise resource_unavailable()
        if not historical and row["source_edit"] != row["subject__wiki__edit_counter"]:
            raise CgsError(409, "STALE_WIKI", "Explicitly open this finding's saved historical evidence.")
        return _capture_page(query, "snapshots__0", world_id, row["source_edit"],
            {"kind": "canonical_authority_finding_evidence", "evaluation": str(evaluation_id)},
            lambda: query.values_list("result", flat=True).get(), section, offset, limit)


def _capture_page(query, path, world_id, source_edit, identity, result_loader, section, offset, limit):
    if (section not in ("cases", "revisions", "reads", "temporal_reads") or type(offset) is not int
            or not 0 <= offset <= 512 or type(limit) is not int or not 1 <= limit <= 10):
        raise ValueError("Read a bounded page of saved authority evidence.")
    header = query.values(*(path + "__" + key for key in ("kind", "version", "profile", "frame", "temporal", "definition", "bindings"))).get()
    kind, version, profile, frame = (header[path + "__" + key] for key in ("kind", "version", "profile", "frame"))
    if kind is None:
        raise CgsError(409, "AUTHORITY_EVIDENCE_UNAVAILABLE", "This partial preview has no completed authority evidence capture.")
    if not authority_capture_supported({"kind": kind, "version": version, "profile": profile, "temporal": header[path + "__temporal"]}):
        raise CgsError(426, "AUTHORITY_READER_UPDATE_REQUIRED", "Retain this captured question's compatible authority reader.")
    result = result_loader()
    if (not isinstance(frame, dict) or frame.get("world") != str(world_id)
            or frame.get("perspective") != {"kind": "canon"} or frame.get("source_edit") != source_edit
            or result.get("frame") != frame):
        raise CgsError(409, "AUTHORITY_CAPTURE_MISMATCH", "The saved result and its captured question must share one canonical source.")
    if section == "cases" and result["computation"] != "complete":
        total, items = 0, []
    elif section == "cases" and not shared_authority_capture({"version": version, "temporal": header[path + "__temporal"]}):
        total = 1
        precedence = query.values_list(path + "__precedence", flat=True).get()
        items = [{"conditions": [], "state": result["computation"], "value": result["outcome"],
            "details": {"result": result, "precedence": precedence}}] if offset == 0 else []
    else:
        collection_path = path + "__" + ("regions" if section == "cases" else section)
        # Slice in PostgreSQL: unrelated records/regions do not cross into
        # the web process just to serve a small page.
        from django.db.models.functions import Coalesce
        from django.db.models import JSONField, Value
        collection = Coalesce(F(collection_path), Value([], output_field=JSONField()))
        page = query.annotate(evidence_page=RegionPage(collection, offset=offset, end=offset + limit),
            evidence_total=Func(collection, function="jsonb_array_length", output_field=IntegerField())).values("evidence_page", "evidence_total").get()
        items, total = page["evidence_page"], page["evidence_total"]
    result = {**identity, "version": 1, "profile": profile,
        "source_edit": source_edit, "result": result, "section": section,
        "question": {"definition": header[path + "__definition"],
            "bindings": header[path + "__bindings"], "frame": frame},
        "events": query.annotate(evidence_events=CapturedAuthorityEvents(F(path))).values_list("evidence_events", flat=True).get(),
        "offset": offset, "total": total, "next_offset": offset + limit if offset + limit < total else None, "items": items}
    from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile as read_profile
    try:
        WorkBudget(read_profile()).retain(result)
    except WorkBudgetExceeded as error:
        raise CgsError(413, "AUTHORITY_EVIDENCE_TOO_LARGE", "This captured evidence page needs a compatible larger reader or a smaller page.") from error
    return result


def operational_evidence_query(query):
    from django.db.models import Case, When, Value, JSONField
    from django.db.models.functions import JSONObject
    pointer = Func(JSONObject(kind=Value("canonical_authority_evidence_ref"), version=Value(1),
        evaluation_id=F("pk"), source_edit=F("source_edit"), profile=F("snapshots__0__profile")), function="jsonb_build_array", output_field=JSONField())
    return query.defer("snapshots").annotate(_read_snapshots=Case(
        When(snapshots__0__kind="continuity_assessment", then=Func(F("snapshots__0__summary"),
            function="jsonb_build_array", output_field=JSONField())),
        When(snapshots__0__kind="canonical_authority_question_snapshot", then=pointer), default=F("snapshots"), output_field=JSONField()))


def describe_operational_snapshots(check):
    if hasattr(check, "_read_snapshots"):
        return check._read_snapshots
    if check.snapshots and check.snapshots[0].get("kind") == "continuity_assessment":
        return [check.snapshots[0]["summary"]]
    if check.snapshots and check.snapshots[0].get("kind") == "canonical_authority_question_snapshot":
        return [{"kind": "canonical_authority_evidence_ref", "version": 1, "evaluation_id": str(check.pk),
            "source_edit": check.source_edit, "profile": check.snapshots[0]["profile"]}]
    return check.snapshots
