"""Hold unrecognized source relationship types without guessing their meaning."""
from copy import deepcopy
from hashlib import sha256
import json

from .contracts import ContractError, EVIDENCE_QUOTE, LINK, recovery_notice, validate


def _require(condition):
    if not condition:
        raise ContractError("invalid_structured_output")


def recover_unknown_source_relations(raw, schema):
    """Recover only isolated unknown evidence or link relation enums.

    Keep each original field in the recovery receipt, never invent an enum,
    and retain only readings with independently valid remaining evidence.
    Any other malformed structure still fails the complete source contract.
    """
    def unique_pairs(pairs):
        value = {}
        for key, item in pairs:
            _require(key not in value)
            value[key] = item
        return value

    def invalid_constant(_):
        raise ContractError("invalid_structured_output")

    _require(isinstance(raw, str) and 0 < len(raw) <= 2 * 1024 * 1024)
    text = raw.strip()
    if text.startswith("```json\n") and text.endswith("\n```"):
        text = text[8:-4]
    try:
        value = json.loads(text, object_pairs_hook=unique_pairs, parse_constant=invalid_constant)
    except (ValueError, RecursionError) as error:
        raise ContractError("invalid_structured_output") from error
    _require(isinstance(value, dict) and isinstance(value.get("readings"), list) and
             0 < len(value["readings"]) <= schema["properties"]["readings"]["maxItems"])
    validate(schema, {**value, "readings": []})
    reading_schema = schema["properties"]["readings"]["items"]
    evidence_schema = EVIDENCE_QUOTE["properties"]
    link_schema = LINK["properties"]
    keys, held_evidence, held_links, held_readings, retained = set(), [], [], {}, []
    for original in value["readings"]:
        _require(isinstance(original, dict) and isinstance(original.get("evidence"), list) and
                 0 < len(original["evidence"]) <= reading_schema["properties"]["evidence"]["maxItems"])
        reading = deepcopy(original)
        key = reading.get("key")
        validate(reading_schema["properties"]["key"], key)
        _require(key not in keys)
        keys.add(key)
        evidence = []
        for citation in reading["evidence"]:
            _require(isinstance(citation, dict) and set(citation) == set(evidence_schema))
            validate(evidence_schema["quote"], citation["quote"])
            relation = citation["relation"]
            if relation in evidence_schema["relation"]["enum"]:
                evidence.append(citation)
            else:
                _require(type(relation) is str and 0 < len(relation) <= 150)
                held_evidence.append({"reading": key, "evidence": citation, "reason": "unrecognized_evidence_relation"})
        reading["evidence"] = evidence
        if "links" in reading:
            _require(isinstance(reading["links"], list) and
                     len(reading["links"]) <= reading_schema["properties"]["links"]["maxItems"])
            links = []
            for link in reading["links"]:
                _require(isinstance(link, dict) and set(link) == set(link_schema))
                for name in link_schema.keys() - {"relation"}:
                    validate(link_schema[name], link[name])
                if link["relation"] in link_schema["relation"]["enum"]:
                    links.append(link)
                else:
                    _require(type(link["relation"]) is str and 0 < len(link["relation"]) <= 150)
                    held_links.append({"reading": key, "link": link, "reason": "unrecognized_relation"})
            reading["links"] = links
        if not evidence:
            # Validate the non-evidence portion before quarantining. The held
            # original, including every citation, remains available for review.
            validate({**reading_schema, "properties": {**reading_schema["properties"],
                "evidence": {"type": "array", "maxItems": 0}}}, reading)
            held_readings[key] = original
            continue
        validate(reading_schema, reading)
        retained.append(reading)
    _require(bool(retained) and bool(held_evidence or held_links))
    for reading in retained:
        if "links" in reading:
            keep = []
            for link in reading["links"]:
                if link["target"] in held_readings:
                    held_links.append({"reading": reading["key"], "link": link, "reason": "held_reading"})
                else:
                    keep.append(link)
            reading["links"] = keep
        affected = any(item["reading"] == reading["key"] for item in [*held_evidence, *held_links])
        if affected:
            reading["qualifiers"] = recovery_notice(reading.get("qualifiers", []),
                "An unrecognized evidence or relationship type is held for review. Do not treat the held material as verified.",
                reading_schema["properties"]["qualifiers"])
    repaired = {**value, "readings": retained, "coverage": "partial"}
    repaired["limits"] = recovery_notice(repaired["limits"],
        f"Held {len(held_evidence)} unrecognized evidence relation(s), {len(held_links)} relationship(s), "
        f"and {len(held_readings)} reading(s) without remaining usable evidence. No substitute relation was assigned.",
        schema["properties"]["limits"])
    for key in sorted({item["reading"] for item in [*held_evidence, *held_links]} | set(held_readings)):
        title = next(row["title"] for row in value["readings"] if row["key"] == key)
        repaired["unresolved"] = recovery_notice(repaired["unresolved"],
            f"Evidence or relationship type unresolved for {title} ({key}); review the held original material.",
            schema["properties"]["unresolved"])
    validate(schema, repaired)
    return repaired, {"original_sha256": sha256(raw.encode("utf-8")).hexdigest(), "original": raw,
                       "held_evidence": held_evidence, "held_links": held_links, "held_readings": held_readings}
