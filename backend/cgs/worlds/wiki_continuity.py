"""Identity and use at an authored transition. Replay never reads current canon."""

from .wiki_operational_rules import check_status


PROFILE = "cgs.subject-continuity.v1"
REGISTRY = "00000000-0000-4000-8000-000000000022"
TRANSITIONS = ("relocation", "restoration", "clone")
LAW_ROLES = ("identity_law", "inheritance_law", "destination_law")
ROLES = {"subject": "character", "derived_subject": "character", "origin": "place", "destination": "place",
    "old_body": "embodiment", "new_body": "embodiment", "source": "source"}


def validate_question(wiki, definition):
    """The review binds explicit questions. Only the underlying laws decide them."""
    from .models import WikiRuleRevision
    from .wiki import entry_for, reject
    from .wiki_authority_definitions import AUTHORITY_REGISTRY, literal_ref, literal_text
    from .wiki_expressions import InvalidExpression
    from .wiki_schema import ACTORS

    node = definition["expression"]
    if (definition["registry"] != REGISTRY or definition["purpose"] != "feasibility"
            or definition.get("result_domain") != "feasibility" or definition["roles"] != ROLES
            or node.get("operator") != "O14.continuity" or node.get("args") != []
            or definition.get("stages") or "outputs" in definition or not definition["source"]
            or definition["effective"] != {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}):
        reject("INVALID_CONTINUITY_QUESTION", "Declare the sourced transition, both embodiments and the governing questions. Date each law independently.")
    entry_for(wiki, definition["entry"], "ability")
    for source in definition["source"]:
        if source["kind"] != "source":
            reject("INVALID_CONTINUITY_SOURCE", "Cite Source records for this transition.")
        entry_for(wiki, source["id"], "source")
    fields = node["bindings"]
    try:
        transition = literal_text(fields["transition"])
        if (transition not in TRANSITIONS or fields.keys() - {"transition", *LAW_ROLES}
                or transition == "clone" and "identity_law" in fields):
            raise InvalidExpression("Declare relocation, restoration or a coexisting copy with distinct identity.")
        result = {"transition": transition}
        for role in LAW_ROLES:
            family = literal_ref(fields[role], "definition_family")["id"] if role in fields else None
            result[role] = family
            if family:
                row = WikiRuleRevision.objects.filter(family_id=family, family__entry__wiki=wiki).order_by("-revision").first()
                kinds = ("place",) if role == "destination_law" else (*ACTORS, "character")
                if (row is None or row.definition["registry"] != AUTHORITY_REGISTRY or row.definition.get("format_version") != 6
                        or row.definition["purpose"] != "feasibility" or row.definition["roles"].get("subject") not in kinds):
                    raise InvalidExpression("Select a sourced feasibility law with the required subject type.")
        return result
    except (InvalidExpression, KeyError, TypeError) as error:
        reject("INVALID_CONTINUITY_QUESTION", str(error))


def _answer(question):
    """A missing, outside or inconclusive law cannot select either identity."""
    if question is None:
        return None
    result = question["result"]
    if result["computation"] != "complete" or result["applicability"] != "applies":
        return None
    return {"passed": True, "failed": False}.get(check_status(result))


def _both(first, second):
    if False in (first, second):
        return False
    return None if None in (first, second) else True


def _either(first, second):
    if True in (first, second):
        return True
    return None if None in (first, second) else False


def _access(grant, tick, complete):
    if grant is None:
        return False if complete else None
    if tick is None:
        return None
    if tick < grant["learned_at"] or (grant["ended_at"] is not None and tick >= grant["ended_at"]):
        return False
    acquisition = {"outside": True, "passed": True, "failed": False}.get(grant["acquisition"])
    retention = {"outside": True, "passed": True, "failed": False}.get(grant["retention"])
    return _both(acquisition, retention)


def replay_continuity(snapshot):
    """Separate the identity decision, evidence of access and destination gate."""
    if snapshot.get("profile") != PROFILE or snapshot["transition"] not in TRANSITIONS:
        raise ValueError("Keep the compatible subject continuity reader.")
    original, distinct = snapshot["subject"], snapshot["derived_subject"]
    if original == distinct or snapshot["old_body"] == snapshot["new_body"]:
        raise ValueError("Use separate subject candidates and separate embodiments.")
    clone = snapshot["transition"] == "clone"
    identity = _answer(snapshot["identity_law"])
    if clone and identity is True:
        raise ValueError("A coexisting copy cannot replace the original subject.")
    if clone:
        identity = False
    original_access = _access(snapshot["original_grant"], snapshot["tick"], snapshot["register_complete"])
    alternatives = []
    for continues in (True, False):
        if identity is not None and continues != identity:
            continue
        subject = original if continues else distinct
        grant = snapshot["original_grant"] if continues else snapshot["distinct_grant"]
        direct = _access(grant, snapshot["tick"], snapshot["register_complete"])
        inheritance = snapshot["inheritance_law"]
        inherited = False if continues or inheritance is None else _both(original_access, _answer(inheritance))
        access = _either(direct, inherited)
        gate = snapshot["destination_law"]
        permitted = True if gate is None else _answer(gate)
        alternatives.append({
            "identity": "continuing" if continues else "distinct",
            "subject": subject, "derived_from": None if continues else original,
            "ends_body": None if clone else snapshot["old_body"],
            "begins_body": snapshot["new_body"], "destination": snapshot["destination"],
            "direct_grant": grant["id"] if grant else None, "direct_access": direct,
            "inherited_access": inherited, "access": access, "destination_permitted": permitted,
            "use": _both(access, permitted),
        })
    return {"identity": alternatives[0]["identity"] if len(alternatives) == 1 else "unresolved",
        "alternatives": alternatives}


def _grant(subject, ability, tick, account_id):
    from .models import WikiLearnedAbility
    from .wiki_grant_evaluations import evaluate_grant_rules

    grant = WikiLearnedAbility.objects.filter(character=subject, ability=ability).first()
    if grant is None:
        return None
    # Queued grant and operational chunks can be evaluated in separate transactions.
    # Use the proposed evidence even before sibling findings have been published.
    acquisition, rules, proof = evaluate_grant_rules(grant, "acquisition", grant.learned_at,
        account_id=account_id, include_proof=True)
    retention, continuing, history = (evaluate_grant_rules(grant, "retention", tick,
        account_id=account_id, include_proof=True) if tick is not None else ("unresolved", [], None))
    return {"id": str(grant.pk), "holder": str(subject.pk), "ability": str(ability.pk),
        "learned_at": grant.learned_at, "ended_at": grant.ended_at,
        "acquisition": acquisition, "acquisition_rules": rules, "acquisition_proof": proof,
        "retention": retention, "retention_rules": continuing, "retention_proof": history}


def capture_continuity(wiki, account_id, inputs):
    """Capture explicitly assigned law roles under the caller's Wiki transaction."""
    from django.db import connection
    from .models import WikiEvent, WikiRuleRevision
    from .wiki import entry_for, reject, wiki_access
    from .wiki_authority import authority_result
    from .wiki_authority_definitions import AUTHORITY_REGISTRY, literal_ref
    from .wiki_operational_rules import entry_kinds
    from .wiki_schema import ACTORS

    if not connection.in_atomic_block:
        raise RuntimeError("Capture identity, grant and law evidence in one Wiki transaction.")
    wiki_access(wiki.pk, account_id)
    event = WikiEvent.objects.filter(wiki=wiki, pk=inputs["occurrence"]).exclude(node_kind="group").first()
    if event is None:
        reject("INVALID_CONTINUITY_EVENT", "Choose a recorded action or occurrence in this Wiki.")
    original, derived = (entry_for(wiki, inputs[key]) for key in ("subject", "derived_subject"))
    if original == derived or original.kind not in ACTORS or derived.kind not in ACTORS:
        reject("INVALID_CONTINUITY_SUBJECT", "Choose two distinct character or organism records.")
    if inputs["old_body"] == inputs["new_body"]:
        reject("INVALID_CONTINUITY_BODY", "Identify the two embodiments separately.")
    ability = entry_for(wiki, inputs["ability"], "ability")
    destination = entry_for(wiki, inputs["destination"], "place")
    entry_for(wiki, inputs["origin"], "place")
    entry_for(wiki, inputs["source"], "source")
    if inputs["transition"] == "clone" and inputs["identity_law"] is not None:
        reject("INVALID_CLONE_POLICY", "A coexisting copy has its own identity. Choose any separate inheritance route.")

    def question(family, subject):
        if family is None:
            return None
        head = WikiRuleRevision.objects.filter(family_id=family, family__entry__wiki=wiki).order_by("-revision").first()
        if head is None:
            reject("INVALID_CONTINUITY_LAW", "Choose a saved governing law in this Wiki.")
        definition = head.definition
        kind = definition["roles"].get("subject")
        if (definition["registry"] != AUTHORITY_REGISTRY or definition.get("format_version") != 6
                or definition["purpose"] != "feasibility" or subject.kind not in entry_kinds(kind)):
            reject("INVALID_CONTINUITY_LAW", "Choose a sourced feasibility law for this role.")
        occurrence = definition["expression"]["bindings"].get("occurrence")
        if occurrence and literal_ref(occurrence, "occurrence")["id"] != str(event.pk):
            reject("INVALID_CONTINUITY_SCOPE", "The law names a different occurrence.")
        if event.tick is None and not occurrence:
            return {"family": family, "revision": str(head.pk), "result": {"computation": "unsupported"},
                "outstanding": ["This law needs a dated event or its own occurrence anchor."]}
        frame = {"world": str(wiki.pk), "branch": str(wiki.pk), "source_edit": wiki.edit_counter,
            "perspective": {"kind": "canon"}, "time": {"kind": "undefined"} if occurrence else
            {"kind": "constraints", "terms": [{"kind": "exact", "tick": event.tick}]}}
        result, evidence, dependencies = authority_result(wiki.pk, account_id, definition,
            {"subject": {"kind": kind, "id": str(subject.pk)}}, frame, [str(head.pk)])
        return {"family": family, "revision": str(head.pk), "result": result,
            "evidence": evidence, "dependencies": dependencies}

    return {**inputs, "profile": PROFILE, "tick": event.tick,
        "original_grant": _grant(original, ability, event.tick, account_id),
        "distinct_grant": _grant(derived, ability, event.tick, account_id),
        "identity_law": question(inputs["identity_law"], original),
        "inheritance_law": question(inputs["inheritance_law"], derived),
        "destination_law": question(inputs["destination_law"], destination)}


def continuity_result(wiki, account_id, revision, subject, occurrence_id, bindings, frame):
    from uuid import NAMESPACE_URL, uuid5
    from .wiki import entry_for, reject
    from .wiki_rule_preview import project_author_result

    definition = revision.definition
    policy = validate_question(wiki, definition)
    if (not occurrence_id or not bindings or set(bindings) - {*ROLES, "register_source"}
            or any(bindings.get(role, {}).get("kind") != kind for role, kind in ROLES.items())
            or bindings["subject"]["id"] != str(subject.pk)):
        reject("INVALID_CONTINUITY_BINDINGS", "Choose the occurrence, subjects, embodiments, locations and evidence.")
    if "register_source" in bindings:
        if bindings["register_source"]["kind"] != "source":
            reject("INVALID_REGISTER_SOURCE", "Cite a Source for complete grant coverage at the occurrence.")
        entry_for(wiki, bindings["register_source"]["id"], "source")
    inputs = {**policy, **{role: ref["id"] for role, ref in bindings.items()},
        "occurrence": str(occurrence_id), "ability": definition["entry"], "register_complete": "register_source" in bindings}
    snapshot = capture_continuity(wiki, account_id, inputs)
    decision = replay_continuity(snapshot)
    snapshot.update(kind="continuity_assessment", version=1, bindings=bindings, decision=decision)
    snapshot["summary"] = summarize_continuity(snapshot)
    pins = [str(revision.pk)]
    for role in LAW_ROLES:
        if snapshot[role]:
            pins.extend(snapshot[role]["result"].get("revisions", [snapshot[role]["revision"]]))
    cases = decision["alternatives"]
    value = cases[0]["use"] if len(cases) == 1 else None
    answer = {"kind": "boolean", "value": value} if value is not None else {
        "kind": "unknown", "reason": "Review the conditional identity, grant and destination evidence."}
    reasons = []
    clause = definition["expression"]["clause"]
    for case in cases:
        code = "CONTINUITY_" + case["identity"].upper()
        reasons.append({"id": str(uuid5(NAMESPACE_URL, clause + code + str(occurrence_id))), "code": code,
            "clause": clause, "actual": {"kind": "ref", "ref": {"kind": "character", "id": case["subject"]}},
            "expected": None, "evidence": [bindings["source"], {"kind": "occurrence", "id": str(occurrence_id)}],
            "parents": []})
    pending = [snapshot[key] for key in LAW_ROLES if snapshot[key] and snapshot[key]["result"]["computation"] != "complete"]
    computation = "exhausted" if any(law["result"]["computation"] == "exhausted" for law in pending) else (
        "unsupported" if pending else "complete")
    result = project_author_result(frame, revisions=pins, reasons=reasons, effects=[],
        outcome={"type": "feasibility", "value": answer} if not pending else None, computation=computation)
    if pending:
        result["coverage"] = "partial"
        result["outstanding"].extend(message for law in pending
            for message in law["result"].get("outstanding", law.get("outstanding", [])))
    return result, [snapshot], [{"continuity": True, "occurrence": str(occurrence_id), "laws": policy}]


def summarize_continuity(snapshot):
    """Small author view. Never send nested canonical law and grant proofs to the article."""
    summary = {key: snapshot[key] for key in ("kind", "version", "transition", "tick", "ability", "occurrence",
        "bindings", "decision", "register_complete")}
    for key in ("original_grant", "distinct_grant"):
        record = snapshot[key]
        summary[key] = record and {name: record[name] for name in (
            "id", "holder", "learned_at", "ended_at", "acquisition", "retention")}
    for role in LAW_ROLES:
        law = snapshot[role]
        if not law:
            summary[role] = None
            continue
        result = law["result"]
        governing = set()
        def collect(trace):
            if "governing_revision" in trace:
                governing.add(trace["governing_revision"]["id"])
            for case in trace.get("adoption_cases", []):
                collect(case["precedence"])
            for region in trace.get("regions", []):
                collect((region.get("details") or {}).get("precedence", {}))
        for proof in law.get("evidence", []):
            collect(proof.get("precedence", {}))
        summary[role] = {"family": law["family"], "head": law["revision"], "answer": _answer(law),
            "governing": sorted(governing),
            "revisions": result.get("revisions", []), "applicability": result.get("applicability", "undetermined"),
            "reasons": [row["code"] for row in result.get("reasons", [])]}
    return summary


def related_assessments(wiki):
    from .models import WikiRuleEvaluation

    rows = WikiRuleEvaluation.objects.filter(subject__wiki=wiki, revision__definition__registry=REGISTRY)
    latest = rows.order_by("check_id", "-source_edit").distinct("check_id")
    return [{"id": str(pk), "check_id": str(check), "source_edit": edit, "snapshot": summary}
        for pk, check, edit, summary in latest.values_list("pk", "check_id", "source_edit", "snapshots__0__summary")]


def continuity_dependencies(deps, check):
    from .models import WikiLearnedAbility, WikiRuleRevision
    from .wiki_analysis_indexes import _grant_dependencies
    from .wiki_authority_inventory import potential_authority_dependencies
    from .wiki_temporal_dependencies import captured_addresses

    capture = check.snapshots[0]
    deps.temporal = True
    deps.temporal_events.add(str(check.occurrence_id))
    deps.add("definition-family:" + str(check.revision.family_id))
    for role, target in zip(LAW_ROLES, ("subject", "derived_subject", "destination")):
        law = capture[role]
        if law is None:
            continue
        rows = list(WikiRuleRevision.objects.filter(family_id=law["family"]).order_by("revision")[:513])
        if len(rows) > 512:
            deps.fallback("The governing lineage exceeds the continuity dependency profile.")
            return
        potential_authority_dependencies(deps, rows, {"subject": [capture[target]]})
        for proof in law.get("evidence", []):
            captured_addresses(deps, proof)
    for role in ("subject", "derived_subject"):
        deps.add("grant-holder:" + capture["ability"], capture[role])
        grant = WikiLearnedAbility.objects.filter(character_id=capture[role], ability_id=capture["ability"]).first()
        if grant is not None:
            for phase in ("acquisition", "retention"):
                _grant_dependencies(deps, grant, phase)
