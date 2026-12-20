"""Stage grounded, typed source-window drafts for independent offline review.

A staged packet is a provisional interpretation, with no authority to save,
approve, publish, or claim semantic completeness. Callers must supply the
authorized source version and independently audit the complete window.
"""
from copy import deepcopy
from hashlib import sha256
import json

from .compact_output import compact_content_schema, expand_reading
from .contracts import (
    CONTENT, EVIDENCE_QUOTE, KINDS, ContractError, array, canonical, obj,
    quote_anchors, string, validate, validate_content, validate_graph,
)
from .semantic_review import ordering_questions


SCHEMA_VERSION = "cgs.direct-window.v1"
IDENTIFIER = {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$"}
DIGEST = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
OFFSET = {"type": "integer", "minimum": 0}
WINDOW = {"type": "array", "items": OFFSET, "minItems": 2, "maxItems": 2}
REFERENCES = {**array(IDENTIFIER, 5000), "minItems": 1, "uniqueItems": True}
POLARITY = {"enum": ["affirmed", "denied", "unknown"]}
ANCHOR = obj({
    "start": OFFSET, "end": OFFSET, **EVIDENCE_QUOTE["properties"],
    "quote_digest": DIGEST,
})
FIELD_EVIDENCE = {"type": "object", "additionalProperties": REFERENCES, "maxProperties": 320}
PAYLOAD = compact_content_schema({key: value for key, value in CONTENT.items() if key != "kind"})
DRAFT = obj({
    "kind": {"enum": KINDS}, "payload": PAYLOAD,
    "polarity": POLARITY, "frame": string(2000),
    "field_evidence": FIELD_EVIDENCE, "evidence_ids": REFERENCES,
})
OBSERVATION = obj({
    "owner": {"oneOf": [IDENTIFIER, {"const": ""}]},
    "category": string(100), "relation": string(150, empty=True),
    "reason": string(2000), "evidence_ids": REFERENCES,
})


def _inventory(schema, limit):
    return {"type": "object", "propertyNames": IDENTIFIER,
            "additionalProperties": schema, "maxProperties": limit}


DIRECT_WINDOW = obj({
    "source_id": string(80), "source_digest": DIGEST, "window": WINDOW,
    "status": {"const": "complete"}, "drafts": _inventory(DRAFT, 1000),
    "evidence": _inventory(ANCHOR, 5000), "open": array(OBSERVATION, 1000),
    "residual": array(OBSERVATION, 1000), "holds": array(OBSERVATION, 1000),
})


def _digest(value):
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ContractError("direct_duplicate_identity_or_field")
        result[key] = value
    return result


def _response(value):
    # Raw JSON is preferred: unlike a decoded dictionary it permits CGS to
    # detect duplicate object keys before the parser discards either value.
    if isinstance(value, str):
        try:
            value = json.loads(value, object_pairs_hook=_unique_object)
        except ContractError:
            raise
        except (ValueError, TypeError):
            raise ContractError("direct_invalid_json") from None
    validate(DIRECT_WINDOW, value)
    return value


def _source_basis(source, start, end):
    if (type(start) is not int or type(end) is not int or
            not 0 <= start < end <= len(source.text)):
        raise ContractError("direct_invalid_window")
    digest = sha256(source.text.encode("utf-8")).hexdigest()
    if getattr(source, "digest", digest) != digest:
        raise ContractError("direct_stale_source")
    return {"source_id": str(source.id), "source_digest": digest, "window": [start, end]}


def _refs(ids, evidence):
    if set(ids) - evidence.keys():
        raise ContractError("direct_unknown_evidence")
    return [evidence[key]["id"] for key in ids]


def _required_evidence_paths(row):
    # Every meaningful supplied content field needs evidence. In repeated
    # fields each entry has its own reference, especially links/attributes.
    required = {"kind", "polarity", "frame"}
    for field, value in row["payload"].items():
        if isinstance(value, list):
            required.update(f"payload.{field}.{index}" for index in range(len(value)))
        elif value != "":
            required.add(f"payload.{field}")
    return required


def stage_direct_window(source, start, end, response, *, receipt_status, output_tokens, output_cap):
    """Return an independent JSON packet from the complete decoded response.

    Each response draft can link only to another draft in this exact window.
    Outside identities/relationships must remain explicit open observations
    with grounding. Graph-inadmissible responses fail closed for reconciliation
    and are never rewritten by this staging step.

    Source identity and contents are provided by the caller; staging itself
    performs no access check or database action.
    """
    if (receipt_status != "completed" or type(output_tokens) is not int or type(output_cap) is not int
            or not 0 < output_tokens <= output_cap <= 32768):
        raise ContractError("direct_incomplete_receipt")
    value = _response(response)
    basis = _source_basis(source, start, end)
    if any(value[key] != expected for key, expected in basis.items()):
        raise ContractError("direct_stale_response")
    if not value["drafts"] and not value["residual"]:
        raise ContractError("direct_unaccounted_window")
    basis["response_digest"] = _digest(value)
    basis["receipt"] = {"status": receipt_status, "output_tokens": output_tokens, "output_cap": output_cap}
    evidence = {}
    stable_evidence = {}
    for key, raw in value["evidence"].items():
        first, last = raw["start"], raw["end"]
        if (not start <= first < last <= end or source.text[first:last] != raw["quote"] or
                sha256(raw["quote"].encode("utf-8")).hexdigest() != raw["quote_digest"]):
            raise ContractError("direct_invalid_anchor")
        anchor, = quote_anchors(source, first, last, raw["quote"], raw["relation"])
        if anchor["id"] in stable_evidence:
            raise ContractError("direct_duplicate_anchor")
        anchor["quote_digest"] = raw["quote_digest"]
        anchor["source_digest"] = basis["source_digest"]
        evidence[key] = anchor
        stable_evidence[anchor["id"]] = anchor

    namespace = {key: _digest([SCHEMA_VERSION, basis["source_id"], basis["source_digest"],
                              basis["window"], key]) for key in value["drafts"]}
    drafts = {}
    used_evidence = set()
    for key, row in value["drafts"].items():
        field_refs = row["field_evidence"]
        if set(field_refs) != _required_evidence_paths(row):
            raise ContractError("direct_unaccounted_field")
        all_refs = row["evidence_ids"]
        if {ref for refs in field_refs.values() for ref in refs} != set(all_refs):
            raise ContractError("direct_field_evidence_outside_draft")
        used_evidence.update(all_refs)
        payload = expand_reading(row["payload"])
        for link in payload["links"]:
            if link["target"] not in namespace:
                raise ContractError("direct_unknown_link_target")
            link["target"] = namespace[link["target"]]
        validate_content(payload)
        stable_id = namespace[key]
        drafts[stable_id] = {"id": stable_id, "local_id": key,
                             "kind": row["kind"], "payload": payload,
                             "polarity": row["polarity"], "frame": row["frame"],
                             "field_evidence": {field: _refs(refs, evidence)
                                                for field, refs in field_refs.items()},
                             "evidence_ids": _refs(all_refs, evidence)}
    validate_graph({key: (row["kind"], row["payload"]) for key, row in drafts.items()})

    observations = {}
    for field in ("open", "residual", "holds"):
        rows = []
        for ordinal, raw in enumerate(value[field]):
            owner = raw["owner"]
            if owner and owner not in namespace:
                raise ContractError("direct_unknown_observation_owner")
            used_evidence.update(raw["evidence_ids"])
            rows.append({**deepcopy(raw),
                         "id": _digest([SCHEMA_VERSION, basis, field, ordinal]),
                         "owner": namespace[owner] if owner else "",
                         "evidence_ids": _refs(raw["evidence_ids"], evidence)})
        observations[field] = rows
    if set(evidence) != used_evidence:
        raise ContractError("direct_unaccounted_evidence")

    # Retain all gaps for the independent reader. Exact citations alone do
    # not establish that every source meaning was considered.
    uncovered = []
    position = start
    for anchor in sorted(stable_evidence.values(), key=lambda item: (item["start"], item["end"])):
        if position < anchor["start"] and source.text[position:anchor["start"]].strip():
            uncovered.append([position, anchor["start"]])
        position = max(position, anchor["end"])
    if position < end and source.text[position:end].strip():
        uncovered.append([position, end])
    order_questions = ordering_questions(
        {key: {"links": row["payload"]["links"], "evidence": set(row["field_evidence"].get("payload.description", []))}
         for key, row in drafts.items()},
        [{"id": row["id"], "relation": row["relation"], "endpoints": [row["owner"]],
          "evidence": set(row["evidence_ids"])} for row in observations["open"] if row["category"] == "edge"])
    order_domains = []
    for owner, row in drafts.items():
        for index, link in enumerate(row["payload"]["links"]):
            if link["relation"] in ("before", "after") and "unknown" in (
                    row["payload"]["time"]["domain"], drafts[link["target"]]["payload"]["time"]["domain"]):
                order_domains.append({"owner": owner, "link_index": index, "target": link["target"],
                                      "evidence_ids": row["field_evidence"][f"payload.links.{index}"]})
    packet = {"schema": SCHEMA_VERSION, "basis": basis, "basis_digest": _digest(basis),
              "drafts": drafts, "evidence": stable_evidence, **observations,
              "uncovered_ranges": uncovered, "order_questions": order_questions, "order_domains": order_domains,
              "status": "provisional", "requires_independent_audit": True}
    packet["packet_digest"] = _digest(packet)
    return packet


def verify_staged_window(packet, source=None):
    """Check the complete packet fingerprint and optionally its source version.

    The fingerprint detects changes relative to a trusted recorded receipt.
    It is not a signature, access check, or substitute for independent audit.
    """
    if (not isinstance(packet, dict) or packet.get("schema") != SCHEMA_VERSION or
            packet.get("status") != "provisional" or packet.get("requires_independent_audit") is not True or
            packet.get("packet_digest") != _digest({key: value for key, value in packet.items()
                                                   if key != "packet_digest"}) or
            packet.get("basis_digest") != _digest(packet.get("basis"))):
        raise ContractError("direct_staged_packet_changed")
    if source is not None:
        basis = packet["basis"]
        actual = _source_basis(source, *basis["window"])
        if any(basis[key] != expected for key, expected in actual.items()):
            raise ContractError("direct_stale_source")
    return packet["packet_digest"]
