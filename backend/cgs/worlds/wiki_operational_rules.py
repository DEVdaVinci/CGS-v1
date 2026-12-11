"""Author-scoped typed operational rules; no credential or load fixture branches."""

from django.db import connection, transaction

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiRuleEvaluation, WikiRuleRevision, WikiWorld
from .wiki import entry_for, reject, wiki_access
from .wiki_expressions import InvalidExpression, evaluate_expression, validate_expression
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_revisions import _rule_bounds, matches_rule_time
from .wiki_schema import ACTORS, ENTITY_KINDS, FIELDS, MEASURED_FIELDS


FIXED_UNITS = {"mass_kg": "kg", "height_cm": "cm", "width_cm": "cm", "length_cm": "cm", "actual_rating": "rating_level"}
FIXED_OPERATIONAL_PURPOSES = ("compliance", "feasibility", "classification", "formula")
OPERATIONAL_PURPOSES = (*FIXED_OPERATIONAL_PURPOSES, "decision", "progression")
CAPTURED_READ_PURPOSES = ("classification", "formula")


def operational_domain(purpose):
    return "quantity" if purpose == "formula" else purpose


def entry_kinds(kind):
    return ACTORS if kind == "character" else (kind,)


def field_type(subject_kind, key, qualifier, link=False):
    field = FIELDS.get(key)
    if field is None or not set(entry_kinds(subject_kind)) <= set(field.kinds):
        raise InvalidExpression("The field is unavailable for the chosen subject type.")
    if qualifier is not None and qualifier != ("ref", field.qualifier_kind):
        raise InvalidExpression("Choose a compatible field qualifier.")
    if field.qualifier_required and qualifier is None:
        raise InvalidExpression("This field requires a qualifier.")
    if field.many and not link:
        raise InvalidExpression("Use a relationship lookup for a repeated field.")
    if link and not field.target_kinds:
        raise InvalidExpression("Choose a relationship with a declared target type.")
    if link and len(field.target_kinds) > 1:
        # A lookup tests membership. It never returns an untyped scalar field.
        return "ref", "entity"
    if field.value_kind in ("integer", "decimal"):
        if link:
            raise InvalidExpression("Relationship lookup requires a reference field.")
        if key in MEASURED_FIELDS and key not in FIXED_UNITS:
            raise InvalidExpression("This measured field needs its registered unit profile before rule use.")
        return "quantity", FIXED_UNITS.get(key, "scalar")
    if field.value_kind == "reference" and len(field.target_kinds) == 1:
        return "ref", field.target_kinds[0]
    if field.value_kind in ("text", "entry_kind") or field.choices:
        return "text", None
    raise InvalidExpression("This field type is not supported by the typed rule reader.")


def validate_operational_definition(wiki, definition):
    from .wiki_continuity import REGISTRY, validate_question
    if definition["registry"] == REGISTRY:
        from .wiki_authority_runtime import require_authority_runtime
        from django.conf import settings
        require_authority_runtime(force=True)
        if not getattr(settings, "WIKI_CONTINUITY_WRITES", False):
            raise CgsError(503, "CONTINUITY_UNAVAILABLE", "Enable the compatible continuity reader before authoring.")
        return validate_question(wiki, definition)
    from .wiki_authority_definitions import AUTHORITY_REGISTRY, validate_authority_definition
    if definition["registry"] == AUTHORITY_REGISTRY:
        return validate_authority_definition(wiki, definition)
    from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1, validate_temporal_definition
    if definition["registry"] == TEMPORAL_REGISTRY_V1:
        return validate_temporal_definition(wiki, definition)
    if (definition["registry"] != RATING_REGISTRY_V1 or definition.get("stages")
        or definition.get("result_domain") != operational_domain(definition["purpose"])
        or definition["purpose"] not in FIXED_OPERATIONAL_PURPOSES
        or set(definition["roles"]) != {"subject"}
        or definition["roles"]["subject"] not in (*ENTITY_KINDS, "character")):
        reject("INVALID_OPERATIONAL_RULE", "Choose one typed subject and a supported operational result.")
    effective = definition["effective"]
    if effective["kind"] != "constraints" or any(term["kind"] not in ("exact", "lower", "upper") for term in effective.get("terms", [])):
        reject("UNSUPPORTED_EFFECTIVE_TIME", "Choose supported effective time bounds.")
    start, end = _rule_bounds(effective["terms"])
    if start > end:
        reject("EMPTY_EFFECTIVE_TIME", "Choose effective dates that share at least one tick.")
    for source in definition["source"]:
        entry_for(wiki, source["id"], "source")
        if source["kind"] != "source":
            reject("INVALID_RULE_SOURCE", "Choose a Source record for rule provenance.")
    from .wiki_unit_conversions import authorize_unit_operand
    from .wiki_unit_declarations import unit_slot_type

    pending = [definition["expression"]]
    while pending:
        node = pending.pop()
        try:
            authorize_unit_operand(wiki, node)
        except InvalidExpression as error:
            reject("INVALID_TYPED_EXPRESSION", str(error))
        if node["kind"] == "const" and node["value"]["kind"] == "ref":
            ref = node["value"]["ref"]
            entry = entry_for(wiki, ref["id"])
            if entry.kind not in entry_kinds(ref["kind"]):
                reject("INVALID_RULE_REFERENCE", "Choose references with the declared type in this Wiki.")
        if node["kind"] == "call":
            pending.extend(node["args"])
            pending.extend(node["bindings"].values())
    try:
        result = validate_expression(definition["expression"], field_type, definition["roles"],
            typed_read=unit_slot_type, authored_conversions=True)
        if definition["purpose"] == "classification":
            if result[0] != "ref":
                raise InvalidExpression("A classification must return a typed classification entry.")
        elif definition["purpose"] == "formula":
            if result[0] != "quantity":
                raise InvalidExpression("A quantity formula must return a quantity with a unit.")
        elif result != ("boolean", None):
            raise InvalidExpression("A compliance or feasibility rule must return a predicate.")
    except InvalidExpression as error:
        reject("INVALID_TYPED_EXPRESSION", str(error))


def evaluate_operational(world_id, account_id, definition, bindings, tick, expected_edit, *,
                         rating_overlay=None, replan_temporal=False, captured_reads=None):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        if wiki.edit_counter != expected_edit:
            raise CgsError(409, "STALE_WIKI", "This Wiki changed before you evaluated.", conflict_revision=wiki.edit_counter)
        validate_operational_definition(wiki, definition)
        if set(bindings) != {"subject"} or bindings["subject"]["kind"] != definition["roles"]["subject"]:
            reject("INVALID_RULE_BINDING", "Bind the declared subject type.")
        subject = entry_for(wiki, bindings["subject"]["id"])
        if subject.kind not in entry_kinds(bindings["subject"]["kind"]):
            raise resource_unavailable()
        from .wiki_fixed_temporal import NeedsJointFixedRead, capture_numeric_read, slot_has_history, world_has_history
        history = world_has_history(wiki) if replan_temporal else False
        classified = {}

        def read(ref, field_key, qualifier):
            entry = entry_for(wiki, ref["id"])
            if entry.kind not in entry_kinds(ref["kind"]):
                raise resource_unavailable()
            if (rating_overlay is not None and ref["id"] == str(subject.pk) and field_key == "actual_rating"
                    and qualifier and qualifier["id"] in rating_overlay):
                atom = {"kind": "quantity", "decimal": format(rating_overlay[qualifier["id"]], "f"), "unit": "rating_level"}
                return [atom], [], {"subject": ref, "field": field_key, "qualifier": qualifier, "tick": tick,
                    "evidence": [], "empty": False}
            key = str(entry.pk), field_key, qualifier["id"] if qualifier else None
            if history:
                if key not in classified:
                    classified[key] = slot_has_history(wiki, entry, field_key, key[2], tick=tick)
                if classified[key]:
                    raise NeedsJointFixedRead()
            atoms, evidence, dependency = capture_numeric_read(entry, ref, field_key, qualifier, tick)
            if captured_reads is not None:
                captured_reads.update((item["id"], item) for item in evidence)
            return atoms, evidence, dependency

        if not matches_rule_time(definition["effective"]["terms"], tick):
            return None, [], [], "outside"
        from .wiki_temporal_source import temporal_visible_source
        from .wiki_unit_conversions import capture_conversion

        def conversion(source, target, context):
            return capture_conversion(wiki, temporal_visible_source(world_id, expected_edit, nested=True),
                source["unit_version"], target["unit_version"], [ref["id"] for ref in context], {"kind": "tick", "tick": tick})

        try:
            value, reasons, dependencies = evaluate_expression(
                definition["expression"], bindings, read, capture_conversion=conversion)
        except InvalidExpression as error:
            raise CgsError(422, "RULE_CALCULATION_FAILED", str(error)) from error
        return value, reasons, dependencies, "applies"


from .wiki_work_budget import candidate_check


@candidate_check
def operational_result(world_id, account_id, definition, bindings, frame, revisions):
    from .wiki_authority_definitions import AUTHORITY_REGISTRY
    if definition["registry"] == AUTHORITY_REGISTRY:
        from .wiki_authority import authority_result
        from .wiki_temporal_work import temporal_continuation
        return authority_result(world_id, account_id, definition, bindings, frame, revisions, _cache=temporal_continuation())
    from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1, temporal_operational_result
    if definition["registry"] == TEMPORAL_REGISTRY_V1:
        return temporal_operational_result(world_id, account_id, definition, bindings, frame, revisions)
    from .wiki_fixed_temporal import NeedsJointFixedRead
    captured_reads = {} if definition["purpose"] in CAPTURED_READ_PURPOSES else None
    try:
        value, reasons, dependencies, applicability = evaluate_operational(
            world_id, account_id, definition, bindings, frame["time"]["terms"][0]["tick"], frame["source_edit"],
            replan_temporal=True, captured_reads=captured_reads)
    except NeedsJointFixedRead:
        return temporal_operational_result(world_id, account_id, definition, bindings, frame, revisions, fixed_registry=True)
    snapshots = {item["id"]: item for reason in reasons for item in reason["evidence"]}
    if captured_reads:
        snapshots.update(captured_reads)
    for reason in reasons:
        refs = {item["id"]: item.get("kind", "assertion") for item in reason["evidence"]}
        reason["evidence"] = [{"id": identity, "kind": kind} for identity, kind in refs.items()]
    # The first 100 reasons are a UI page. Result v1 can carry up to 512.
    exhausted = len(reasons) > 512 or len(snapshots) > 512
    return {
        "kind": "result", "version": 1, "frame": frame, "revisions": revisions,
        "applicability": applicability, "computation": "exhausted" if exhausted else "complete",
        "outcome": {"type": operational_domain(definition["purpose"]), "value": value} if value and not exhausted else None,
        "reasons": reasons[:512], "effects": [], "coverage": "partial" if exhausted else "complete",
        "outstanding": ["Diagnostic or evidence projection limit reached."] if exhausted else [],
        "visible_dependencies": [{"id": identity, "kind": snapshots[identity].get("kind", "assertion")}
            for identity in list(snapshots)[:512]],
    }, list(snapshots.values()), dependencies


def check_status(result):
    if result["applicability"] == "outside":
        return "outside"
    value = (result.get("outcome") or {}).get("value", {})
    if (result.get("outcome") or {}).get("type") == "classification" and value.get("kind") == "ref":
        return "classified"
    if (result.get("outcome") or {}).get("type") == "quantity" and value.get("kind") == "quantity":
        return "calculated"
    if (result.get("outcome") or {}).get("type") == "progression" and value.get("kind") == "quantity":
        return "assessed"
    return ("passed" if value["value"] else "failed") if value.get("kind") == "boolean" else "unresolved"


def record_operational_check(wiki, command, account_id):
    revision = WikiRuleRevision.objects.filter(pk=command["revision_id"], family__entry__wiki=wiki).first()
    if revision is None or revision.definition["purpose"] not in OPERATIONAL_PURPOSES:
        raise resource_unavailable()
    subject = entry_for(wiki, command["subject_id"])
    from .wiki_continuity import REGISTRY
    if revision.definition["registry"] == REGISTRY:
        validate_operational_definition(wiki, revision.definition)
        from .models import WikiEvent
        if not WikiEvent.objects.filter(wiki=wiki, pk=command.get("occurrence_id")).exclude(node_kind="group").exists():
            reject("INVALID_CONTINUITY_EVENT", "Select a recorded occurrence in this Wiki.")
    from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1
    from .wiki_temporal_work import preparing_temporal
    from .wiki_fixed_temporal import world_has_history
    check_id = None
    if revision.definition["purpose"] == "progression":
        from uuid import uuid5
        from .models import WikiEvent
        occurrence_id = command.get("occurrence_id")
        if not occurrence_id or not WikiEvent.objects.filter(pk=occurrence_id, wiki=wiki).exclude(node_kind="group").exists():
            reject("INVALID_PROGRESSION_OCCURRENCE", "Choose the recorded occurrence for this progression assessment.")
        expected = {"subject": {"id": str(subject.pk), "kind": revision.definition["roles"]["subject"]},
            "occurrence": {"id": str(occurrence_id), "kind": "occurrence"}}
        if command.get("bindings") != expected:
            reject("INVALID_PROGRESSION_BINDING", "Bind the subject and the selected occurrence.")
        check_id = uuid5(wiki.pk, f"progression:{revision.family_id}:{subject.pk}:{occurrence_id}")
        previous = WikiRuleEvaluation.objects.filter(check_id=check_id).order_by("-source_edit").first()
        if previous:
            return previous.pk, set()
    identity = {"check_id": check_id} if check_id else {}
    if preparing_temporal() == "candidate" and (revision.definition["registry"] in (TEMPORAL_REGISTRY_V1, REGISTRY) or world_has_history(wiki)):
        row = WikiRuleEvaluation.objects.create(revision=revision, subject=subject, tick=command.get("tick"),
            occurrence_id=command.get("occurrence_id"), source_edit=wiki.edit_counter + 1, result={},
            snapshots=[{"kind": "temporal_check_inputs", "version": 1, "bindings": command.get("bindings")}], **identity)
        return row.pk, set()
    evaluation = _save_check(wiki, revision, subject, command.get("tick"), command["policy"], account_id,
        occurrence_id=command.get("occurrence_id"), bindings=command.get("bindings"), check_id=check_id)
    return evaluation.pk, set()


def _save_check(wiki, revision, subject, tick, policy, account_id, previous=None, *, occurrence_id=None, bindings=None, check_id=None):
    result = _evaluate_and_save_check(wiki, revision, subject, tick, policy, account_id, previous,
        occurrence_id=occurrence_id, bindings=bindings, check_id=check_id)
    from .wiki_analysis_indexes import publish_context
    publish_context(wiki, "operational", result)
    return result


def _evaluate_and_save_check(wiki, revision, subject, tick, policy, account_id, previous=None, *, occurrence_id=None, bindings=None, check_id=None):
    definition = revision.definition
    binding = {"id": str(subject.pk), "kind": definition["roles"]["subject"]}
    frame = {"world": str(wiki.pk), "branch": str(wiki.pk), "source_edit": wiki.edit_counter,
             "perspective": {"kind": "canon"}, "time": {"kind": "undefined"} if occurrence_id else
             {"kind": "constraints", "terms": [{"kind": "exact", "tick": tick}]}}
    from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1, temporal_operational_result
    temporal = definition["registry"] == TEMPORAL_REGISTRY_V1
    from .wiki_continuity import REGISTRY, continuity_result
    if definition["registry"] == REGISTRY:
        result, snapshots, dependencies = continuity_result(wiki, account_id, revision, subject, occurrence_id, bindings, frame)
    elif temporal:
        if bindings is None or bindings.get("subject") != binding:
            reject("INVALID_RULE_BINDING", "Bind this check's subject and every declared temporal role.")
        if occurrence_id is not None:
            node = definition["expression"]
            if node.get("operator") != "O13":
                reject("INVALID_CHECK_OCCURRENCE", "Declare the saved check's governing occurrence in its root scope.")
            operand = node["bindings"]["occurrence"]
            ref = bindings.get(operand["name"]) if operand["kind"] == "role" else operand["value"]["ref"]
            if ref != {"id": str(occurrence_id), "kind": "occurrence"}:
                reject("INVALID_CHECK_OCCURRENCE", "The root scope must bind the saved check's occurrence.")
        from .wiki_temporal_source import temporal_visible_source
        visible = temporal_visible_source(wiki.pk, wiki.edit_counter, nested=connection.in_atomic_block)
        candidates = list(revision.family.revisions.filter(source_edit__lte=visible).order_by("revision")[:513])
        if len(candidates) > 512:
            from .wiki_temporal import TemporalProfileExceeded
            raise TemporalProfileExceeded("temporal revision lineage")
        rows = [{"id": str(row.pk), "supersedes": str(row.supersedes_id) if row.supersedes_id else None,
                 "definition": row.definition} for row in candidates]
        result, snapshots, dependencies = temporal_operational_result(wiki.pk, account_id, definition, bindings,
            frame, [row["id"] for row in rows], revision_candidates=rows)
    else:
        from .wiki_authority_definitions import AUTHORITY_REGISTRY, literal_ref
        authority = definition["registry"] == AUTHORITY_REGISTRY
        if authority and occurrence_id is not None:
            operand = definition["expression"]["bindings"].get("occurrence")
            if operand is None or literal_ref(operand, "occurrence")["id"] != str(occurrence_id):
                reject("INVALID_CHECK_OCCURRENCE", "Bind the occurrence explicitly declared by this authority question.")
        elif occurrence_id is not None:
            reject("UNSUPPORTED_CHECK_CONTEXT", "This pinned registry requires its original exact-tick subject context.")
        if bindings is not None:
            reject("UNSUPPORTED_CHECK_CONTEXT", "This pinned registry requires its original exact-tick subject context.")
        result, snapshots, dependencies = operational_result(wiki.pk, account_id, definition, {"subject": binding}, frame, [str(revision.pk)])
    root_placeholder = previous is not None and not previous.result
    unchanged = previous and not root_placeholder and (previous.revision_id, previous.result["outcome"], previous.result["reasons"], previous.dependencies) == (
        revision.pk, result["outcome"], result["reasons"], dependencies)
    joint_capture = snapshots and snapshots[0].get("kind") in (
        "canonical_temporal_expression_snapshot", "canonical_authority_question_snapshot", "continuity_assessment")
    if (temporal or joint_capture) and previous and not root_placeholder:
        unchanged = _same_temporal_check(previous, result, snapshots, dependencies)
    elif unchanged and definition["purpose"] in CAPTURED_READ_PURPOSES:
        unchanged = previous.snapshots == snapshots
    if unchanged:
        return previous
    missing_evidence = (
        definition["registry"] == RATING_REGISTRY_V1 and not joint_capture
        and result["computation"] == "complete" and result["coverage"] == "complete"
        and (result.get("outcome") or {}).get("value", {}).get("kind") == "unknown"
    )
    if policy == "strict" and check_status(result) in ("failed", "unresolved") and not missing_evidence:
        reject("RULE_REQUIREMENT_FAILED", "Resolve the rule finding or save with a flag.")
    result["frame"]["source_edit"] = wiki.edit_counter + 1
    if root_placeholder:
        previous.result, previous.snapshots, previous.dependencies = result, snapshots, dependencies
        previous.save(update_fields=["result", "snapshots", "dependencies"])
        return previous
    stable_id = previous.check_id if previous else check_id
    arguments = {"check_id": stable_id} if stable_id else {}
    return WikiRuleEvaluation.objects.create(
        revision=revision, subject=subject, tick=tick, occurrence_id=occurrence_id, source_edit=wiki.edit_counter + 1,
        result=result, snapshots=snapshots, dependencies=dependencies, **arguments,
    )


def operational_recheck_scope(wiki, command, impact=None):
    from .wiki_direct_discovery import DIRECT_CAPTURE
    from .wiki_temporal_work import preparing_temporal
    if command["op"] == "record_rule_evaluation" and preparing_temporal() == "candidate":
        return WikiRuleEvaluation.objects.filter(revision_id=command["revision_id"], subject_id=command["subject_id"],
            source_edit=wiki.edit_counter + 1, result={})
    if command["op"] in ("record_rule_evaluation", "record_artifact_observation"):
        return WikiRuleEvaluation.objects.none()
    checks = WikiRuleEvaluation.objects.filter(subject__wiki=wiki).exclude(
        snapshots__contains=[DIRECT_CAPTURE]).order_by("check_id", "-source_edit").distinct("check_id")
    if command["op"] in ("record_learned_ability", "correct_learned_ability"):
        from .wiki_continuity import REGISTRY
        checks = checks.filter(revision__definition__registry=REGISTRY)
    identities = impact.identities("operational") if impact is not None else None
    if identities is not None:
        checks = checks.filter(check_id__in=identities)
    return checks


def refresh_operational_checks(wiki, command, account_id, impact=None):
    checks = operational_recheck_scope(wiki, command, impact)
    policy = command.get("policy", wiki.rule_policy)
    repair = command["op"] in ("save_definition_revision", "apply_repair", "apply_retention_repair", "apply_operational_repair")
    for check in checks.select_related("revision__family", "subject"):
        from .wiki_continuity import REGISTRY
        if check.revision.definition["registry"] == REGISTRY:
            _save_check(wiki, check.revision, check.subject, None, command.get("policy", wiki.rule_policy),
                account_id, previous=check, occurrence_id=check.occurrence_id, bindings=check.snapshots[0]["bindings"])
            continue
        from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1
        from .wiki_authority_definitions import AUTHORITY_REGISTRY
        if check.revision.definition["registry"] == AUTHORITY_REGISTRY:
            # Carry the head; the captured authority provider resolves the
            # explicit supersession lineage separately in every placement.
            _save_check(wiki, check.revision.family.revisions.latest("revision"), check.subject, check.tick,
                policy if repair else wiki.rule_policy,
                account_id, previous=check, occurrence_id=check.occurrence_id)
            continue
        if check.revision.definition["registry"] == TEMPORAL_REGISTRY_V1:
            _save_check(wiki, check.revision, check.subject, check.tick,
                policy if repair or command["op"] == "record_rule_evaluation" else wiki.rule_policy,
                account_id, previous=check, occurrence_id=check.occurrence_id,
                bindings=check.snapshots[0]["bindings"])
            continue
        candidates = check.revision.family.revisions.order_by("-revision")
        revision = next((row for row in candidates if matches_rule_time(row.definition["effective"]["terms"], check.tick)), None)
        # A revision outside the frame still records the outside result, retaining
        # the former association and its evidence rather than deleting history.
        revision = revision or candidates.first()
        _save_check(wiki, revision, check.subject, check.tick,
                    policy if repair else wiki.rule_policy,
                    account_id, previous=check)


def describe_check(check):
    from .wiki_authority_evidence import describe_operational_snapshots
    repair_measurements = check.tick is not None and check.revision.definition["purpose"] in ("compliance", "feasibility") and any(
        field.value_kind in ("decimal", "integer") and read.get("evidence")
        for read in check.dependencies if (field := FIELDS.get(read.get("field"))) is not None)
    return {"id": str(check.pk), "check_id": str(check.check_id), "revision_id": str(check.revision_id),
            "entry_id": str(check.revision.family.entry_id), "subject_id": str(check.subject_id), "tick": check.tick,
            "source_edit": check.source_edit, "status": check_status(check.result), "result": check.result,
            "snapshots": describe_operational_snapshots(check), **({"repair_measurements": True} if repair_measurements else {}),
            **({"occurrence_id": str(check.occurrence_id)} if check.occurrence_id else {})}


def _same_temporal_check(previous, result, snapshots, dependencies):
    def semantic(value):
        if isinstance(value, dict):
            return {key: semantic(item) for key, item in value.items() if key not in ("source_edit", "source_mode")}
        return [semantic(item) for item in value] if isinstance(value, list) else value
    def captures(rows):
        return [semantic({key: value for key, value in row.items() if key != "id"}) for row in rows]
    return (previous.result["outcome"] == result["outcome"]
        and previous.result["applicability"] == result["applicability"]
        and previous.result["outstanding"] == result["outstanding"]
        and previous.dependencies == dependencies and captures(previous.snapshots) == captures(snapshots))
