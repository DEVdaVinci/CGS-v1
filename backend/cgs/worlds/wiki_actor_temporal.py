"""Permitted temporal lesson values; this module never fetches canonical state."""

from copy import deepcopy
import json
from uuid import NAMESPACE_URL, uuid5

from .wiki_temporal_knowledge import ACTOR_TEMPORAL_PROFILE, TEMPORAL_LESSON_PROFILE
from .wiki_position_knowledge import POSITION_LESSON_PROFILE
from .wiki_work_budget import charge_nodes


def known_occurrences(actor, learned_by, *, offset=0, captured_at=None):
    """Names/identities explicitly taught by permitted packets, before paging.

    A constant occurrence reference in a taught rule conveys its identity only.
    No live event name/date, canonical count or hidden lesson supplies a label.
    """
    from django.db import connection
    from cgs.api import CgsError
    from .models import WikiArtifactObservation
    from .wiki_artifact_knowledge import eligible_artifacts
    from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, retain_output, work_budget
    permitted = eligible_artifacts(actor, learned_by, captured_at=captured_at).order_by().values("pk")
    sql, parameters = permitted.query.sql_with_params()
    table = connection.ops.quote_name(WikiArtifactObservation._meta.db_table)
    try:
        with work_budget(WorkBudget(profile())):
            with connection.cursor() as cursor:
                cursor.execute(f"""SELECT disclosed->>'id',
                    COALESCE(jsonb_agg(DISTINCT disclosed->>'name' ORDER BY disclosed->>'name')
                        FILTER (WHERE disclosed->>'name' IS NOT NULL), '[]'::jsonb)
                    FROM {table} AS lesson CROSS JOIN LATERAL jsonb_array_elements(CASE
                        WHEN lesson.format_version=4 AND lesson.snapshot->>'kind'='temporal_assessment'
                            AND lesson.snapshot->>'profile'='cgs.captured-temporal-state-lesson.v1'
                            THEN lesson.snapshot->'occurrences'
                        WHEN lesson.format_version=1 AND lesson.snapshot->>'kind'='definition_revision'
                            AND lesson.snapshot->'definition'->>'registry'='00000000-0000-4000-8000-000000000020'
                            AND COALESCE(lesson.snapshot->'definition'->>'format_version','1') IN ('1','2')
                            THEN jsonb_path_query_array(lesson.snapshot, '$.definition.expression.** ? (@.kind == "ref" && @.ref.kind == "occurrence").ref')
                        ELSE '[]'::jsonb END) AS disclosed
                    WHERE lesson.id IN ({sql}) AND disclosed->>'id' ~ '^[0-9a-f]{{8}}(-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}}$'
                    GROUP BY disclosed->>'id' ORDER BY disclosed->>'id' LIMIT 101 OFFSET %s""", [*parameters, offset])
                rows = cursor.fetchall()
            result = {"kind": "known_occurrences", "version": 1,
                "occurrences": [{"id": identity, "names": json.loads(names) if isinstance(names, str) else names} for identity, names in rows[:100]],
                "more": len(rows) > 100, "next_offset": offset + min(100, len(rows))}
            retain_output(result)
            return result
    except WorkBudgetExceeded as error:
        raise CgsError(503, "ACTOR_INPUTS_UNFINISHED", f"The permitted occurrence inputs exceeded their shared {error.boundary} budget.") from error


def _question(assessment):
    return (assessment["subject"]["id"], assessment["field"], assessment["qualifier_id"],
            json.dumps(assessment["member_value"], sort_keys=True), assessment["query"]["kind"], assessment["query"]["id"],
            assessment["query"].get("step_id"))


def disclosed_temporal_state(packets, question):
    """Pure exact-scope lookup, retaining all evidence and explicit replacements."""
    matching = {}
    for packet in packets:
        charge_nodes()
        if (packet.get("kind") == "temporal_assessment" and packet.get("profile") in (TEMPORAL_LESSON_PROFILE, POSITION_LESSON_PROFILE)
                and _question(packet["assessment"]) == _question(question)):
            matching[packet["id"]] = packet
    replaced = {packet["supersedes"] for packet in matching.values() if packet.get("supersedes")}
    current = [packet["assessment"] for identity, packet in matching.items() if identity not in replaced]
    states = {row["state"] for row in current}
    positives = {json.dumps(row["value"], sort_keys=True, separators=(",", ":")) for row in current if row["state"] == "value"}
    if "conflict" in states or len(positives) > 1 or (positives and "absent" in states):
        state, value = "conflict", None
    elif "conditional_conflict" in states:
        state, value = "conditional_conflict", None
    elif positives:
        state, value = "value", json.loads(next(iter(positives)))
    elif "absent" in states:
        state, value = "absent", None
    else:
        state, value = "undetermined", None
    return {"state": state, "value": value, "lessons": [deepcopy(matching[key]) for key in sorted(matching)],
            "evidence": [{"kind": "artifact_observation", "id": key} for key in sorted(matching)]}


def evaluate_actor_temporal(world_id, account_id, request):
    from django.db import transaction
    from cgs.api import CgsError, resource_unavailable
    from .drafts import _scoped_read
    from .models import WikiEntry
    from .services import digest_json
    from .wiki_actor_evidence import known_entries_for
    from .wiki_actor_preview import partition_actor_reasons, ActorReader, actor_scope, belief_capture_signature, evidence_fingerprint
    from .wiki_artifact_knowledge import public_artifact
    from .wiki_expressions import InvalidExpression, evaluate_expression, validate_expression
    from .wiki_operational_rules import entry_kinds, field_type
    from .wiki_rule_revisions import matches_rule_time
    from .wiki_rule_wire import actor_validator
    from .wiki_schema import FIELDS
    from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1, _scope_type

    unknown = {"kind": "unknown", "reason": "Required permitted temporal evidence is unresolved."}
    with transaction.atomic():
        _scoped_read()
        actor, lessons, selected = actor_scope(world_id, account_id, request, full=True)
        if request.get("_actor_profile") != ACTOR_TEMPORAL_PROFILE:
            raise CgsError(422, "COMPATIBLE_READER_REQUIRED", "Retain the captured temporal actor provider.")
        if belief_capture_signature(actor, request) != request.get("_belief_capture"):
            raise CgsError(409, "ACTOR_EVIDENCE_CHANGED", "Permitted beliefs changed after capture. Start a new knowledge check.")
        core = selected.snapshot.get("definition", {}) if selected.format_version == 1 else {}
        bindings = request["bindings"]
        identities = {str(actor.pk), *selected.public_refs, *(ref["id"] for ref in bindings.values() if ref["kind"] != "occurrence"),
                      *(ref["id"] for ref in core.get("source", []))}
        known = known_entries_for(actor, request["learned_by"], identities, captured_at=request.get("_captured_at"))
        selected_public = public_artifact(selected, known)
        definition = selected_public.get("definition")
        reader = ActorReader(actor, request, known)
        reader.entries.update(selected.public_refs)
        captured = {str(selected.pk): selected_public}
        artifacts = {str(selected.pk)}
        occurrences, cache, conflicts = set(), {}, []

        def capture_lesson(row):
            identity = str(row.pk)
            reader.known.update(row.public_refs)
            reader.entries.update(row.public_refs)
            public = public_artifact(row, reader.known)
            if public.get("kind") != "temporal_assessment":
                raise InvalidExpression("This temporal lesson needs its compatible provider.")
            from .wiki_temporal_knowledge import _disclosure_refs
            core = {key: public[key] for key in ("kind", "profile", "assessment", "orders", "coverages", "occurrences")}
            if public.get("supersedes"):
                core["supersedes"] = public["supersedes"]
            if (not actor_validator("TemporalLesson").is_valid(core) or core["assessment"]["field"] not in FIELDS
                    or any(item["field"] not in FIELDS for item in core["coverages"])
                    or not set(_disclosure_refs(core)) <= set(row.public_refs)):
                raise InvalidExpression("The captured temporal lesson requires a compatible, complete disclosure reader.")
            captured[identity] = public
            artifacts.add(identity)
            occurrences.update(event["id"] for event in public["occurrences"])
            if len(artifacts) > 512:
                raise InvalidExpression("The permitted temporal lesson inventory exceeds this profile.")
            return public

        pending = [core.get("expression", {})]
        while pending:
            node = pending.pop()
            charge_nodes()
            if node.get("kind") == "const" and node["value"].get("kind") == "ref" and node["value"]["ref"]["kind"] == "occurrence":
                occurrences.add(node["value"]["ref"]["id"])
            elif node.get("kind") == "call":
                pending.extend((*node["args"], *node["bindings"].values()))

        def read_at(ref, field, qualifier, query, member=None, link=False):
            if query["kind"] == "tick":
                return reader.read(ref, field, qualifier)
            refs = {ref["id"], *([qualifier["id"]] if qualifier else [])}
            if not refs <= reader.known:
                reader.known.update(known_entries_for(actor, request["learned_by"], refs, captured_at=request.get("_captured_at")))
                if not refs <= reader.known:
                    raise resource_unavailable()
            reader.entries.update(refs)
            key = json.dumps([ref["id"], field, qualifier, query, member], sort_keys=True)
            if key not in cache:
                if len(cache) >= 64:
                    raise InvalidExpression("The permitted temporal read inventory exceeds this profile.")
                rows = lessons.filter(format_version=4, snapshot__kind="temporal_assessment",
                    snapshot__assessment__subject__id=ref["id"], snapshot__assessment__field=field,
                    snapshot__assessment__qualifier_id=qualifier["id"] if qualifier else None,
                    snapshot__assessment__member_value=member, snapshot__assessment__query__kind="occurrence",
                    snapshot__assessment__query__id=query["id"])
                packets = [capture_lesson(row) for row in rows.iterator(chunk_size=16)]
                question = {"subject": ref, "field": field, "qualifier_id": qualifier["id"] if qualifier else None,
                            "member_value": member, "query": query}
                cache[key] = disclosed_temporal_state(packets, question)
            result = cache[key]
            if result["state"] in ("conflict", "conditional_conflict"):
                conflicts.append(key)
            value = result["value"] if result["state"] == "value" else unknown
            dependency = {"subject": ref, "field": field, "qualifier": qualifier, "query": query,
                          "member_value": member, "state": result["state"], "evidence": result["evidence"]}
            return ([] if link and result["state"] == "absent" else [value]), result["evidence"], dependency

        def expression(node, query):
            def scoped(child):
                if child.get("kind") != "call" or child["operator"] != "O13":
                    return None
                operand = child["bindings"]["occurrence"]
                ref = bindings[operand["name"]] if operand["kind"] == "role" else operand["value"]["ref"]
                if ref["id"] not in occurrences:
                    raise resource_unavailable()
                value, reasons, dependencies = expression(child["args"][0], {"kind": "occurrence", "id": ref["id"]})
                return value, [ref for reason in reasons for ref in reason["evidence"]], reasons, dependencies

            def lookup(ref, field, qualifier, target):
                if target["kind"] == "unknown":
                    return [unknown], [], {"subject": ref, "field": field, "query": query}
                member = target["ref"]["id"] if FIELDS[field].many else None
                values, evidence, dependency = read_at(ref, field, qualifier, query, member, True)
                # Ordinary point observations establish positive links only.
                # A constant in a taught rule cannot certify an unobserved link.
                if query["kind"] == "tick" and target not in values:
                    values = [unknown]
                return values, evidence, dependency
            return evaluate_expression(node, bindings, lambda ref, field, qualifier: read_at(ref, field, qualifier, query),
                                       scoped_evaluation=scoped, lookup=lookup)

        result = {"kind": "actor_result", "version": 2, "context": {"world": str(world_id), "actor": str(actor.pk),
            "learned_by": request["learned_by"], "tick": request["tick"], "evidence_version": ""},
            "revisions": [], "applicability": "undetermined", "computation": "unsupported", "outcome": None,
            "reasons": [], "effects": [], "coverage": "complete", "outstanding": [], "visible_dependencies": []}
        try:
            if (definition is None or definition.get("format_version", 1) not in (1, 2) or definition.get("registry") != TEMPORAL_REGISTRY_V1
                    or definition.get("purpose") not in ("compliance", "feasibility") or definition.get("stages") or definition.get("outputs")
                    or request.get("inputs") or set(bindings) != set(definition["roles"])
                    or any(bindings[name]["kind"] != kind for name, kind in definition["roles"].items())):
                raise InvalidExpression("Use the captured typed temporal operational interface.")
            for ref in bindings.values():
                if ref["kind"] == "occurrence":
                    if ref["id"] not in occurrences:
                        rows = lessons.filter(format_version=4, snapshot__occurrences__contains=[{"id": ref["id"]}])
                        for row in rows.iterator(chunk_size=16):
                            capture_lesson(row)
                    if ref["id"] not in occurrences:
                        raise resource_unavailable()
                else:
                    if ref["id"] not in known or not WikiEntry.objects.filter(pk=ref["id"], wiki_id=world_id,
                        author_only=False, kind__in=entry_kinds(ref["kind"])).exists():
                        raise resource_unavailable()
                    reader.entries.add(ref["id"])
            validate_expression(definition["expression"], field_type, definition["roles"], special_type=_scope_type)
            terms = definition["effective"].get("terms", [])
            if definition["effective"]["kind"] != "constraints" or any(term["kind"] not in ("exact", "lower", "upper") for term in terms):
                raise InvalidExpression("This effective time needs its compatible actor reader.")
            result.update(revisions=[selected.snapshot["revision"]], computation="complete",
                          applicability="applies" if matches_rule_time(terms, request["tick"]) else "outside")
            if result["applicability"] == "applies":
                value, reasons, _ = expression(definition["expression"], {"kind": "tick", "tick": request["tick"]})
                if conflicts:
                    value = unknown
                    reasons.append({"id": str(uuid5(NAMESPACE_URL, ACTOR_TEMPORAL_PROFILE + "conflict")),
                        "code": "TEMPORAL_KNOWLEDGE_CONFLICT", "clause": None, "actual": unknown, "expected": None,
                        "evidence": [item for row in cache.values() for item in row["evidence"]], "parents": []})
                result.update(outcome={"type": definition["purpose"], "value": value}, reasons=reasons)
        except (InvalidExpression, ValueError) as error:
            result.update(computation="unsupported", outcome=None, reasons=[], outstanding=[str(error)])
        result["visible_dependencies"] = [{"id": identity, "kind": "artifact_observation"} for identity in sorted(artifacts)] + [
            {"id": identity, "kind": row["kind"]} for identity, row in sorted(reader.evidence.items())]
        if len(result["visible_dependencies"]) > 512 or len(result["revisions"]) > 512:
            result.update(computation="exhausted", outcome=None, effects=[], reasons=[], coverage="partial",
                visible_dependencies=result["visible_dependencies"][:512], outstanding=["The permitted temporal projection limit was reached."])
        public_request = {key: value for key, value in request.items() if not key.startswith("_")}
        values = sorted(reader.evidence.values(), key=lambda item: item["id"])
        bodies = [captured[key] for key in sorted(captured)]
        result["context"]["evidence_version"] = digest_json({"profile": ACTOR_TEMPORAL_PROFILE,
            "request": public_request, "artifacts": bodies, "values": values})
        extra_pages = partition_actor_reasons(result)
        authorization = {"fingerprint_version": 2, "entries": sorted(reader.entries), "artifacts": sorted(artifacts),
                         "observations": sorted(reader.observations), "beliefs": sorted(reader.beliefs)}
        authorization["fingerprint"] = evidence_fingerprint(actor, authorization)
        return {"public": result, "reason_pages": extra_pages, "authorization": authorization,
                "capture": {"profile": ACTOR_TEMPORAL_PROFILE, "artifacts": bodies, "values": values}}
