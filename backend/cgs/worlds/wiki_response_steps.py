"""Pure captured pieces used by ordinary and private response evaluation."""

from decimal import Decimal
from uuid import UUID, uuid5
from .wiki import entry_for
from .wiki_expressions import InvalidExpression, evaluate_expression
from .wiki_work_budget import candidate_check, candidate_scope


def contact_piece(wiki, identity, amount, stimulus, invocation, targets, evidence, routes, contact_count, *, entry_resolver=None):
    from .wiki_responses import metadata, reference, _quantity
    receiver = entry_resolver(identity) if entry_resolver is not None else entry_for(wiki, identity)
    contact_id = str(uuid5(UUID(str(invocation)), "direct:" + identity))
    contact = {"id": contact_id, "receiver": {"id": identity, "kind": receiver.kind},
        "incoming": _quantity(amount, stimulus), "delivered": _quantity(amount, stimulus), "kind": "direct", "parent": None,
        "intended": identity in targets, "evidence": evidence, "routes": []}
    routes = [row for row in routes if reference(row.definition, "receiver") == identity]
    piece = {"contacts": [], "pins": [str(row.pk) for row in routes], "outstanding": []}
    orders = [metadata(row.definition, "order", "quantity")["decimal"] for row in routes]
    if len(set(map(Decimal, orders))) != len(orders):
        contact["delivered"] = None
        contact["routes"] = [{"revision_id": str(row.pk), "interceptor": {"id": str(row.family.entry_id), "kind": row.family.entry.kind},
            "amount": metadata(row.definition, "amount", "quantity"), "profile": "one_hop"} for row in routes]
        piece["outstanding"].append(f"Conflicting interception order for {receiver.name}.")
    else:
        remaining = amount
        for route in sorted(routes, key=lambda row: Decimal(metadata(row.definition, "order", "quantity")["decimal"])):
            diverted = min(remaining, Decimal(metadata(route.definition, "amount", "quantity")["decimal"]))
            barrier = route.family.entry
            contact["routes"].append({"revision_id": str(route.pk), "interceptor": {"id": str(barrier.pk), "kind": barrier.kind},
                "amount": _quantity(diverted, stimulus), "profile": "one_hop"})
            if diverted:
                if contact_count + len(piece["contacts"]) >= 255:
                    piece["outstanding"].append("Additional redirected contacts exceeded the contact budget.")
                    contact["delivered"] = None
                    break
                piece["contacts"].append({"id": str(uuid5(UUID(str(invocation)), contact_id + str(route.pk))),
                    "receiver": {"id": str(barrier.pk), "kind": barrier.kind}, "incoming": _quantity(diverted, stimulus),
                    "delivered": _quantity(diverted, stimulus), "kind": "redirected", "parent": contact_id,
                    "intended": str(barrier.pk) in targets, "evidence": [], "routes": []})
                remaining -= diverted
        if contact["delivered"] is not None:
            contact["delivered"] = _quantity(remaining, stimulus)
    piece["contacts"].append(contact)
    return piece


def compiled_profile(wiki, candidate, tick, *, property_resolver=None):
    from .wiki_responses import response_profile, property_definition, kinds, metadata
    resolve = property_resolver or (lambda identity: property_definition(wiki.pk, identity, tick))
    _, output, required, units = response_profile(wiki, candidate.definition, property_resolver=property_resolver)
    required = required | {output}
    allowed = None
    for identity in sorted(required):
        compatible = set(kinds(resolve(identity).definition))
        allowed = compatible if allowed is None else allowed & compatible
    return {"output": output, "allowed": sorted(allowed),
        "units": {key: [dimension, str(factor)] for key, (dimension, factor) in units.items()},
        "label": metadata(resolve(output).definition, "unit_label", "text")["value"]}


def unsupported_receiver(identity, kind, delivered):
    with candidate_scope():
        return {"subject": {"id": identity, "kind": kind}, "state": "unsupported", "delivered": delivered,
            "reason": "No compatible response in the searched library."}


@candidate_check
def response_piece(wiki, candidate, profile, identity, receiver_kind, delivered, contacts, competing, targets, stimulus, stage_id, invocation, tick,
                   *, property_reader=None, evidence_kind="property_value", entry_resolver=None):
    from .wiki_responses import property_read, _quantity
    receiver = entry_resolver(identity) if entry_resolver is not None else entry_for(wiki, identity)
    output = profile["output"]
    units = {key: (dimension, Decimal(factor)) for key, (dimension, factor) in profile["units"].items()}
    resolved_stage = str(uuid5(UUID(str(invocation)), stage_id + identity + str(candidate.family.entry_id)))
    resolve = property_reader or property_read
    reads = {output: resolve(wiki.pk, receiver, output, tick)}
    row = {"subject": {"id": identity, "kind": receiver_kind}, "response_id": str(candidate.family.entry_id),
        "response_name": candidate.family.entry.name, "output_label": profile["label"],
        "response_revision": str(candidate.pk), "response_version": candidate.revision,
        "output_id": output, "intended": identity in targets, "delivered": _quantity(delivered, stimulus),
        "contacts": [contact["id"] for contact in contacts]}
    operation = None
    if competing:
        row.update(state="conflict", reason="Competing responses claim this exclusive output.")
    else:
        def read_property(ref, field, qualifier):
            property_id = qualifier["id"]
            if property_id not in reads:
                reads[property_id] = resolve(wiki.pk, receiver, property_id, tick)
            read = reads[property_id]
            return ([read["value"]] if read["state"] == "value" else []), [
                {"id": item["id"], "kind": evidence_kind} for item in read["evidence"]], {
                "subject": ref, "property_id": property_id, "tick": tick, "empty": not read["evidence"]}
        try:
            delta, _, _ = evaluate_expression(candidate.definition["expression"]["args"][0],
                {"receiver": {"id": identity, "kind": receiver_kind}, "delivered": _quantity(delivered, stimulus)},
                read_property, units=units)
            before = reads[output]["value"]
            if delta["kind"] == "unknown" or before is None:
                row.update(state="conflict" if any(read["state"] == "conflict" for read in reads.values()) else "unresolved",
                    reason="A required property is missing, conflicting or unsupported.")
            else:
                after, _, _ = evaluate_expression({"kind": "call", "operator": "O09", "clause": candidate.definition["expression"]["clause"],
                    "args": [{"kind": "const", "value": before}, {"kind": "const", "value": delta}], "bindings": {}}, {}, None, units=units)
                operation = {"operator": "O18", "source_clause": candidate.definition["expression"]["clause"], "stage": resolved_stage,
                    "arguments": {"subject": {"kind": "ref", "ref": row["subject"]},
                        "property": {"kind": "ref", "ref": {"id": output, "kind": "property"}},
                        "before": before, "delta": delta, "after": after}}
                row.update(state="ready", before=before, delta=delta, after=after, proposal=operation)
        except InvalidExpression as error:
            row.update(state="unsupported", reason=str(error))
    row["properties"] = list(reads.values())
    return {"row": row, "operation": operation, "stage": {"declaration_id": stage_id, "stage": {"id": resolved_stage,
        "mechanism_revision": str(candidate.pk), "entry": {"kind": "const", "value": {"kind": "boolean", "value": True}},
        "inputs": {"receiver": {"kind": "const", "value": {"kind": "ref", "ref": row["subject"]}},
            "delivered": {"kind": "const", "value": row["delivered"]}},
        "outputs": [{"name": "increment", "domain": "quantity", "multiplicity": "one"}], "support": [],
        "completion": {"kind": "const", "value": {"kind": "boolean", "value": True}}, "interrupt_effects": []}}}
