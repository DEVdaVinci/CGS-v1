"""Authored properties, emissions and shared responses over declared contacts."""

from decimal import Decimal, Inexact, localcontext
from uuid import NAMESPACE_URL, UUID, uuid5
from django.db import connection, transaction
from django.db.models import Exists, OuterRef
from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiPropertyValue, WikiResponseEvaluation, WikiRuleRevision, WikiWorld
from .wiki import at_tick, check_interval, entry_for, reject
from .wiki_expressions import InvalidExpression, evaluate_expression, signature, validate_expression
from .wiki_rule_wire import rule_validator
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_revisions import _rule_bounds, describe_rule_revision, matches_rule_time
from .wiki_schema import ACTORS, ENTITY_KINDS
from .wiki import wiki_access
from .wiki_work_budget import begin_candidate_check, complete_candidate_check, candidate_scope


LIBRARY_PURPOSES = ("property", "stimulus", "response", "emission", "interception")


def literal(node, kind):
    if node["kind"] != "const" or node["value"]["kind"] != kind:
        raise InvalidExpression(f"Choose a typed {kind} input.")
    return node["value"]


def metadata(definition, key, kind):
    return literal(definition["expression"]["bindings"][key], kind)


def reference(definition, key, kind=None):
    ref = metadata(definition, key, "ref")["ref"]
    if kind is not None and ref["kind"] != kind:
        raise InvalidExpression(f"Choose a {kind} for {key}.")
    return ref["id"]


def heads(wiki_id, purpose, at=None):
    revisions = WikiRuleRevision.objects.filter(family__entry__wiki_id=wiki_id, definition__purpose=purpose).select_related("family__entry").order_by("family_id", "-revision")
    result = {}
    for revision in revisions:
        if revision.family_id not in result and (at is None or matches_rule_time(revision.definition["effective"]["terms"], at)):
            result[revision.family_id] = revision
    return list(result.values())


def selected(wiki_id, entry_id, purpose, at=None):
    candidates = [row for row in heads(wiki_id, purpose, at) if str(row.family.entry_id) == str(entry_id)]
    if len(candidates) != 1:
        raise InvalidExpression(f"Choose exactly one applicable {purpose} declaration for this entry.")
    return candidates[0]


def kinds(definition):
    return [member["value"] for member in metadata(definition, "kinds", "collection")["members"]]


def unit(definition):
    return metadata(definition, "unit", "text")["value"]


def property_definition(wiki_id, property_id, at=None):
    return selected(wiki_id, property_id, "property", at)


def response_profile(wiki, definition):
    stimulus = reference(definition, "stimulus", "stimulus")
    output = reference(definition, "output", "property")
    output_definition = property_definition(wiki.pk, output)
    output_unit = unit(output_definition.definition)
    # This conversion belongs only to the authored response, never to the
    # global unit registry. Its expression supplies the counter conversion law.
    units = {stimulus: (str(definition["entry"]), Decimal(1)), output_unit: (str(definition["entry"]), Decimal(1))}
    properties = set()
    def typed_property(node, subject_kind, qualifier, link=False):
        field = literal(node["bindings"]["field"], "text")["value"]
        if subject_kind != "entity" or field != "property" or qualifier != ("ref", "property") or link:
            raise InvalidExpression("Read a declared receiver property in this response.")
        ref = literal(node["bindings"]["qualifier"], "ref")["ref"]
        declared = property_definition(wiki.pk, ref["id"])
        properties.add(ref["id"])
        return "quantity", unit(declared.definition)
    formula = definition["expression"]["args"][0]
    inferred = validate_expression(formula, None, {"receiver": "entity", "delivered": ("quantity", stimulus)}, units=units, typed_read=typed_property)
    if inferred != ("quantity", output_unit):
        raise InvalidExpression("The response must return a quantity in its output property's unit.")
    return stimulus, output, properties, units


def validate_library_definition(wiki, definition):
    try:
        purpose, expression = definition["purpose"], definition["expression"]
        entry = entry_for(wiki, definition["entry"])
        expected = {"property": "property", "stimulus": "stimulus", "response": "response", "emission": "ability"}
        if entry.kind != expected.get(purpose, entry.kind) or definition["registry"] != RATING_REGISTRY_V1 or definition.get("stages"):
            raise InvalidExpression("Choose the matching library entry and supported registry.")
        effective = definition["effective"]
        if effective["kind"] != "constraints" or any(term["kind"] not in ("exact", "lower", "upper") for term in effective["terms"]):
            raise InvalidExpression("Choose supported effective time bounds.")
        start, end = _rule_bounds(effective["terms"])
        if start > end:
            raise InvalidExpression("The effective interval is empty.")
        if definition.get("result_domain") != purpose:
            raise InvalidExpression("Choose the matching library result domain.")
        for source in definition["source"]:
            if source["kind"] != "source":
                raise InvalidExpression("Use Source records for provenance.")
            entry_for(wiki, source["id"], "source")
        if expression["kind"] != "call":
            raise InvalidExpression("Choose a supported library declaration.")
        bindings = expression["bindings"]
        if purpose == "property":
            if expression["operator"] != "O01" or expression["args"] or definition["roles"] or set(bindings) != {"kinds", "unit", "unit_label", "inheritance"}:
                raise InvalidExpression("Declare compatible kinds, unit and explicit inheritance policy.")
            allowed = kinds(definition)
            if not allowed or any(kind not in ENTITY_KINDS for kind in allowed) or len(allowed) != len(set(allowed)):
                raise InvalidExpression("Choose distinct compatible subject types.")
            if unit(definition) not in ("scalar", str(entry.pk)) or metadata(definition, "inheritance", "text")["value"] != "none":
                raise InvalidExpression("Use a scalar or this property's counter unit with explicit values.")
            metadata(definition, "unit_label", "text")
            previous = WikiRuleRevision.objects.filter(family__entry=entry, definition__purpose="property").order_by("-source_edit").first()
            if previous and WikiPropertyValue.objects.filter(property=entry).exists():
                if unit(previous.definition) != unit(definition) or not set(kinds(previous.definition)) <= set(allowed):
                    raise InvalidExpression("Preserve the unit and existing subject capabilities, or create a separate property.")
        elif purpose == "stimulus":
            if expression["operator"] != "O01" or expression["args"] or definition["roles"] or set(bindings) != {"unit", "unit_label", "allocation"}:
                raise InvalidExpression("Declare the stimulus unit and allocation profile.")
            if unit(definition) != str(entry.pk) or metadata(definition, "allocation", "text")["value"] != "per_contact":
                raise InvalidExpression("Choose the authored per-contact counter profile.")
            metadata(definition, "unit_label", "text")
        elif purpose == "response":
            if expression["operator"] != "O18" or len(expression["args"]) != 1 or set(bindings) != {"stimulus", "output"} or definition["roles"] != {"receiver": "entity", "delivered": "quantity"}:
                raise InvalidExpression("Bind one stimulus, one output property and a typed response formula.")
            stimulus, _, _, _ = response_profile(wiki, definition)
            selected(wiki.pk, stimulus, "stimulus")
        elif purpose == "emission":
            required = {"stimulus", "response", "amount", "distribution", "contacts", "coverage", "stage"}
            if expression["operator"] != "O24" or expression["args"] or definition["roles"] or not required <= set(bindings) or set(bindings) - required - {"zone"}:
                raise InvalidExpression("Declare the emitter, contact profile and shared response selection.")
            stimulus = reference(definition, "stimulus", "stimulus")
            selected(wiki.pk, stimulus, "stimulus")
            response = selected(wiki.pk, reference(definition, "response", "response"), "response")
            if reference(response.definition, "stimulus", "stimulus") != stimulus:
                raise InvalidExpression("The response must accept the emitted stimulus.")
            amount = metadata(definition, "amount", "quantity")
            signature(amount)
            if amount["unit"] != stimulus or Decimal(amount["decimal"]) < 0:
                raise InvalidExpression("Use a nonnegative quantity in the stimulus unit.")
            if metadata(definition, "distribution", "text")["value"] not in ("zone", "contacts"):
                raise InvalidExpression("Choose the authored zone or contact-set profile.")
            if metadata(definition, "distribution", "text")["value"] == "zone" or "zone" in bindings:
                entry_for(wiki, reference(definition, "zone", "place"), "place")
            metadata(definition, "coverage", "boolean")
            stage = literal(bindings["stage"], "ref")["ref"]
            if stage["kind"] != "stage" or not UUID(stage["id"]):
                raise InvalidExpression("Declare a distinct stage identity for this emission.")
            for member in metadata(definition, "contacts", "collection")["members"]:
                if member["kind"] != "ref":
                    raise InvalidExpression("Choose typed contacts.")
                target = entry_for(wiki, member["ref"]["id"])
                if target.kind != member["ref"]["kind"]:
                    raise InvalidExpression("Contact types must match their entries.")
        elif purpose == "interception":
            if expression["operator"] != "O24" or expression["args"] or definition["roles"] or set(bindings) != {"emitter", "stimulus", "receiver", "amount", "order", "profile"}:
                raise InvalidExpression("Declare an ordered, one-hop interception.")
            entry_for(wiki, reference(definition, "emitter", "ability"), "ability")
            stimulus = reference(definition, "stimulus", "stimulus")
            selected(wiki.pk, stimulus, "stimulus")
            ref = literal(bindings["receiver"], "ref")["ref"]
            receiver = entry_for(wiki, ref["id"])
            if receiver.kind != ref["kind"] or receiver.pk == entry.pk:
                raise InvalidExpression("Choose a distinct, correctly typed receiver.")
            amount, order = metadata(definition, "amount", "quantity"), metadata(definition, "order", "quantity")
            signature(amount); signature(order)
            if amount["unit"] != stimulus or Decimal(amount["decimal"]) < 0 or order["unit"] != "scalar" or Decimal(order["decimal"]) != int(Decimal(order["decimal"])) or Decimal(order["decimal"]) < 0:
                raise InvalidExpression("Choose a nonnegative interception amount and integer order.")
            if metadata(definition, "profile", "text")["value"] != "one_hop":
                raise InvalidExpression("Choose the declared one-hop interception profile.")
        else:
            raise InvalidExpression("Unknown library declaration.")
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        reject("INVALID_LIBRARY_DEFINITION", str(error))


def record_property_value(wiki, command):
    subject = entry_for(wiki, command["subject_id"])
    property_entry = entry_for(wiki, command["property_id"], "property")
    source = entry_for(wiki, command["source_id"], "source")
    try:
        revision = property_definition(wiki.pk, property_entry.pk, command["from_tick"])
        value = command["value"]
        if not rule_validator("Value").is_valid(value):
            raise InvalidExpression("Use a valid typed property value.")
        signature(value)
        if subject.kind not in kinds(revision.definition) or value["kind"] != "quantity" or value["unit"] != unit(revision.definition):
            raise InvalidExpression("Use the property's declared subject types and quantity unit.")
        number = format(Decimal(value["decimal"]), "f")
        if "." in number:
            number = number.rstrip("0").rstrip(".")
        value = {**value, "decimal": "0" if Decimal(number) == 0 else number}
    except (InvalidExpression, KeyError, TypeError) as error:
        reject("INVALID_PROPERTY_VALUE", str(error))
    check_interval(command["from_tick"], command["until_tick"])
    previous = None
    if command.get("supersedes"):
        previous = WikiPropertyValue.objects.filter(pk=command["supersedes"], subject=subject, property=property_entry).first()
        if previous is None:
            raise resource_unavailable()
        if WikiPropertyValue.objects.filter(supersedes=previous).exists():
            raise CgsError(409, "STALE_PROPERTY_VALUE", "Reopen the current property value before correcting it.")
    saved = WikiPropertyValue.objects.create(subject=subject, property=property_entry, definition_revision=revision,
        supersedes=previous, source_edit=wiki.edit_counter + 1, value=value, from_tick=command["from_tick"],
        until_tick=command["until_tick"], source=source, author_only=command["author_only"])
    return saved.pk, set()


def property_read(wiki_id, subject, property_id, tick):
    declared = property_definition(wiki_id, property_id, tick)
    if subject.kind not in kinds(declared.definition):
        return {"state": "unsupported", "value": None, "evidence": [], "property_id": str(property_id), "definition_revision": str(declared.pk)}
    successor = WikiPropertyValue.objects.filter(supersedes_id=OuterRef("pk"))
    rows = list(at_tick(WikiPropertyValue.objects.filter(subject=subject, property_id=property_id)
                       .annotate(replaced=Exists(successor)).filter(replaced=False), tick).select_related("source").order_by("pk"))
    values = {str(row.value) for row in rows}
    state = "missing" if not rows else "conflict" if len(values) > 1 else "value"
    return {"state": state, "value": rows[0].value if state == "value" else None, "property_id": str(property_id),
            "property_name": declared.family.entry.name, "unit_label": metadata(declared.definition, "unit_label", "text")["value"],
            "definition_revision": str(declared.pk), "evidence": [
                {"id": str(row.pk), "kind": "property_value", "value": row.value, "source_id": str(row.source_id), "source_name": row.source.name,
                 "from_tick": row.from_tick, "until_tick": row.until_tick, "definition_revision": str(row.definition_revision_id)} for row in rows]}


def describe_library(wiki_id, at=None):
    return [describe_rule_revision(row, wiki_id) for purpose in LIBRARY_PURPOSES for row in heads(wiki_id, purpose, at)]


def _quantity(amount, unit_id):
    return {"kind": "quantity", "decimal": format(amount, "f"), "unit": unit_id}


def preview_shared_response(world_id, account_id, emission_id, targets, tick, expected_edit, invocation_id):
    nested = connection.in_atomic_block
    with transaction.atomic(), localcontext() as numeric:
        # Counter inputs allow 50 significant digits and exponents through 100.
        # Aggregating this bounded contact set must not use Decimal's default
        # 28-digit rounding before the typed expression validates its result.
        numeric.prec = 256
        numeric.traps[Inexact] = True
        if not nested:
            _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        if wiki.edit_counter != expected_edit:
            raise CgsError(409, "STALE_WIKI", "Reopen the current emission before previewing.", conflict_revision=wiki.edit_counter)
        emission = WikiRuleRevision.objects.select_related("family__entry").filter(pk=emission_id, family__entry__wiki=wiki,
            definition__purpose="emission", source_edit__lte=expected_edit + int(nested)).first()
        if emission is None:
            raise resource_unavailable()
        for target in targets:
            entry_for(wiki, target)
        definition = emission.definition
        validate_library_definition(wiki, definition)
        stimulus_id = reference(definition, "stimulus", "stimulus")
        stimulus = selected(wiki.pk, stimulus_id, "stimulus", tick)
        amount = Decimal(metadata(definition, "amount", "quantity")["decimal"])
        stage_id = reference(definition, "stage", "stage")
        frame = {"world": str(wiki.pk), "branch": str(wiki.pk), "source_edit": expected_edit,
                 "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": tick}]}, "perspective": {"kind": "canon"}}
        pins = {str(emission.pk), str(stimulus.pk)}
        result = {"kind": "result", "version": 1, "frame": frame, "revisions": [], "applicability": "applies",
                  "computation": "complete", "outcome": None, "reasons": [], "effects": [], "coverage": "complete",
                  "outstanding": [], "visible_dependencies": []}
        resource = {"invocation_id": str(invocation_id), "emission_revision": str(emission.pk), "ability_id": str(emission.family.entry_id),
                    "stimulus_id": stimulus_id, "ability_name": emission.family.entry.name, "unit_label": metadata(stimulus.definition, "unit_label", "text")["value"],
                    "result": result, "contacts": [], "receivers": [], "inputs": [], "resolved_stages": []}
        if not matches_rule_time(definition["effective"]["terms"], tick):
            result["applicability"] = "outside"
            result["revisions"] = sorted(pins)
            return resource
        def outstanding(message):
            if message not in result["outstanding"]:
                result["outstanding"].append(message)
            result["coverage"] = "partial"
        if not metadata(definition, "coverage", "boolean")["value"]:
            outstanding("The authored exposure set has incomplete coverage.")
        distribution = metadata(definition, "distribution", "text")["value"]
        resource["contact_basis"] = "dated zone membership" if distribution == "zone" else "explicit authored contact set"
        direct, location_evidence = [], {}
        if distribution == "zone":
            zone = reference(definition, "zone", "place")
            positions = {}
            for fact in at_tick(WikiAssertion.objects.filter(entry__wiki=wiki, field="located_in"), tick).order_by("pk"):
                positions.setdefault(str(fact.entry_id), []).append(fact)
            for identity, facts in positions.items():
                places = {fact.value for fact in facts}
                if zone not in places:
                    continue
                if len(places) != 1:
                    outstanding(f"Conflicting zone membership for {identity}.")
                    continue
                direct.append(identity)
                location_evidence[identity] = [str(fact.pk) for fact in facts]
        else:
            direct = [member["ref"]["id"] for member in metadata(definition, "contacts", "collection")["members"]]
        direct = sorted(set(direct))
        if len(direct) > 128:
            outstanding("More direct contacts remain after the first 128.")
        direct = direct[:128]
        interceptions = [row for row in heads(wiki.pk, "interception", tick)
                         if reference(row.definition, "emitter", "ability") == str(emission.family.entry_id)
                         and reference(row.definition, "stimulus", "stimulus") == stimulus_id]
        grouped, emitted = {}, Decimal(0)
        for identity in direct:
            receiver = entry_for(wiki, identity)
            ref = {"id": identity, "kind": receiver.kind}
            contact_id = str(uuid5(UUID(str(invocation_id)), "direct:" + identity))
            contact = {"id": contact_id, "receiver": ref, "incoming": _quantity(amount, stimulus_id),
                       "delivered": _quantity(amount, stimulus_id), "kind": "direct", "parent": None,
                       "intended": identity in targets, "evidence": location_evidence.get(identity, []), "routes": []}
            emitted += amount
            routes = [row for row in interceptions if reference(row.definition, "receiver") == identity]
            pins.update(str(row.pk) for row in routes)
            orders = [metadata(row.definition, "order", "quantity")["decimal"] for row in routes]
            if len(set(map(Decimal, orders))) != len(orders):
                contact["delivered"] = None
                contact["routes"] = [{"revision_id": str(row.pk), "interceptor": {"id": str(row.family.entry_id), "kind": row.family.entry.kind},
                                      "amount": metadata(row.definition, "amount", "quantity"), "profile": "one_hop"} for row in routes]
                outstanding(f"Conflicting interception order for {receiver.name}.")
                resource["contacts"].append(contact)
                continue
            remaining = amount
            for route in sorted(routes, key=lambda row: Decimal(metadata(row.definition, "order", "quantity")["decimal"])):
                pins.add(str(route.pk))
                diverted = min(remaining, Decimal(metadata(route.definition, "amount", "quantity")["decimal"]))
                barrier = route.family.entry
                contact["routes"].append({"revision_id": str(route.pk), "interceptor": {"id": str(barrier.pk), "kind": barrier.kind},
                                          "amount": _quantity(diverted, stimulus_id), "profile": "one_hop"})
                if diverted:
                    if len(resource["contacts"]) >= 255:
                        outstanding("Additional redirected contacts exceeded the contact budget.")
                        contact["delivered"] = None
                        break
                    redirected = {"id": str(uuid5(UUID(str(invocation_id)), contact_id + str(route.pk))),
                        "receiver": {"id": str(barrier.pk), "kind": barrier.kind}, "incoming": _quantity(diverted, stimulus_id),
                        "delivered": _quantity(diverted, stimulus_id), "kind": "redirected", "parent": contact_id,
                        "intended": str(barrier.pk) in targets, "evidence": [], "routes": []}
                    resource["contacts"].append(redirected)
                    remaining -= diverted
            if contact["delivered"] is not None:
                contact["delivered"] = _quantity(remaining, stimulus_id)
            resource["contacts"].append(contact)
        for contact in resource["contacts"]:
            if contact["delivered"] is not None:
                grouped.setdefault(contact["receiver"]["id"], []).append(contact)
        candidates = [row for row in heads(wiki.pk, "response", tick)
                      if reference(row.definition, "stimulus", "stimulus") == stimulus_id]
        if len(candidates) > 256:
            candidates = candidates[:256]
            outstanding("More response definitions remain beyond the library budget.")
        attempted, operations, evidence_refs = 0, [], {}
        failures = False
        for identity, contacts in sorted(grouped.items()):
            receiver = entry_for(wiki, identity)
            delivered = sum((Decimal(contact["delivered"]["decimal"]) for contact in contacts), Decimal(0))
            applicable = []
            for candidate in candidates:
                _, output_id, required, units = response_profile(wiki, candidate.definition)
                required = required | {output_id}
                if all(receiver.kind in kinds(property_definition(wiki.pk, item, tick).definition) for item in required):
                    applicable.append((candidate, output_id, required, units))
            if not applicable:
                with candidate_scope():
                    failures = True
                    resource["receivers"].append({"subject": {"id": identity, "kind": receiver.kind}, "state": "unsupported",
                        "delivered": _quantity(delivered, stimulus_id), "reason": "No compatible response in the searched library."})
                continue
            for candidate, output_id, required, units in applicable:
                attempted += 1
                if attempted > 256:
                    outstanding("Additional response invocations remain beyond this batch.")
                    break
                ticket = begin_candidate_check()
                pins.add(str(candidate.pk))
                resolved_stage = str(uuid5(UUID(str(invocation_id)), stage_id + identity + str(candidate.family.entry_id)))
                # Compilation validates every branch; evaluation reads only the
                # selected branch. An absent unused input cannot block it.
                reads = {output_id: property_read(wiki.pk, receiver, output_id, tick)}
                row = {"subject": {"id": identity, "kind": receiver.kind}, "response_id": str(candidate.family.entry_id),
                       "response_name": candidate.family.entry.name, "output_label": metadata(property_definition(wiki.pk, output_id, tick).definition, "unit_label", "text")["value"],
                       "response_revision": str(candidate.pk), "response_version": candidate.revision,
                       "output_id": output_id, "intended": identity in targets, "delivered": _quantity(delivered, stimulus_id),
                       "contacts": [contact["id"] for contact in contacts]}
                competing = [other for other, output, _, _ in applicable if output == output_id and other.pk != candidate.pk]
                if competing:
                    row.update(state="conflict", reason="Competing responses claim this exclusive output.")
                    failures = True
                else:
                    def read_property(ref, field, qualifier):
                        property_id = qualifier["id"]
                        if property_id not in reads:
                            reads[property_id] = property_read(wiki.pk, receiver, property_id, tick)
                        read = reads[property_id]
                        return ([read["value"]] if read["state"] == "value" else []), [
                            {"id": item["id"], "kind": "property_value"} for item in read["evidence"]], {
                            "subject": ref, "property_id": property_id, "tick": tick, "empty": not read["evidence"]}
                    try:
                        delta, _, _ = evaluate_expression(candidate.definition["expression"]["args"][0],
                            {"receiver": {"id": identity, "kind": receiver.kind}, "delivered": _quantity(delivered, stimulus_id)},
                            read_property, units=units)
                        before = reads[output_id]["value"]
                        if delta["kind"] == "unknown" or before is None:
                            row.update(state="conflict" if any(read["state"] == "conflict" for read in reads.values()) else "unresolved",
                                       reason="A required property is missing, conflicting or unsupported.")
                            failures = True
                        else:
                            after, _, _ = evaluate_expression({"kind": "call", "operator": "O09", "clause": candidate.definition["expression"]["clause"],
                                "args": [{"kind": "const", "value": before}, {"kind": "const", "value": delta}], "bindings": {}}, {}, None, units=units)
                            operation = {"operator": "O18", "source_clause": candidate.definition["expression"]["clause"], "stage": resolved_stage,
                                "arguments": {"subject": {"kind": "ref", "ref": row["subject"]},
                                    "property": {"kind": "ref", "ref": {"id": output_id, "kind": "property"}},
                                    "before": before, "delta": delta, "after": after}}
                            row.update(state="ready", before=before, delta=delta, after=after, proposal=operation)
                            operations.append(operation)
                    except InvalidExpression as error:
                        row.update(state="unsupported", reason=str(error)); failures = True
                row["properties"] = list(reads.values())
                for read in reads.values():
                    pins.add(read["definition_revision"])
                    for evidence in read["evidence"]:
                        pins.add(evidence["definition_revision"])
                        evidence_refs[evidence["id"]] = {"id": evidence["id"], "kind": "property_value"}
                    resource["inputs"].append({"subject": {"id": identity, "kind": receiver.kind}, **read})
                resource["receivers"].append(row)
                resource["resolved_stages"].append({"declaration_id": stage_id, "stage": {"id": resolved_stage, "mechanism_revision": str(candidate.pk),
                    "entry": {"kind": "const", "value": {"kind": "boolean", "value": True}}, "inputs": {
                        "receiver": {"kind": "const", "value": {"kind": "ref", "ref": row["subject"]}},
                        "delivered": {"kind": "const", "value": row["delivered"]}},
                    "outputs": [{"name": "increment", "domain": "quantity", "multiplicity": "one"}],
                    "support": [], "completion": {"kind": "const", "value": {"kind": "boolean", "value": True}}, "interrupt_effects": []}})
                complete_candidate_check(ticket)
        for index, row in enumerate(resource["receivers"]):
            result["reasons"].append({"id": str(uuid5(UUID(str(invocation_id)), str(index) + row["subject"]["id"])),
                "code": "RESPONSE_READY" if row["state"] == "ready" else "RESPONSE_" + row["state"].upper(),
                "clause": None, "actual": row.get("delta"), "expected": None,
                "evidence": [{"id": evidence["id"], "kind": "property_value"} for read in row.get("properties", []) for evidence in read["evidence"]], "parents": []})
        if len(result["reasons"]) > 100 or len(evidence_refs) > 512:
            outstanding("Additional diagnostics or evidence exceed this projection budget.")
            result["reasons"] = result["reasons"][:100]
        result["visible_dependencies"] = list(evidence_refs.values())[:512]
        result["revisions"] = sorted(pins)
        result["outcome"] = {"type": "response_preview", "value": {"kind": "unknown", "reason": "Unresolved response or exposure scope."} if failures or result["coverage"] == "partial"
                             else {"kind": "boolean", "value": True}}
        result["effects"] = operations if not failures and result["coverage"] == "complete" else []
        resource["emitted_known"] = _quantity(emitted, stimulus_id)
        resource["delivered_known"] = _quantity(sum((Decimal(contact["delivered"]["decimal"]) for contact in resource["contacts"] if contact["delivered"]), Decimal(0)), stimulus_id)
        return resource


def save_response_evidence(wiki, command, account_id):
    resource = preview_shared_response(wiki.pk, account_id, command["emission_revision"], command["targets"], command["tick"], wiki.edit_counter, command["invocation_id"])
    resource["result"]["frame"]["source_edit"] = wiki.edit_counter + 1
    saved = WikiResponseEvaluation.objects.create(emission_id=command["emission_revision"], invocation_id=command["invocation_id"],
        source_edit=wiki.edit_counter + 1, tick=command["tick"], targets=command["targets"], result=resource)
    from .wiki_analysis_indexes import publish_context
    publish_context(wiki, "response", saved)
    return saved.pk, set()


def response_recheck_scope(wiki, command, impact=None):
    if command["op"] not in ("save_definition_revision", "record_property_value", "record_fact", "correct_fact", "record_event", "edit_event", "correct_event_date", "rename_entry"):
        return WikiResponseEvaluation.objects.none()
    checks = WikiResponseEvaluation.objects.filter(emission__family__entry__wiki=wiki).order_by("check_id", "-source_edit").distinct("check_id")
    identities = impact.identities("response") if impact is not None else None
    if identities is not None:
        checks = checks.filter(check_id__in=identities)
    return checks


def refresh_response_evidence(wiki, command, account_id, impact=None):
    checks = response_recheck_scope(wiki, command, impact)
    from .wiki_analysis_indexes import publish_context
    for check in checks.select_related("emission__family"):
        emission = check.emission
        try:
            emission = selected(wiki.pk, check.emission.family.entry_id, "emission", check.tick)
            resource = preview_shared_response(wiki.pk, account_id, emission.pk, check.targets, check.tick, wiki.edit_counter, check.invocation_id)
        except InvalidExpression as error:
            resource = {"invocation_id": str(check.invocation_id), "emission_revision": str(check.emission_id),
                "ability_id": str(check.emission.family.entry_id), "contacts": [], "receivers": [], "inputs": [], "resolved_stages": [],
                "result": {"kind": "result", "version": 1, "frame": {**check.result["result"]["frame"], "source_edit": wiki.edit_counter + 1},
                    "revisions": [str(check.emission_id)], "applicability": "undetermined", "computation": "unsupported", "outcome": None,
                    "reasons": [], "effects": [], "coverage": "partial", "outstanding": [str(error)], "visible_dependencies": []}}
        old, new = dict(check.result), dict(resource)
        old["result"] = {key: value for key, value in old["result"].items() if key != "frame"}
        new["result"] = {key: value for key, value in new["result"].items() if key != "frame"}
        if old == new:
            publish_context(wiki, "response", check)
            continue
        if command.get("policy", wiki.rule_policy) == "strict" and ((resource["result"].get("outcome") or {}).get("value", {}).get("kind") == "unknown" or resource["result"]["computation"] != "complete"):
            reject("RESPONSE_CHECK_UNRESOLVED", "Resolve the shared response check or save with a flag.")
        resource["result"]["frame"]["source_edit"] = wiki.edit_counter + 1
        saved = WikiResponseEvaluation.objects.create(check_id=check.check_id, emission=emission, invocation_id=check.invocation_id,
            source_edit=wiki.edit_counter + 1, tick=check.tick, targets=check.targets, result=resource)
        publish_context(wiki, "response", saved)


def describe_response_history(wiki_id, entry_id):
    rows = WikiResponseEvaluation.objects.filter(emission__family__entry__wiki_id=wiki_id).select_related("emission__family").order_by("-source_edit", "id")
    return [{"id": str(row.pk), "check_id": str(row.check_id), "source_edit": row.source_edit, "tick": row.tick, "resource": row.result}
            for row in rows if str(row.emission.family.entry_id) == str(entry_id) or any(
                receiver.get("response_id") == str(entry_id) or receiver["subject"]["id"] == str(entry_id) for receiver in row.result.get("receivers", []))]
