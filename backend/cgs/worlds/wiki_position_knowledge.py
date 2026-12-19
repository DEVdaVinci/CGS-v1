"""Reviewed exact-position conclusions from an existing author state preview."""

from copy import deepcopy

from django.db import transaction

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiArtifactObservation, WikiEntry, WikiRuleWorkChunk, WikiUnitDeclarationRevision, WikiWorld
from .services import digest_json
from .wiki import can_edit, reject, wiki_access
from .wiki_schema import ACTORS, FIELDS
from .wiki_temporal_knowledge import _bounded_review, _disclosure_refs
from .wiki_work_budget import WorkBudget, charge_nodes, profile, retain_output, work_budget


POSITION_LESSON = 8
POSITION_LESSON_PROFILE = "cgs.captured-temporal-state-lesson.v2"
MAX_LESSONS = 64
UNKNOWN = "undetermined"
_COMPLETED_STATE_CAPTURE = "canonical_slot_states_capture"


def _slot_conclusion(capture, row, event, step):
    from .wiki_operational_rules import field_type
    from .wiki_temporal_expressions import _atom
    from .wiki_expressions import InvalidExpression, UNRESOLVED_UNIT
    from .wiki_unit_declarations import authored_unit_field

    slot = row["slot"]
    field, subject = slot["field"], slot["entry_id"]
    subject_kind = next(entry["kind"] for entry in capture["entries"] if entry["id"] == subject)
    result = {"subject": {"kind": subject_kind, "id": subject}, "field": field,
        "qualifier_id": slot["qualifier_id"], "member_value": deepcopy(slot["member_value"]),
        "query": {**slot["query"], "name": event["name"], "step_name": step["name"]},
        "state": row["state"], "value": None}
    if result["state"] != "value":
        return result
    packet = row["value"]
    if not isinstance(packet, dict) or "value" not in packet:
        raise ValueError("Choose an exact typed measurement or scalar state.")
    qualifier_id = slot["qualifier_id"]
    if authored_unit_field(field):
        if not qualifier_id or not packet.get("unit_pins"):
            raise ValueError("Retain the exact captured unit for this measured reading.")
        kind = ("quantity", qualifier_id)
    else:
        qualifier = ("ref", FIELDS[field].qualifier_kind) if qualifier_id else None
        try:
            kind = field_type(subject_kind, field, qualifier, FIELDS[field].many)
        except InvalidExpression as error:
            raise ValueError("Choose a temporal slot supported by the typed disclosure provider.") from error
    atom = _atom(packet, kind)
    if atom == UNRESOLVED_UNIT:
        raise ValueError("The captured unit is unresolved. Review an exact intrinsic or declared unit before teaching this quantity.")
    result["value"] = atom
    return result


def _unit_visibility(wiki, value, source_edit):
    """Validate a named measurement's immutable version and keep its proof private."""
    if value is None or not value.get("unit_version"):
        return [], False
    unit = WikiUnitDeclarationRevision.objects.filter(pk=value["unit_version"], declaration__entry_id=value["unit"],
        declaration__entry__wiki=wiki, declaration__field="unit").select_related("declaration").first()
    if unit is None or (unit.source_edit is not None and unit.source_edit > source_edit) or unit.label != value.get("unit_label"):
        raise ValueError("Retain the exact captured unit version and label before teaching this quantity.")
    citation = unit.snapshot.get("citation_id")
    return [citation] if citation else [], unit.author_only or unit.declaration.author_only


def _inventory(capture):
    labels, positions, support = {}, {}, {"orders": {}, "coverages": {}}
    for inventory in capture["captures"]:
        charge_nodes()
        for event in inventory.get("events", []):
            identity = event["id"]
            if identity in labels and labels[identity] != event["name"]:
                raise ValueError("Retain one captured occurrence name.")
            labels[identity] = event["name"]
            for step in event.get("ordered_steps", []):
                key = identity, step["id"]
                if key in positions and positions[key] != step:
                    raise ValueError("Retain one captured meaning for the named position.")
                positions[key] = step
        for kind, rows in support.items():
            for row in inventory.get(kind, []):
                charge_nodes()
                if not row.get("active"):
                    continue
                if row["id"] in rows and rows[row["id"]] != row:
                    raise ValueError("Retain one captured meaning for each supporting record.")
                rows[row["id"]] = row
    return labels, positions, support


def _packet(wiki, account_id, work_id, question, order_ids, coverage_ids):
    from .wiki_temporal_state import replay_slot_states

    record = WikiRuleWorkChunk.objects.filter(work_id=work_id, position=0, work__wiki=wiki,
        work__principal_id=account_id, work__kind="preview_rule", work__state="complete",
        work__payload__request__kind="state_assessment").select_related("work").first()
    if record is None:
        raise resource_unavailable()
    capture = record.outputs.get("capture", {})
    if (capture.get("kind") != _COMPLETED_STATE_CAPTURE or capture.get("world") != str(wiki.pk)
            or capture.get("source_edit") != record.work.source_edit or record.work.source_edit > wiki.edit_counter):
        raise ValueError("Retain the exact completed canonical state capture.")
    report = replay_slot_states(capture)
    if not 0 <= question < len(report["slots"]):
        raise resource_unavailable()
    row = report["slots"][question]
    slot = row["slot"]
    query = slot["query"]
    if query["kind"] != "occurrence" or not query.get("step_id"):
        raise ValueError("Select a captured named position within an occurrence.")
    matching = [item for item in capture["inputs"]["captures"] if item["query"] == query and item["slot"] == {
        key: slot[key] for key in ("entry_id", "field", "qualifier_id", "member_value")}]
    if len(matching) != 1:
        raise ValueError("Retain one captured exact slot and named position.")
    selected_capture = matching[0]
    labels, positions, support = _inventory(selected_capture)
    anchor = query["id"], query["step_id"]
    if anchor not in positions:
        raise ValueError("Retain the named position in this assessment.")
    event = {"id": anchor[0], "name": labels[anchor[0]]}
    public = {"kind": "temporal_assessment", "profile": POSITION_LESSON_PROFILE,
        "assessment": _slot_conclusion(selected_capture, row, event, positions[anchor]),
        "orders": [], "coverages": [], "occurrences": [], "positions": []}
    visible_events, visible_positions = {anchor[0]}, {anchor}
    for key, identities in (("orders", order_ids), ("coverages", coverage_ids)):
        ids = set(identities)
        if len(ids) != len(identities) or not ids <= support[key].keys():
            raise ValueError("Choose distinct supporting records retained by this exact state assessment.")
        for identity in sorted(ids):
            chosen = support[key][identity]
            public[key].append({name: deepcopy(value) for name, value in chosen.items()
                if name not in ("source_edit", "supersedes_id", "order_id", "coverage_id")})
            for name in ("before_id", "after_id", "from_event_id", "through_event_id"):
                if chosen.get(name):
                    visible_events.add(chosen[name])
            for boundary in ("from", "through"):
                if chosen.get(boundary + "_step_id"):
                    visible_positions.add((chosen[boundary + "_event_id"], chosen[boundary + "_step_id"]))
    if not visible_events <= labels.keys() or not visible_positions <= positions.keys():
        raise ValueError("Retain the chosen support's captured occurrence and position labels.")
    public["occurrences"] = [{"id": identity, "name": labels[identity]} for identity in sorted(visible_events)]
    public["positions"] = [{"event_id": event_id, "step_id": step_id, "name": positions[event_id, step_id]["name"]}
        for event_id, step_id in sorted(visible_positions)]
    refs = _disclosure_refs(public)
    # Authorization anchors never become taught Source references.
    unit_refs, unit_protected = _unit_visibility(wiki, public["assessment"]["value"], record.work.source_edit)
    visibility = sorted({positions[key]["source_id"] for key in visible_positions} | set(unit_refs))
    identities = set(refs) | set(visibility)
    found = dict((str(key), protected) for key, protected in WikiEntry.objects.filter(wiki=wiki, pk__in=identities)
        .values_list("pk", "author_only"))
    if set(found) != identities:
        raise resource_unavailable()
    available_positions = [{"event_id": event_id, "step_id": step_id, "name": step["name"]}
        for (event_id, step_id), step in sorted(positions.items())]
    options = {key: [{"id": identity, **{name: deepcopy(value) for name, value in chosen.items()
                   if name not in ("source_edit", "supersedes_id", "order_id", "coverage_id")}}
                   for identity, chosen in sorted(records.items())] for key, records in support.items()}
    options["occurrences"] = [{"id": identity, "name": name} for identity, name in sorted(labels.items())]
    options["positions"] = available_positions
    return record.work, public, refs, visibility, unit_protected or any(found.values()), options


def _review(wiki, account_id, work_id, question, order_ids, coverage_ids):
    try:
        return _packet(wiki, account_id, work_id, question, order_ids, coverage_ids)
    except ValueError as error:
        reject("UNSUPPORTED_POSITION_DISCLOSURE", str(error))


@_bounded_review
def review_position_lesson(world_id, account_id, work_id, position_question, order_ids, coverage_ids):
    with transaction.atomic():
        _scoped_read()
        with work_budget(WorkBudget(profile())):
            if not can_edit(wiki_access(world_id, account_id)):
                raise resource_unavailable()
            wiki = WikiWorld.objects.filter(pk=world_id).first()
            if wiki is None:
                raise resource_unavailable()
            _, public, _, _, protected, options = _review(wiki, account_id, work_id, position_question, order_ids, coverage_ids)
            result = {"kind": "named_position_disclosure", "version": 1, "source_edit": wiki.edit_counter,
                "disclosure": public, "digest": digest_json(public), "requires_author_only": protected,
                "support_options": options}
            retain_output(result)
            return result


def _same_question(lessons, assessment):
    query = assessment["query"]
    return lessons.filter(format_version=POSITION_LESSON, snapshot__kind="temporal_assessment",
        snapshot__profile=POSITION_LESSON_PROFILE, snapshot__assessment__subject=assessment["subject"],
        snapshot__assessment__field=assessment["field"], snapshot__assessment__qualifier_id=assessment["qualifier_id"],
        snapshot__assessment__member_value=assessment["member_value"], snapshot__assessment__query__kind="occurrence",
        snapshot__assessment__query__id=query["id"], snapshot__assessment__query__step_id=query["step_id"])


def prepare_position_lesson(wiki, observer, command, account_id):
    work, public, refs, visibility, protected, _ = _review(wiki, account_id, command["source_id"],
        command["position_question"], command["disclosed_order_ids"], command["disclosed_coverage_ids"])
    reviewed_digest = digest_json(public)
    if reviewed_digest != command["disclosure_digest"]:
        raise CgsError(409, "DISCLOSURE_CHANGED", "Review the exact named-position disclosure again before saving.")
    if protected and not command["author_only"]:
        reject("PRIVATE_KNOWLEDGE_REFERENCE", "Mark this lesson author only to include protected position or supporting evidence.")
    if command.get("supersedes"):
        earlier = _same_question(WikiArtifactObservation.objects.filter(pk=command["supersedes"], observer=observer),
            public["assessment"]).first()
        if earlier is None:
            raise resource_unavailable()
        if earlier.author_only and not command["author_only"]:
            reject("PRIVATE_KNOWLEDGE_REFERENCE", "A public lesson cannot expose a protected earlier lesson.")
        if earlier.learned_at > command["learned_at"]:
            reject("INVALID_KNOWLEDGE_ORDER", "A replacement assessment cannot be learned before its predecessor.")
        public["supersedes"] = str(earlier.pk)
    public["_audit"] = {"work": str(work.pk), "source_edit": work.source_edit, "question": command["position_question"],
        "disclosure_digest": reviewed_digest, "visibility_refs": visibility}
    return public, refs


def permitted_position_lesson(actor, learned_by, lesson_id, *, captured_at=None):
    from .wiki_artifact_knowledge import eligible_artifacts, public_artifact

    lesson = eligible_artifacts(actor, learned_by, captured_at=captured_at).filter(pk=lesson_id,
        format_version=POSITION_LESSON, snapshot__profile=POSITION_LESSON_PROFILE,
        snapshot__kind="temporal_assessment", snapshot___audit__has_keys=("work", "disclosure_digest", "visibility_refs")).first()
    if lesson is None:
        raise resource_unavailable()
    packet = public_artifact(lesson, lesson.public_refs)
    assessment = packet.get("assessment", {})
    query = assessment.get("query", {})
    if query.get("kind") != "occurrence" or not any(row["event_id"] == query.get("id")
            and row["step_id"] == query.get("step_id") for row in packet.get("positions", [])):
        raise resource_unavailable()
    return lesson, packet


@_bounded_review
def check_position_lesson(world_id, account_id, actor_id, lesson_id, learned_by):
    from .wiki_actor_temporal import disclosed_temporal_state
    from .wiki_artifact_knowledge import eligible_artifacts, public_artifact

    with transaction.atomic():
        _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            actor = WikiEntry.objects.filter(pk=actor_id, wiki_id=world_id, kind__in=ACTORS, author_only=False).first()
            if actor is None:
                raise resource_unavailable()
            _, selected = permitted_position_lesson(actor, learned_by, lesson_id)
            question = selected["assessment"]
            rows = list(_same_question(eligible_artifacts(actor, learned_by), question)[:MAX_LESSONS + 1])
            if len(rows) > MAX_LESSONS:
                outcome = {"state": UNKNOWN, "value": None, "evidence": []}
                coverage = "partial"
            else:
                packets = [public_artifact(row, row.public_refs) for row in rows]
                outcome = disclosed_temporal_state(packets, question)
                coverage = "complete"
            result = {"kind": "actor_named_position_state", "version": 1, "actor": str(actor.pk),
                "learned_by": learned_by, "assessment": {**question, "state": outcome["state"], "value": outcome["value"]},
                "coverage": coverage, "evidence": outcome["evidence"]}
            retain_output(result)
            return result
