"""Authored properties, emissions and shared responses over declared contacts."""

from contextlib import nullcontext
from decimal import Decimal, Inexact, localcontext
from uuid import UUID, uuid5
from django.db import connection, transaction
from django.db.models import Exists, OuterRef
from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiPropertyValue, WikiResponseEvaluation, WikiRuleRevision, WikiWorld
from .wiki import at_tick, check_interval, entry_for, reject
from .wiki_expressions import InvalidExpression, signature, validate_expression
from .wiki_rule_wire import rule_validator
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_revisions import _rule_bounds, describe_rule_revision, matches_rule_time
from .wiki_schema import ACTORS, ENTITY_KINDS
from .wiki import wiki_access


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


def response_profile(wiki, definition, *, property_resolver=None):
    stimulus = reference(definition, "stimulus", "stimulus")
    output = reference(definition, "output", "property")
    resolve = property_resolver or (lambda identity: property_definition(wiki.pk, identity))
    output_definition = resolve(output)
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
        declared = resolve(ref["id"])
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
            from .wiki_property_policies import property_policy
            policy_version = definition.get("format_version", 1)
            if expression["operator"] != "O01" or expression["args"] or definition["roles"] or (
                    policy_version == 1 and set(bindings) != {"kinds", "unit", "unit_label", "inheritance"}):
                raise InvalidExpression("Declare compatible kinds, unit and explicit inheritance policy.")
            allowed = kinds(definition)
            if not allowed or any(kind not in ENTITY_KINDS for kind in allowed) or len(allowed) != len(set(allowed)):
                raise InvalidExpression("Choose distinct compatible subject types.")
            if unit(definition) not in ("scalar", str(entry.pk)):
                raise InvalidExpression("Use a scalar or this property's counter unit with explicit values.")
            property_policy(definition)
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
            paired = definition.get("format_version") == 7
            expected = {"stimulus", "output"} | ({"baseline", "reconciliation"} if paired else set())
            if expression["operator"] != "O18" or len(expression["args"]) != 1 or set(bindings) != expected or definition["roles"] != {"receiver": "entity", "delivered": "quantity"}:
                raise InvalidExpression("Bind one stimulus, one output property and a typed response formula.")
            stimulus, output, _, _ = response_profile(wiki, definition)
            selected(wiki.pk, stimulus, "stimulus")
            if paired:
                from .wiki_response_models import POLICIES
                baseline = reference(definition, "baseline", "response")
                if baseline == str(entry.pk) or metadata(definition, "reconciliation", "text")["value"] not in POLICIES:
                    raise InvalidExpression("Choose a distinct baseline response and an explicit reconciliation policy.")
                other = selected(wiki.pk, baseline, "response").definition
                if (other.get("format_version") == 7 or reference(other, "stimulus", "stimulus") != stimulus
                        or reference(other, "output", "property") != output):
                    raise InvalidExpression("Choose an independent baseline with the same stimulus and output property.")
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


def preview_shared_response_numeric(world_id, account_id, emission_id, targets, tick, expected_edit, invocation_id, *, _captured=None):
    nested = connection.in_atomic_block
    with (nullcontext() if _captured is not None else transaction.atomic()), localcontext() as numeric:
        # Counter inputs allow 50 significant digits and exponents through 100.
        # Aggregating this bounded contact set must not use Decimal's default
        # 28-digit rounding before the typed expression validates its result.
        numeric.prec = 256
        numeric.traps[Inexact] = True
        if _captured is not None:
            wiki, emission, stimulus = _captured.wiki, _captured.emission, _captured.stimulus
            definition = emission.definition
            stimulus_id = reference(definition, "stimulus", "stimulus")
        else:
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
        if _captured is not None:
            direct, location_evidence = _captured.direct, _captured.location_evidence
        else:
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
        interceptions = _captured.interceptions if _captured is not None else [row for row in heads(wiki.pk, "interception", tick)
                         if reference(row.definition, "emitter", "ability") == str(emission.family.entry_id)
                         and reference(row.definition, "stimulus", "stimulus") == stimulus_id]
        from .wiki_response_steps import contact_piece, compiled_profile, response_piece, unsupported_receiver
        from .wiki_response_work import response_cache
        cache = response_cache()
        capture = (getattr(_captured, "cached", lambda kind, key, producer: producer()) if _captured is not None
            else cache.cached if cache else lambda kind, key, producer: producer())
        resolver = _captured.entry_for if _captured is not None else None
        grouped, emitted = {}, Decimal(0)
        for identity in direct:
            piece = capture("contacts", identity, lambda: contact_piece(wiki, identity, amount, stimulus_id, invocation_id,
                targets, location_evidence.get(identity, []), interceptions, len(resource["contacts"]), entry_resolver=resolver))
            emitted += amount
            pins.update(piece["pins"])
            for message in piece["outstanding"]:
                outstanding(message)
            resource["contacts"].extend(piece["contacts"])
        for contact in resource["contacts"]:
            if contact["delivered"] is not None:
                grouped.setdefault(contact["receiver"]["id"], []).append(contact)
        candidates = _captured.responses if _captured is not None else [row for row in heads(wiki.pk, "response", tick)
                      if reference(row.definition, "stimulus", "stimulus") == stimulus_id]
        if len(candidates) > 256:
            candidates = candidates[:256]
            outstanding("More response definitions remain beyond the library budget.")
        profiles = {}
        # Compile once per revision in this invocation, including branches that
        # are not selected by the forward evaluation. Private work captures it.
        for candidate in candidates if grouped else []:
            profiles[str(candidate.pk)] = (_captured.profiles[str(candidate.pk)] if _captured is not None else
                capture("profiles", str(candidate.pk), lambda: compiled_profile(wiki, candidate, tick)))
        attempted, operations, evidence_refs = 0, [], {}
        failures = False
        for identity, contacts in sorted(grouped.items()):
            receiver_kind = contacts[0]["receiver"]["kind"]
            delivered = sum((Decimal(contact["delivered"]["decimal"]) for contact in contacts), Decimal(0))
            applicable = [candidate for candidate in candidates if receiver_kind in profiles[str(candidate.pk)]["allowed"]]
            if not applicable:
                row = capture("unsupported", identity, lambda: unsupported_receiver(identity, receiver_kind, _quantity(delivered, stimulus_id)))
                failures = True
                resource["receivers"].append(row)
                continue
            from .wiki_response_models import model_pairs, reconcile
            pairs = model_pairs(candidates, applicable, profiles)
            pieces = []
            for candidate in applicable:
                attempted += 1
                if attempted > 256:
                    outstanding("Additional response invocations remain beyond this batch.")
                    break
                profile = profiles[str(candidate.pk)]
                competing = profile["output"] not in pairs and any(other.pk != candidate.pk
                    and profiles[str(other.pk)]["output"] == profile["output"] for other in applicable)
                piece = capture("invocations", identity + ":" + str(candidate.pk), lambda: response_piece(wiki, candidate,
                    profile, identity, receiver_kind, delivered, contacts, competing, targets, stimulus_id, stage_id, invocation_id, tick,
                    property_reader=_captured.property_read if _captured is not None else None, entry_resolver=resolver))
                pieces.append(piece)
                pins.add(str(candidate.pk))
            for output, pair in pairs.items():
                indexes = [index for index, piece in enumerate(pieces) if piece["row"]["output_id"] == output]
                for index, resolved in zip(indexes, reconcile([pieces[i] for i in indexes], pair)):
                    pieces[index] = resolved
            for piece in pieces:
                row = piece["row"]
                failures |= row["state"] not in ("ready", "comparison")
                if piece["operation"] is not None:
                    operations.append(piece["operation"])
                for read in row["properties"]:
                    pins.add(read["definition_revision"])
                    for evidence in read["evidence"]:
                        pins.add(evidence["definition_revision"])
                        evidence_refs[evidence["id"]] = {"id": evidence["id"], "kind": "property_value"}
                    resource["inputs"].append({"subject": row["subject"], **read})
                resource["receivers"].append(row)
                resource["resolved_stages"].append(piece["stage"])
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


def response_uses_property_policies(world_id, emission, tick):
    candidates = heads(world_id, "property", tick)
    policies = {str(row.family.entry_id) for row in candidates if row.definition.get("format_version") == 5}
    if not policies:
        return False
    stimulus = reference(emission.definition, "stimulus", "stimulus")
    for response in heads(world_id, "response", tick):
        if reference(response.definition, "stimulus", "stimulus") != stimulus:
            continue
        _, output, required, _ = response_profile(emission.family.entry.wiki, response.definition)
        if policies & (required | {output}):
            return True
    return False


def preview_shared_response(world_id, account_id, emission_id, targets, tick, expected_edit, invocation_id, *, provider_profile=None):
    from .wiki_preview_profiles import AUTHOR_RESPONSE_PROFILE, LEGACY_AUTHOR_RESPONSE_PROFILE, PROPERTY_RESPONSE_PROFILE
    if provider_profile == LEGACY_AUTHOR_RESPONSE_PROFILE:
        return preview_shared_response_numeric(world_id, account_id, emission_id, targets, tick, expected_edit, invocation_id)
    wiki_access(world_id, account_id)
    emission = WikiRuleRevision.objects.select_related("family__entry__wiki").filter(pk=emission_id, family__entry__wiki_id=world_id, definition__purpose="emission").first()
    if emission is None:
        raise resource_unavailable()
    from .wiki_temporal_responses import CapturedResponseResource, compute_response_question, zone_needs_shared_history
    policies = provider_profile == PROPERTY_RESPONSE_PROFILE or (
        provider_profile is None and response_uses_property_policies(world_id, emission, tick))
    if not policies and (metadata(emission.definition, "distribution", "text")["value"] != "zone" or not zone_needs_shared_history(world_id, emission, tick)):
        resource = preview_shared_response_numeric(world_id, account_id, emission_id, targets, tick, expected_edit, invocation_id)
        resource["provider_profile"] = AUTHOR_RESPONSE_PROFILE
        return resource
    resource, capture = compute_response_question(world_id, account_id, emission_id, targets, tick, expected_edit, invocation_id, property_policies=policies)
    resource["provider_profile"] = PROPERTY_RESPONSE_PROFILE if policies else AUTHOR_RESPONSE_PROFILE
    return CapturedResponseResource(resource, capture)


def save_response_evidence(wiki, command, account_id):
    from .wiki_response_work import prepare_response_evidence
    prepared = prepare_response_evidence(wiki, command)
    if prepared is not None:
        return prepared
    resource = preview_shared_response(wiki.pk, account_id, command["emission_revision"], command["targets"], command["tick"], wiki.edit_counter, command["invocation_id"])
    resource["result"]["frame"]["source_edit"] = wiki.edit_counter + 1
    saved = WikiResponseEvaluation.objects.create(emission_id=command["emission_revision"], invocation_id=command["invocation_id"],
        source_edit=wiki.edit_counter + 1, tick=command["tick"], targets=command["targets"], result=resource)
    from .wiki_temporal_responses import attach_response_proof
    attach_response_proof(wiki, saved, resource)
    from .wiki_analysis_indexes import publish_context
    publish_context(wiki, "response", saved)
    return saved.pk, set()


def response_recheck_scope(wiki, command, impact=None):
    if command["op"] == "record_response_evidence":
        from .wiki_response_work import preparing_responses
        if preparing_responses():
            return WikiResponseEvaluation.objects.filter(emission__family__entry__wiki=wiki, source_edit=wiki.edit_counter + 1,
                emission_id=command["emission_revision"], invocation_id=command["invocation_id"])
    if command["op"] not in ("save_definition_revision", "record_property_value", "record_property_modifier", "record_fact", "correct_fact", "record_event", "edit_event", "correct_event_date", "rename_entry",
            "record_canonical_history", "record_event_order", "record_history_coverage", "correct_event_boundary", "record_change"):
        return WikiResponseEvaluation.objects.none()
    checks = WikiResponseEvaluation.objects.filter(emission__family__entry__wiki=wiki).order_by("check_id", "-source_edit").distinct("check_id")
    identities = impact.identities("response") if impact is not None else None
    if identities is not None:
        checks = checks.filter(check_id__in=identities)
    return checks


def refresh_response_evidence(wiki, command, account_id, impact=None):
    checks = response_recheck_scope(wiki, command, impact)
    for check in checks.select_related("emission__family"):
        from .wiki_response_work import response_continuation
        continuation = response_continuation(check)
        if continuation is not None:
            continuation.run(wiki, command, check, account_id)
            continue
        emission = check.emission
        try:
            emission = selected(wiki.pk, check.emission.family.entry_id, "emission", check.tick)
            resource = preview_shared_response(wiki.pk, account_id, emission.pk, check.targets, check.tick, wiki.edit_counter, check.invocation_id)
        except InvalidExpression as error:
            resource = unsupported_response_resource(wiki, check, error)
        store_response_recheck(wiki, command, check, emission, resource)


def unsupported_response_resource(wiki, check, error):
    return {"invocation_id": str(check.invocation_id), "emission_revision": str(check.emission_id),
        "ability_id": str(check.emission.family.entry_id), "contacts": [], "receivers": [], "inputs": [], "resolved_stages": [],
        "result": {"kind": "result", "version": 1, "frame": {**check.result["result"]["frame"], "source_edit": wiki.edit_counter + 1},
            "revisions": [str(check.emission_id)], "applicability": "undetermined", "computation": "unsupported", "outcome": None,
            "reasons": [], "effects": [], "coverage": "partial", "outstanding": [str(error)], "visible_dependencies": []}}


def store_response_recheck(wiki, command, check, emission, resource):
    from .wiki_analysis_indexes import publish_context
    from .wiki_temporal_responses import attach_response_proof, same_response_question
    old, new = dict(check.result), dict(resource)
    old.pop("temporal_history", None)
    new.pop("temporal_history", None)
    old["result"] = {key: value for key, value in old["result"].items() if key != "frame"}
    new["result"] = {key: value for key, value in new["result"].items() if key != "frame"}
    capture = getattr(resource, "temporal_capture", None)
    previous = check.temporal_proofs.first() if capture is not None else None
    same_history = (previous is not None and same_response_question(previous.snapshot, capture)) if capture is not None else not check.result.get("temporal_history")
    if old == new and same_history:
        publish_context(wiki, "response", check)
        return check
    if command.get("policy", wiki.rule_policy) == "strict" and ((resource["result"].get("outcome") or {}).get("value", {}).get("kind") == "unknown" or resource["result"]["computation"] != "complete"):
        reject("RESPONSE_CHECK_UNRESOLVED", "Resolve the shared response check or save with a flag.")
    resource["result"]["frame"]["source_edit"] = wiki.edit_counter + 1
    saved = WikiResponseEvaluation.objects.create(check_id=check.check_id, emission=emission, invocation_id=check.invocation_id,
        source_edit=wiki.edit_counter + 1, tick=check.tick, targets=check.targets, result=resource)
    attach_response_proof(wiki, saved, resource)
    publish_context(wiki, "response", saved)
    return saved


def response_history_rows(wiki_id, entry_id, base_edit, focus=None):
    # Separate indexed selector branches: a cross-relation OR otherwise makes
    # PostgreSQL inspect every response body for the world's emission versions.
    scope = WikiResponseEvaluation.objects.filter(emission__family__entry__wiki_id=wiki_id, source_edit__lte=base_edit)
    if focus:
        scope = scope.filter(pk=focus)
    own = scope.filter(emission__family__entry_id=entry_id).order_by().values("pk")
    response = scope.filter(result__receivers__contains=[{"response_id": str(entry_id)}]).order_by().values("pk")
    receiver = scope.filter(result__receivers__contains=[{"subject": {"id": str(entry_id)}}]).order_by().values("pk")
    return WikiResponseEvaluation.objects.filter(pk__in=own.union(response, receiver)).order_by("-source_edit", "id")


def describe_response_history(wiki_id, entry_id, *, base_edit=None, offset=0, limit=20):
    if base_edit is None:
        base_edit = WikiWorld.objects.get(pk=wiki_id).edit_counter
    rows = response_history_rows(wiki_id, entry_id, base_edit)[offset:offset + limit]
    return [{"id": str(row.pk), "check_id": str(row.check_id), "source_edit": row.source_edit, "tick": row.tick, "resource": row.result}
            for row in rows]
