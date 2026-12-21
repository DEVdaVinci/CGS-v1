"""Typed proposals and grounded interpretation output.

The model may suggest content. Only CGS assigns record IDs, checks locators,
resolves references and determines which data can be written.
"""
from hashlib import sha256
import json
import re
from uuid import uuid5

from jsonschema import Draft202012Validator


KINDS = (
    "person", "organism", "species", "group", "organization", "culture", "institution", "polity",
    "place", "territory", "item", "resource", "ability", "rule", "definition", "role",
    "event", "state", "relationship", "claim", "observation", "belief", "motive", "goal",
    "work", "season", "episode", "volume", "chapter", "scene", "placement", "arc", "thread",
    "dialogue", "theme", "audience", "direction", "question", "alternative", "note",
)
COMMITMENTS = ("asserted", "tentative", "conditional", "hypothetical", "disputed", "open", "reported",
               "desired", "predicted", "superseded")
RELATIONS = ("participant", "performer", "place", "subject", "object", "holder", "source", "includes",
             "depicts", "mentions", "reveals", "before", "after", "overlaps", "depends_on", "supports",
             "qualifies", "opposes", "supersedes", "alternative_to", "member_of", "related_to",
             "causes", "enables", "prevents", "assigned_to", "part_of", "perspective", "aims_at", "other")


def string(limit, *, empty=False):
    return {"type": "string", "maxLength": limit, "minLength": 0 if empty else 1}


def array(items, limit):
    return {"type": "array", "items": items, "maxItems": limit}


def obj(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required, "additionalProperties": False}


LINK = obj({"relation": {"enum": RELATIONS}, "target": string(80), "role": string(150, empty=True),
            "qualifier": string(800, empty=True)})
TIME = obj({"domain": {"enum": ["world", "presentation", "unknown"]},
            "description": string(1200, empty=True),
            "lower": {"type": ["integer", "null"]}, "upper": {"type": ["integer", "null"]},
            "exact": {"type": ["integer", "null"]}})
ATTRIBUTE = obj({"field": string(150), "value_kind": {"enum": ["text", "decimal", "boolean", "unknown"]},
                 "value": {"type": ["string", "boolean", "null"], "maxLength": 2000},
                 "unit": string(150, empty=True), "polarity": {"enum": ["affirmed", "denied", "unknown"]},
                 "commitment": {"enum": COMMITMENTS}, "qualifier": string(1200, empty=True),
                 "holder": string(500, empty=True), "time": TIME})
CONTENT = {
    "kind": {"enum": KINDS}, "title": string(150), "description": string(10000),
    "commitment": {"enum": COMMITMENTS}, "holder": string(500, empty=True),
    "basis": {"enum": ["expressed", "contextual", "necessary", "defeasible", "speculative", "unknown"]},
    "confidence": {"enum": ["strong", "mixed", "weak", "unknown"]},
    "qualifiers": array(string(1200), 40), "classifications": array(string(100), 30),
    "attributes": array(ATTRIBUTE, 60),
    "time": TIME, "links": array(LINK, 100), "alternatives": array(string(2000), 24),
    "reason": string(1200, empty=True),
}
EVIDENCE_QUOTE = obj({"quote": string(2000), "relation": {"enum": ["supports", "qualifies", "opposes", "supersedes"]}})
READING_FIELDS = {"key": string(80), **CONTENT, "evidence": array(EVIDENCE_QUOTE, 24)}
READING = obj(READING_FIELDS, required=[key for key in READING_FIELDS if key != "attributes"])
EXTRACT = obj({"readings": array(READING, 250), "unresolved": array(string(2000), 60),
               "coverage": {"enum": ["checked", "partial"]}, "limits": array(string(1500), 20)})
FEEDBACK_FIELDS = {
    "route": {"enum": ["P3→P1", "P4→P2", "P5→P3", "P6→P4"]},
    "trigger": string(1200), "reading_ids": array(string(80), 40),
    "resolution": string(2000), "requires_recheck": {"type": "boolean"},
    "action": {"enum": ["resolved", "context_review", "author_clarification", "outside_source", "source_reread"]},
    "reread_reading_ids": array(string(80), 40), "reread_question": string(2000, empty=True),
    "reread_reason": {"enum": ["none", "unexamined_extent", "recoverable_evidence", "new_context"]},
}
FEEDBACK = obj(FEEDBACK_FIELDS, required=["route", "trigger", "reading_ids", "resolution"])
FEEDBACK_V4 = obj(FEEDBACK_FIELDS)
SYNTH_FIELDS = {"key": string(80), **CONTENT, "evidence_ids": array(string(80), 5000),
                    "reading_ids": array(string(80), 100),
                    "operation": {"enum": ["create", "update"]}, "target": string(80, empty=True),
                    "group": string(80, empty=True), "requires": array(string(80), 100),
                    "canonical_ref": string(80, empty=True)}
SYNTH_RECORD = obj(SYNTH_FIELDS, required=[key for key in SYNTH_FIELDS if key not in ("canonical_ref", "attributes", "evidence_ids")])
SYNTHESIS = obj({"records": array(SYNTH_RECORD, 1000), "feedback": array(FEEDBACK, 1500),
                 "unresolved": array(string(2000), 1500), "limitations": array(string(1500), 800)})
AUGMENTATION = obj({
    "target": string(80), "kind": {"enum": KINDS}, "reading_ids": SYNTH_FIELDS["reading_ids"],
    "evidence_ids": SYNTH_FIELDS["evidence_ids"], "reason": string(1200),
    "description": CONTENT["description"], "attributes": CONTENT["attributes"],
    "qualifiers": CONTENT["qualifiers"], "classifications": CONTENT["classifications"],
    "alternatives": CONTENT["alternatives"], "links": CONTENT["links"], "requires": SYNTH_FIELDS["requires"],
}, required=["target", "kind", "reading_ids", "reason"])
PARTITION_SYNTHESIS = obj({**SYNTHESIS["properties"], "augmentations": array(AUGMENTATION, 1000)})
RECONCILIATION_FIELDS = {
    "identity_merges": array(obj({"from": string(80), "to": string(80), "reason": string(1500)}), 200),
    "additional_links": array(obj({"from": string(80), "link": LINK}), 400),
    "joint_groups": array(obj({"members": array(string(80), 100), "reason": string(1500)}), 200),
    "feedback": array(FEEDBACK, 300), "unresolved": array(string(2000), 150),
    "limitations": array(string(1500), 80),
}
RECONCILIATION = obj(RECONCILIATION_FIELDS, required=[key for key in RECONCILIATION_FIELDS if key != "joint_groups"])
INTERMEDIATE = obj({
    "connections": array(obj({"readings": array(string(80), 80), "relationship": string(2000),
                              "commitment": {"enum": COMMITMENTS}}), 300),
    "feedback": array(FEEDBACK, 300), "unresolved": array(string(2000), 150),
    "limitations": array(string(1500), 80),
})
SYNTHESIS_V4 = obj({**SYNTHESIS["properties"], "feedback": array(FEEDBACK_V4, 1500)})
PARTITION_SYNTHESIS_V4 = obj({**PARTITION_SYNTHESIS["properties"], "feedback": array(FEEDBACK_V4, 1500)})
REVISION = obj({"target": string(80), "kind": {"enum": KINDS}, "reading_ids": SYNTH_FIELDS["reading_ids"],
                "evidence_ids": SYNTH_FIELDS["evidence_ids"], "reason": string(1200),
                "changes": obj({**{key: value for key, value in CONTENT.items() if key != "kind"},
                                "requires": SYNTH_FIELDS["requires"]}, required=[])},
               required=["target", "kind", "reading_ids", "reason", "changes"])
CONFIRMATION = obj({"target": string(80), "kind": {"enum": KINDS}, "reading_ids": SYNTH_FIELDS["reading_ids"],
                    "evidence_ids": SYNTH_FIELDS["evidence_ids"], "reason": string(1200)},
                   required=["target", "kind", "reading_ids", "reason"])
CONTEXT_REQUEST = obj({"reading_ids": array(string(80), 40), "origin_reading_ids": array(string(80), 40),
                       "workspace_ids": array(string(80), 40), "reason": string(1200)},
                      required=["reading_ids", "reason"])
PARTITION_SYNTHESIS_V5 = obj({**PARTITION_SYNTHESIS_V4["properties"], "revisions": array(REVISION, 1000),
                              "context_requests": array(CONTEXT_REQUEST, 40), "confirmations": array(CONFIRMATION, 1000)},
                             required=[*PARTITION_SYNTHESIS_V4["required"], "revisions"])
RECONCILIATION_V4 = obj({**RECONCILIATION_FIELDS, "feedback": array(FEEDBACK_V4, 300)},
                        required=RECONCILIATION["required"])
RECONCILIATION_V5 = obj({**RECONCILIATION_V4["properties"], "resynthesis_required": {"type": "boolean"},
                         "resynthesis_reason": string(1500, empty=True),
                         "context_requests": array(CONTEXT_REQUEST, 100), "confirmations": array(CONFIRMATION, 1000)},
                        required=[*RECONCILIATION_V4["required"], "resynthesis_required", "resynthesis_reason"])
INTERMEDIATE_V4 = obj({**INTERMEDIATE["properties"], "feedback": array(FEEDBACK_V4, 300)})
RECORD_CONTENT = obj({k: v for k, v in CONTENT.items() if k != "kind"},
                     required=[k for k in CONTENT if k not in ("kind", "basis", "confidence", "attributes")])


class ContractError(ValueError):
    """Safe code. Model output and source data stay out of diagnostics."""


def validate(schema, value):
    if next(Draft202012Validator(schema).iter_errors(value), None):
        raise ContractError("invalid_structured_output")


def validate_feedback_actions(items, all_reading_ids):
    """Check v4 feedback without rewriting or deduplicating its records."""
    known = set(all_reading_ids)
    for item in items:
        validate(FEEDBACK_V4, item)
        references = set(item["reading_ids"])
        targets = set(item["reread_reading_ids"])
        if (references | targets) - known:
            raise ContractError("invalid_feedback_reference")
        reread = item["action"] == "source_reread"
        question = item["reread_question"]
        reason = item["reread_reason"]
        if item["requires_recheck"] != reread:
            raise ContractError("invalid_feedback_action")
        if reread:
            if not targets or targets - references or not question.strip() or reason == "none":
                raise ContractError("invalid_feedback_action")
        elif targets or question or reason != "none":
            raise ContractError("invalid_feedback_action")


def decode(schema, output):
    if isinstance(output, str):
        output = output.strip()
        # Some models wrap the sole JSON document in a Markdown fence.
        if output.startswith("```json\n") and output.endswith("\n```"):
            output = output[len("```json\n"):-len("\n```")]
    try:
        value = json.loads(output)
    except (TypeError, ValueError):
        raise ContractError("invalid_json_output") from None
    validate(schema, value)
    return value


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def region_spans(text, size=12000, overlap=800):
    """Cover every original character with bounded windows, preferring paragraph breaks."""
    if size <= overlap or overlap < 0:
        raise ValueError("Invalid region limits")
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = text.rfind("\n", start + size // 2, end)
            if boundary > start + overlap:
                end = boundary + 1
        yield start, end
        if end == len(text):
            break
        start = end - overlap


def quote_anchors(source, start, end, quote, relation, *, exact_span=None):
    # Retain all locations for repeated wording. Never invent an offset.
    passage = source.text[start:end]
    locations = []
    if exact_span is not None:
        first, last = exact_span
        if (type(first) is not int or type(last) is not int or not start <= first < last <= end or
                source.text[first:last] != quote):
            raise ContractError("unverified_evidence_locator")
        locations = [(first - start, last - start)]
    else:
        offset = 0
        while (found := passage.find(quote, offset)) != -1:
            locations.append((found, found + len(quote)))
            offset = found + 1
    if not locations:
        # Models can collapse transcript line breaks or runs of spaces in a quotation.
        # Accept only one contiguous match with otherwise identical characters;
        # the persisted quotation and offsets always come from the original text.
        words = quote.split()
        if len(words) > 1:
            pattern = r"\s+".join(re.escape(word) for word in words)
            locations = [match.span() for match in re.finditer(pattern, passage)]
            if len(locations) != 1:
                locations = []
    if not locations or len(locations) > 100:
        raise ContractError("unverified_evidence_locator")
    matches = []
    for found, stop in locations:
        first = start + found
        last = start + stop
        exact_quote = source.text[first:last]
        digest = sha256(f"{source.id}:{first}:{last}:{relation}".encode()).hexdigest()
        # Identical bytes at the same position are duplicate evidence, even if
        # imported as different items. Other renditions retain their locators.
        root = source
        while getattr(root, "parent", None) is not None and getattr(root, "lineage_kind", "") in ("revision", "rendition"):
            root = root.parent
        # An exact, unique surrounding passage in a declared related rendition
        # can establish shared support while both raw locators remain distinct.
        # Short isolated or repeated language is insufficient for that alignment.
        support_source, support_first, support_last = source, first, last
        while getattr(support_source, "parent", None) is not None and getattr(support_source, "lineage_kind", "") in ("revision", "rendition"):
            parent = support_source.parent
            context_start = max(0, support_first - 30)
            context_end = min(len(support_source.text), support_last + 30)
            context = support_source.text[context_start:context_end]
            aligned = parent.text.find(context)
            if (len(context) < 60 or support_source.text.count(context) != 1 or
                    aligned == -1 or parent.text.find(context, aligned + 1) != -1):
                break
            support_first = aligned + support_first - context_start
            support_last = support_first + len(exact_quote)
            support_source = parent
        source_digest = getattr(support_source, "digest", None) or sha256(support_source.text.encode()).hexdigest()
        support_id = sha256(f"{root.id}:{source_digest}:{support_first}:{support_last}:{exact_quote}".encode()).hexdigest()
        matches.append({"id": digest, "source_id": str(source.id), "start": first, "end": last,
                        "relation": relation, "quote": exact_quote, "support_id": support_id})
        if getattr(source, "session_id", None):
            matches[-1].update(source_session_id=str(source.session_id), source_label=source.label)
    return matches


def recovery_notice(values, notice, schema):
    """Keep original notices intact when a recovery needs a bounded extra notice."""
    result = list(values)
    if len(result) < schema["maxItems"]:
        result.append(notice)
    else:
        for index in range(len(result) - 1, -1, -1):
            combined = result[index] + "\n" + notice
            if len(combined) <= schema["items"]["maxLength"]:
                result[index] = combined
                break
        else:
            raise ContractError("quote_recovery_limit")
    validate(schema, result)
    return result


def grounded_region(region, output, *, recover_invalid_quotes=False, exact_spans=None):
    value = decode(EXTRACT, output)
    seen = set()
    readings = []
    key_map = {}
    for item in value["readings"]:
        content_from(item)
        key = item["key"]
        if key in seen or not item["evidence"]:
            raise ContractError("invalid_reading_identity_or_evidence")
        seen.add(key)
        key_map[key] = str(uuid5(region.run_id, f"{region.ordinal}:{key}"))
    if exact_spans is not None and set(exact_spans) != seen:
        raise ContractError("source_compact_span_mismatch")
    rejected = {}
    omitted = set()
    for item in value["readings"]:
        evidence = {}
        key = key_map[item["key"]]
        coordinates = exact_spans[item["key"]] if exact_spans is not None else [None] * len(item["evidence"])
        if len(coordinates) != len(item["evidence"]):
            raise ContractError("source_compact_span_mismatch")
        for quoted, span in zip(item["evidence"], coordinates, strict=True):
            try:
                if exact_spans is not None and (not isinstance(span, (list, tuple)) or len(span) != 3 or
                                                span[2] != quoted["relation"]):
                    raise ContractError("source_compact_span_mismatch")
                anchors = quote_anchors(region.source, region.start, region.end, quoted["quote"], quoted["relation"],
                                        exact_span=span[:2] if span is not None else None)
            except ContractError as error:
                if not recover_invalid_quotes or str(error) != "unverified_evidence_locator":
                    raise
                rejected[key] = rejected.get(key, 0) + 1
                continue
            for anchor in anchors:
                evidence[anchor["id"]] = anchor
        if not evidence:
            omitted.add(key)
            continue
        reading = {**item, "key": key, "evidence": list(evidence.values())}
        reading["links"] = [{**link, "target": key_map.get(link["target"], link["target"])} for link in item["links"]]
        readings.append(reading)
    result = {**value, "readings": readings}
    if not rejected:
        return result
    if not readings:
        raise ContractError("unverified_evidence_locator")
    removed_links = 0
    for reading in readings:
        notices = []
        count = rejected.get(reading["key"], 0)
        if count:
            notices.append(f"Source reading omitted {count} unverified quotation(s). Only the retained locators are verified; "
                           "details dependent on omitted evidence remain unresolved.")
            if reading["confidence"] == "strong":
                reading["confidence"] = "mixed"
        links = [link for link in reading["links"] if link["target"] not in omitted]
        missing_links = len(reading["links"]) - len(links)
        if missing_links:
            removed_links += missing_links
            reading["links"] = links
            notices.append(f"Source reading omitted {missing_links} link(s) to readings that had no verified locator. "
                           "Those relationships remain unresolved.")
        if notices:
            reading["qualifiers"] = recovery_notice(reading["qualifiers"], " ".join(notices), CONTENT["qualifiers"])
    recovery = {"rejected_quotes": sum(rejected.values()), "affected_readings": len(rejected),
                "omitted_readings": len(omitted), "removed_links": removed_links,
                "retained_readings": len(readings), "retained_anchors": sum(len(r["evidence"]) for r in readings)}
    result["quote_recovery"] = recovery
    result["coverage"] = "partial"
    result["limits"] = recovery_notice(result["limits"],
        f"Source reading could not verify {recovery['rejected_quotes']} requested quotation(s) across "
        f"{recovery['affected_readings']} reading(s). {recovery['omitted_readings']} reading(s) and "
        f"{removed_links} link(s) to omitted readings were excluded. All retained evidence has verified original locators.",
        EXTRACT["properties"]["limits"])
    result["unresolved"] = recovery_notice(result["unresolved"],
        "The omitted quotations and details or relationships dependent on them remain unresolved. "
        "Only individually verified evidence was retained in this partial reading.", EXTRACT["properties"]["unresolved"])
    return result


def content_from(item):
    content = {field: item.get(field, [] if field == "attributes" else "unknown") for field in RECORD_CONTENT["properties"]}
    validate_content(content)
    return content


def validate_content(payload):
    validate(RECORD_CONTENT, payload)
    validate_time(payload["time"])
    for attribute in payload.get("attributes", []):
        kind, value = attribute["value_kind"], attribute["value"]
        if ((kind == "unknown" and value is not None) or
                (kind == "boolean" and type(value) is not bool) or
                (kind == "text" and (not isinstance(value, str) or not value.strip())) or
                (kind == "decimal" and (not isinstance(value, str) or not re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)", value)))):
            raise ContractError("invalid_typed_attribute_value")
        validate_time(attribute["time"])


def ambiguous_attribute_polarity(payload):
    """Earlier model output used both these encodings to express absence.

    Preserve the literal value and polarity; a source-backed author review is
    required before writing either potentially ambiguous combination.
    """
    return any(attribute["polarity"] == "denied" and (
        attribute["value_kind"] == "boolean" and attribute["value"] is False or
        attribute["value_kind"] == "decimal" and re.fullmatch(r"[+-]?0+(?:\.0+)?", str(attribute["value"]))
    ) for attribute in payload.get("attributes", []))


def validate_time(time):
    if time["lower"] is not None and time["upper"] is not None and time["lower"] > time["upper"]:
        raise ContractError("invalid_interval")
    if time["exact"] is not None and (
            (time["lower"] is not None and time["exact"] < time["lower"]) or
            (time["upper"] is not None and time["exact"] > time["upper"])):
        raise ContractError("invalid_interval")
    if time["domain"] == "unknown" and any(time[k] is not None for k in ("lower", "upper", "exact")):
        raise ContractError("unknown_time_has_numeric_value")
    if time["domain"] == "world" and any(time[k] is not None and time[k] < 0 for k in ("lower", "upper", "exact")):
        raise ContractError("invalid_world_time")


def validate_graph(records):
    """Check containment and temporal constraints across the prospective draft."""
    edges = {"containment": {}, "order": {}}
    adjacent = {key: set() for key in records}
    for record_id, (kind, content) in records.items():
        for link in content["links"]:
            target = link["target"]
            if target not in records:
                raise ContractError("dangling_draft_reference")
            relation = link["relation"]
            target_kind, target_content = records[target]
            if relation in ("includes", "part_of"):
                parent, child = (record_id, target) if relation == "includes" else (target, record_id)
                edges["containment"].setdefault(parent, set()).add(child)
            if relation in ("before", "after"):
                source_domain, target_domain = content["time"]["domain"], target_content["time"]["domain"]
                if source_domain != "unknown" and target_domain != "unknown" and source_domain != target_domain:
                    raise ContractError("incompatible_order_domains")
                first, second = (record_id, target) if relation == "before" else (target, record_id)
                edges["order"].setdefault(first, set()).add(second)
                adjacent[first].add(second)
                adjacent[second].add(first)
            if relation in ("depicts", "reveals") and kind not in (
                    "scene", "placement", "chapter", "episode", "work", "dialogue", "direction", "audience", "thread"):
                raise ContractError("invalid_narrative_link")
    remaining = set(records)
    while remaining:
        todo = [remaining.pop()]
        domains = set()
        while todo:
            key = todo.pop()
            domain = records[key][1]["time"]["domain"]
            if domain != "unknown":
                domains.add(domain)
            for neighbor in adjacent[key] & remaining:
                remaining.remove(neighbor)
                todo.append(neighbor)
        if len(domains) > 1:
            raise ContractError("incompatible_order_domains")
    for kind, graph in edges.items():
        # Kahn's algorithm checks the full graph without recursive stack growth.
        counts = {key: 0 for key in records}
        for targets in graph.values():
            for target in targets:
                counts[target] += 1
        queue = [key for key, count in counts.items() if not count]
        earliest = {}
        if kind == "order":
            for key, (_, payload) in records.items():
                time = payload["time"]
                earliest[key] = time["exact"] if time["exact"] is not None else time["lower"]
        seen = 0
        while queue:
            key = queue.pop()
            seen += 1
            if kind == "order":
                time = records[key][1]["time"]
                latest = time["exact"] if time["exact"] is not None else time["upper"]
                if earliest[key] is not None and latest is not None and earliest[key] > latest:
                    raise ContractError("incompatible_order_bounds")
            for target in graph.get(key, ()):
                if kind == "order" and earliest[key] is not None:
                    minimum = earliest[key] + 1
                    if earliest[target] is None or minimum > earliest[target]:
                        earliest[target] = minimum
                counts[target] -= 1
                if counts[target] == 0:
                    queue.append(target)
        if seen != len(records):
            raise ContractError("cyclic_draft_order_or_containment")


def record_evidence_ids(record, reading_map, error_code):
    if not record["reading_ids"] or set(record["reading_ids"]) - reading_map.keys():
        raise ContractError(error_code)
    allowed = set().union(*(reading_map[key] for key in record["reading_ids"]))
    cited = set(record.get("evidence_ids", []))
    # Inherit every original anchor when the model selects grounded readings
    # without narrowing their evidence. An explicit subset must still ground
    # every claimed reading and may never include an unrelated anchor.
    if not cited:
        cited = allowed
    if not cited or len(cited) > 5000 or cited - allowed or any(not cited & reading_map[key] for key in record["reading_ids"]):
        raise ContractError(error_code)
    return sorted(cited)


def validate_confirmations(items, reading_map, existing):
    """Ground explicit non-edits against the selected, authorized saved basis."""
    known = {row["id"]: row for row in existing}
    normalized = []
    for item in items:
        validate(CONFIRMATION, item)
        prior = known.get(item["target"])
        if not prior or prior["kind"] != item["kind"]:
            raise ContractError("invalid_existing_confirmation_target")
        cited = record_evidence_ids(item, reading_map, "unverified_existing_confirmation_support")
        normalized.append({**item, "evidence_ids": cited})
    return list({canonical(item): item for item in normalized}.values())


def grounded_synthesis(run, output, readings, existing, catalog=(), *, confirmations=()):
    value = decode(SYNTHESIS, output)
    evidence = {}
    selected_sources = {str(identifier) for identifier in run.source_ids} if hasattr(run, "source_ids") else None
    for reading in readings:
        for anchor in reading["evidence"]:
            if selected_sources is not None and str(anchor.get("source_id")) not in selected_sources:
                raise ContractError("unselected_synthesis_evidence_source")
            prior = evidence.get(anchor["id"])
            if prior is not None and any(prior.get(field) != anchor.get(field)
                                         for field in ("source_id", "start", "end", "quote", "relation")):
                raise ContractError("conflicting_synthesis_evidence_identity")
            evidence[anchor["id"]] = anchor
    reading_map = {r["key"]: {e["id"] for e in r["evidence"]} for r in readings}
    known = {r["id"]: r for r in existing}
    wiki = {r["id"]: r for r in catalog}
    wiki_targets = {r["canonical_id"] for r in existing if r.get("canonical_id")}
    assigned = {}
    targets = set()
    for record in value["records"]:
        if record["key"] in assigned:
            raise ContractError("duplicate_proposal_identity")
        if record["operation"] == "update":
            prior = known.get(record["target"])
            if not prior or prior["kind"] != record["kind"]:
                raise ContractError("invalid_update_target")
            if prior.get("write_reserved"):
                raise ContractError("reserved_context_update")
            target = record["target"]
        else:
            if record["target"]:
                raise ContractError("invalid_create_target")
            target = str(uuid5(run.id, "record:" + record["key"]))
        canonical_ref = record.get("canonical_ref")
        if canonical_ref:
            candidate = wiki.get(canonical_ref)
            if not candidate or candidate["kind"] != record["kind"]:
                raise ContractError("invalid_canonical_reference")
            if candidate.get("write_reserved"):
                raise ContractError("reserved_context_update")
            if record["operation"] == "update" and known[target].get("canonical_id") and known[target]["canonical_id"] != canonical_ref:
                raise ContractError("canonical_identity_change_requires_review")
            if canonical_ref in wiki_targets and (record["operation"] != "update" or
                    known[target].get("canonical_id") != canonical_ref):
                raise ContractError("duplicate_canonical_reference")
            wiki_targets.add(canonical_ref)
        if target in targets:
            raise ContractError("duplicate_proposal_target")
        assigned[record["key"]] = target
        targets.add(target)
    confirmed = validate_confirmations(confirmations, reading_map, existing)
    result, covered = [], {key for item in confirmed for key in item["reading_ids"]}
    for record in value["records"]:
        cited = record_evidence_ids(record, reading_map, "unverified_synthesis_support")
        covered.update(record["reading_ids"])
        payload = content_from(record)
        dependencies = set()
        mapped_links = []
        for link in payload["links"]:
            target = assigned.get(link["target"], link["target"])
            if target not in targets and target not in known:
                raise ContractError("unresolved_proposal_reference")
            if target in targets and target != assigned[record["key"]]:
                dependencies.add(target)
            mapped_links.append({**link, "target": target})
        payload["links"] = mapped_links
        explicit_dependencies = set()
        for required in record["requires"]:
            if required not in assigned:
                raise ContractError("unresolved_proposal_dependency")
            if assigned[required] != assigned[record["key"]]:
                explicit_dependencies.add(assigned[required])
        dependencies.update(explicit_dependencies)
        record_id = assigned[record["key"]]
        prior = known.get(record_id)
        canonical_ref = record.get("canonical_ref") or (prior or {}).get("canonical_id")
        canonical_kind = wiki[canonical_ref]["record_type"] if canonical_ref in wiki else (prior or {}).get("canonical_kind", "")
        selected_evidence = set(cited)
        anchors = [anchor for identifier, anchor in evidence.items() if identifier in selected_evidence]
        result.append({"record_id": record_id, "kind": record["kind"], "payload": payload,
                       "original": payload, "evidence": anchors, "dependencies": sorted(dependencies),
                       "explicit_dependencies": sorted(explicit_dependencies),
                       "group": record["group"], "operation": record["operation"],
                       "before": prior["payload"] if prior else None,
                       "canonical_id": canonical_ref, "canonical_kind": canonical_kind,
                       "expected_revision": prior["revision"] if prior else None})
    # Preserve a checked reading even when synthesis failed to give it a destination.
    # Its status is explicitly open and the audit identifies the residual.
    residual = []
    for reading in readings:
        if reading["key"] in covered:
            continue
        residual.append(reading["key"])
        payload = content_from(reading)
        unresolved_links = payload["links"]
        payload["links"] = []
        payload["commitment"] = "open"
        payload["reason"] = ("No verified structured destination was assigned. Review this retained reading. "
                             + ("Unresolved links: " + canonical(unresolved_links) if unresolved_links else ""))[:1200]
        result.append({"record_id": str(uuid5(run.id, "residual:" + reading["key"])),
                       "kind": reading["kind"], "payload": payload, "original": payload,
                       "evidence": reading["evidence"], "dependencies": [], "group": "",
                       "operation": "create", "expected_revision": None})
    if any(set(f["reading_ids"]) - reading_map.keys() for f in value["feedback"]):
        raise ContractError("invalid_feedback_reference")
    report = {"feedback": value["feedback"], "unresolved": value["unresolved"],
              "limitations": value["limitations"], "unmapped_readings": residual}
    if confirmed:
        report["existing_confirmations"] = [{**row, "evidence": [evidence[key] for key in row["evidence_ids"]]}
                                            for row in confirmed]
    return result, report


def partition_synthesis(value, ordinal, *, readings=None, all_reading_ids=None, previous=(), existing=(), catalog=(),
                        allow_augmentations=False, allow_revisions=False):
    """Namespace proposal identities while keeping earlier globally exposed keys."""
    validate(PARTITION_SYNTHESIS_V5 if allow_revisions else PARTITION_SYNTHESIS if allow_augmentations else SYNTHESIS, value)
    def scoped_key(key):
        combined = f"{ordinal}:{key}"
        return combined if len(combined) <= 80 else f"{ordinal}:{sha256(key.encode()).hexdigest()[:79-len(str(ordinal))]}"

    key_map = {record["key"]: scoped_key(record["key"]) for record in value["records"]}
    if len(key_map) != len(value["records"]) or len(set(key_map.values())) != len(key_map):
        raise ContractError("invalid_partition_identity")
    prior_keys = {r["key"] for part in previous for r in part["records"]}
    augmentations = value.get("augmentations", [])
    revisions = value.get("revisions", [])
    if len({r["target"] for r in revisions}) != len(revisions) or {r["target"] for r in revisions} & {a["target"] for a in augmentations}:
        raise ContractError("invalid_partition_revision_target")
    if allow_augmentations and set(key_map) & prior_keys:
        raise ContractError("invalid_partition_identity")
    if (augmentations or revisions) and readings is None:
        raise ContractError("invalid_partition_reading")
    if readings is not None:
        reading_map = {r["key"]: {e["id"] for e in r["evidence"]} for r in readings}
        allowed_feedback = set(all_reading_ids) if all_reading_ids is not None else reading_map.keys()
        if any(set(item["reading_ids"]) - allowed_feedback for item in value["feedback"]):
            raise ContractError("invalid_feedback_reference")
        if any((not item["reading_ids"] and not item.get("workspace_ids")) or
               set(item["reading_ids"]) - allowed_feedback or set(item.get("origin_reading_ids", [])) - reading_map.keys()
               for item in value.get("context_requests", [])):
            raise ContractError("invalid_context_request")
        saved = {r["id"]: r for r in existing}
        wiki = {r["id"]: r for r in catalog}
        if allow_revisions and "confirmations" in value:
            value["confirmations"] = validate_confirmations(value["confirmations"], reading_map, existing)
        if allow_augmentations and set(key_map) & saved.keys():
            raise ContractError("invalid_partition_identity")
        for record in value["records"]:
            content_from(record)
            if not record["reading_ids"] or set(record["reading_ids"]) - reading_map.keys():
                raise ContractError("invalid_partition_reading")
            record["evidence_ids"] = record_evidence_ids(record, reading_map, "invalid_partition_evidence")
            if {l["target"] for l in record["links"]} - (key_map.keys() | prior_keys | saved.keys()):
                raise ContractError("invalid_partition_reference")
            if set(record["requires"]) - (key_map.keys() | prior_keys):
                raise ContractError("invalid_partition_dependency")
            if record["operation"] == "update":
                if record["target"] not in saved or saved[record["target"]]["kind"] != record["kind"]:
                    raise ContractError("invalid_partition_target")
                if saved[record["target"]].get("write_reserved"):
                    raise ContractError("reserved_context_update")
                if (record.get("canonical_ref") and saved[record["target"]].get("canonical_id") and
                        record["canonical_ref"] != saved[record["target"]]["canonical_id"]):
                    raise ContractError("canonical_identity_change_requires_review")
            elif record["target"]:
                raise ContractError("invalid_partition_target")
            if record.get("canonical_ref") and (record["canonical_ref"] not in wiki or
                    wiki[record["canonical_ref"]]["kind"] != record["kind"]):
                raise ContractError("invalid_partition_canonical_reference")
            if record.get("canonical_ref") and wiki[record["canonical_ref"]].get("write_reserved"):
                raise ContractError("reserved_context_update")
        for augmentation in augmentations:
            augmentation["evidence_ids"] = record_evidence_ids(augmentation, reading_map, "invalid_partition_evidence")
            target = augmentation["target"]
            if target not in prior_keys:
                raise ContractError("invalid_partition_augmentation_target")
            links = {link["target"] for link in augmentation.get("links", [])}
            dependencies = set(augmentation.get("requires", []))
            if target in links or links - (key_map.keys() | prior_keys | saved.keys()):
                raise ContractError("invalid_partition_reference")
            if target in dependencies or dependencies - (key_map.keys() | prior_keys):
                raise ContractError("invalid_partition_dependency")
        for revision in revisions:
            revision["evidence_ids"] = record_evidence_ids(revision, reading_map, "invalid_partition_evidence")
            target = revision["target"]
            if target not in prior_keys or not revision["changes"]:
                raise ContractError("invalid_partition_revision_target")
            links = {link["target"] for link in revision["changes"].get("links", [])}
            dependencies = set(revision["changes"].get("requires", []))
            if target in links or links - (key_map.keys() | prior_keys | saved.keys()):
                raise ContractError("invalid_partition_reference")
            if target in dependencies or dependencies - (key_map.keys() | prior_keys):
                raise ContractError("invalid_partition_dependency")
    result = []
    for record in value["records"]:
        result.append({**record, "key": key_map[record["key"]],
                       "links": [{**link, "target": key_map.get(link["target"], link["target"])} for link in record["links"]],
                       "requires": [key_map.get(key, key) for key in record["requires"]],
                       "group": scoped_key(record["group"]) if record["group"] else ""})
    partition = {**value, "records": result}
    if allow_augmentations:
        partition["augmentations"] = [{**augmentation,
                                      "links": [{**link, "target": key_map.get(link["target"], link["target"])}
                                                for link in augmentation.get("links", [])],
                                      "requires": [key_map.get(key, key) for key in augmentation.get("requires", [])]}
                                     for augmentation in augmentations]
        if allow_revisions:
            normalized = []
            for revision in revisions:
                changes = dict(revision["changes"])
                if "links" in changes:
                    changes["links"] = [{**link, "target": key_map.get(link["target"], link["target"])} for link in changes["links"]]
                if "requires" in changes:
                    changes["requires"] = [key_map.get(key, key) for key in changes["requires"]]
                normalized.append({**revision, "changes": changes})
            partition["revisions"] = normalized
        # Check the complete prospective fold before accepting this checkpoint.
        # Earlier checkpoints stay immutable and a failed addition is never partial.
        fold_partition_records([*previous, partition])
    return partition


def fold_partition_records(parts):
    """Assemble additive support in partition order without modifying stored parts."""
    records = {}
    for part in parts:
        prior_keys = set(records)
        for record in part["records"]:
            if record["key"] in records:
                raise ContractError("duplicate_partition_identity")
            records[record["key"]] = dict(record)
        for augmentation in part.get("augmentations", []):
            validate(AUGMENTATION, augmentation)
            target = augmentation["target"]
            if target not in prior_keys or records[target]["kind"] != augmentation["kind"]:
                raise ContractError("invalid_partition_augmentation_target")
            prior = records[target]
            if (not augmentation["reading_ids"] or not augmentation.get("evidence_ids") or
                    not prior["reading_ids"] or not prior.get("evidence_ids")):
                raise ContractError("invalid_partition_evidence")
            candidate = dict(prior)
            description = augmentation.get("description", "")
            if description and description not in candidate["description"]:
                candidate["description"] += "\n" + description
            for field in ("reading_ids", "evidence_ids", "qualifiers", "classifications", "alternatives", "requires"):
                if field in augmentation:
                    candidate[field] = list(dict.fromkeys([*candidate.get(field, []), *augmentation[field]]))
            # Keep conflicting values with their individual commitment, holder and time.
            # Only exactly repeated attribute and link rows may be coalesced.
            for field in ("attributes", "links"):
                if field in augmentation:
                    candidate[field] = list({canonical(item): item for item in
                                             [*candidate.get(field, []), *augmentation[field]]}.values())
            try:
                validate(SYNTH_RECORD, candidate)
            except ContractError:
                raise ContractError("partition_augmentation_limit") from None
            content_from(candidate)
            records[target] = candidate
        for revision in part.get("revisions", []):
            validate(REVISION, revision)
            target = revision["target"]
            if target not in prior_keys or records[target]["kind"] != revision["kind"] or not revision["changes"]:
                raise ContractError("invalid_partition_revision_target")
            prior = records[target]
            if not revision["reading_ids"] or not revision.get("evidence_ids"):
                raise ContractError("invalid_partition_evidence")
            candidate = {**prior, **revision["changes"]}
            for field in ("reading_ids", "evidence_ids"):
                candidate[field] = list(dict.fromkeys([*prior[field], *revision[field]]))
            validate(SYNTH_RECORD, candidate)
            content_from(candidate)
            records[target] = candidate
    return list(records.values())


def _normalized_label(value):
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _append_only_text(base, additions):
    suffixes = []
    for value in additions:
        if not value.startswith(base):
            return None
        suffix = value[len(base):]
        if suffix and base and not base[-1].isspace() and not suffix[0].isspace():
            return None
        suffix = suffix.strip()
        if suffix and suffix not in suffixes:
            suffixes.append(suffix)
    return "\n".join(part for part in [base, *suffixes] if part)


def consolidate_append_only_updates(left, right, saved, reason):
    """Consolidate model-confirmed compatible additions against the exact saved basis.

    Nonadditive, protected or conflicting structured changes remain individual
    alternatives for review. The model must explicitly request semantic
    consolidation; these structural guards cannot prove prose compatibility.
    """
    if (left["kind"] != right["kind"] or left["kind"] != saved["kind"] or
            left["operation"] != "update" or right["operation"] != "update" or
            left["target"] != right["target"] or left["target"] != saved["id"] or
            left["group"] or right["group"] or left.get("canonical_ref", "") != right.get("canonical_ref", "") or
            (right.get("canonical_ref") and right["canonical_ref"] != saved.get("canonical_id"))):
        return None
    base = content_from({"kind": saved["kind"], **saved["payload"]})
    for field in ("title", "commitment", "holder", "basis", "confidence"):
        if any(record[field] != base[field] for record in (left, right)):
            return None
    merged = dict(right)
    description = _append_only_text(base["description"], [right["description"], left["description"]])
    if description is None:
        return None
    merged["description"] = description
    time = base["time"]
    if any(any(record["time"][field] != time[field] for field in ("domain", "lower", "upper", "exact"))
           for record in (left, right)):
        return None
    time_description = _append_only_text(time["description"], [right["time"]["description"], left["time"]["description"]])
    if time_description is None:
        return None
    merged["time"] = {**time, "description": time_description}
    for field in ("qualifiers", "classifications", "attributes", "links", "alternatives"):
        original = {canonical(item) for item in base[field]}
        if any(not original <= {canonical(item) for item in record.get(field, [])} for record in (left, right)):
            return None
        merged[field] = list({canonical(item): item for item in [*right.get(field, []), *left.get(field, [])]}.values())
    protected = saved.get("reviewed_changes", {})
    if any(field in merged and merged[field] != base.get(field) for field in protected.get("fields", [])):
        return None
    removed = {_normalized_label(label) for label in protected.get("removed_attributes", [])}
    changed = {_normalized_label(label) for label in protected.get("changed_attributes", [])}
    original_attributes = {canonical(item) for item in base["attributes"]}
    signatures = {}
    # Existing accepted alternatives can legitimately contain distinct values.
    # Reject a newly introduced conflicting scalar assertion, not the old data.
    attributes = sorted(merged["attributes"], key=lambda item: canonical(item) not in original_attributes)
    for attribute in attributes:
        label = _normalized_label(attribute["field"])
        new = canonical(attribute) not in original_attributes
        if new and (label in removed or label in changed):
            return None
        bounds = {key: value for key, value in attribute["time"].items() if key != "description"}
        key = (label, _normalized_label(attribute["holder"]), canonical(bounds))
        signature = canonical({field: attribute[field] for field in ("value_kind", "value", "unit", "polarity", "commitment")})
        prior_signatures = signatures.setdefault(key, set())
        if new and prior_signatures - {signature}:
            return None
        prior_signatures.add(signature)
    opposite = {"before": "after", "after": "before", "supports": "opposes", "opposes": "supports",
                "enables": "prevents", "prevents": "enables"}
    original_links = {canonical(link) for link in base["links"]}
    link_keys = {(link["target"], _normalized_label(link["role"]), link["relation"]) for link in merged["links"]}
    update_keys = {left["key"], right["key"], saved["id"]}
    for link in merged["links"]:
        if canonical(link) in original_links:
            continue
        if link["target"] in update_keys or (link["target"], _normalized_label(link["role"]), opposite.get(link["relation"])) in link_keys:
            return None
    if update_keys.intersection([*left["requires"], *right["requires"]]):
        return None
    for field in ("reading_ids", "evidence_ids", "requires"):
        merged[field] = list(dict.fromkeys([*right[field], *left[field]]))
    merged["reason"] = reason[:1200]
    try:
        validate(SYNTH_RECORD, merged)
        content_from(merged)
    except ContractError:
        return None
    return merged


def reconcile_partitions(parts, resolution, *, evidence_support=None, existing=(), update_merge_log=None):
    """Apply bounded reconciliation. Never erase an identified reading or its support."""
    validate(RECONCILIATION, resolution)
    records = {record["key"]: record for record in fold_partition_records(parts)}
    aliases = {}
    evidence_support = evidence_support or {}
    saved_targets = {row["id"]: row for row in existing}
    for merge in resolution["identity_merges"]:
        old, new = merge["from"], merge["to"]
        if old == new or old not in records or new not in records or old in aliases or new in aliases:
            raise ContractError("invalid_identity_merge")
        left, right = records[old], records[new]
        if (left["operation"] == right["operation"] == "update" and left["target"] == right["target"] and
                left["target"] in saved_targets):
            combined = consolidate_append_only_updates(left, right, saved_targets[left["target"]], merge["reason"])
            if update_merge_log is not None:
                update_merge_log.append({"from": old, "to": new, "target": left["target"],
                                         "reason": merge["reason"], "consolidated": combined is not None})
            if combined is not None:
                records[new] = combined
                aliases[old] = new
                del records[old]
            continue
        left_support = {evidence_support.get(e, e) for e in left["evidence_ids"]}
        right_support = {evidence_support.get(e, e) for e in right["evidence_ids"]}
        # Merging an update target, conflicting existing Wiki reference, or distinct
        # commitment changes meaning. Leave such cases for author review.
        if (left["kind"] != right["kind"] or left["commitment"] != right["commitment"] or
                left["operation"] != "create" or right["operation"] != "create" or
                left.get("canonical_ref") != right.get("canonical_ref") or
                left["time"] != right["time"] or left["holder"] != right["holder"] or
                left["group"] or right["group"] or
                (left["kind"] in ("event", "scene", "placement", "claim", "relationship") and
                 not left_support & right_support)):
            continue
        original = dict(right)
        joined = right["description"]
        if left["description"] not in joined:
            joined += "\n" + left["description"]
        if len(joined) > 10000:
            continue
        right["description"] = joined
        for field in ("reading_ids", "evidence_ids", "qualifiers", "classifications", "alternatives", "requires"):
            right[field] = list(dict.fromkeys(right[field] + left[field]))
        right["attributes"] = list({canonical(item): item for item in [*right.get("attributes", []), *left.get("attributes", [])]}.values())
        if left["title"] != right["title"]:
            right["qualifiers"] = [*right["qualifiers"], f"Proposed identity also described as {left['title']}."]
        right["links"] = right["links"] + left["links"]
        try:
            validate(SYNTH_RECORD, right)
        except ContractError:
            records[new] = original
            continue
        aliases[old] = new
        del records[old]
    def resolve(key):
        seen = set()
        while key in aliases:
            if key in seen:
                raise ContractError("invalid_identity_merge")
            seen.add(key)
            key = aliases[key]
        return key
    for additional in resolution["additional_links"]:
        origin, target = resolve(additional["from"]), resolve(additional["link"]["target"])
        if origin not in records or target not in records:
            raise ContractError("unknown_cross_partition_link")
        records[origin]["links"] = [*records[origin]["links"], {**additional["link"], "target": target}]
    # Conflicting modifications to the same persisted record remain explicit
    # alternative draft records. They cannot both overwrite the same identity.
    targets = {}
    unresolved = []
    for record in records.values():
        if record["operation"] != "update":
            continue
        target = record["target"]
        if target not in targets:
            targets[target] = record
            continue
        first = targets[target]
        if first["operation"] == "update":
            first["operation"], first["target"] = "create", ""
            first["canonical_ref"] = ""
            first["links"] = [*first["links"], {"relation": "alternative_to", "target": target, "role": "",
                                               "qualifier": "Competing proposed modification; preserve the current saved record."}]
        first["commitment"] = "open"
        first["reason"] = "Another partition proposed a different modification; review before resolving."
        record["operation"], record["target"] = "create", ""
        record["commitment"] = "open"
        record["canonical_ref"] = ""
        record["links"] = [*record["links"], {"relation": "alternative_to", "target": target, "role": "", "qualifier": "Competing modification to the same existing record"}]
        unresolved.append("Two proposed modifications target the same saved record; both are open for review.")
    canonical_keys = {}
    for record in records.values():
        canonical_id = record.get("canonical_ref")
        if not canonical_id:
            continue
        if canonical_id not in canonical_keys:
            canonical_keys[canonical_id] = record["key"]
            continue
        record["canonical_ref"] = ""
        record["commitment"] = "open"
        record["links"] = [*record["links"], {"relation": "alternative_to", "target": canonical_keys[canonical_id],
                                              "role": "", "qualifier": "Additional description of the same proposed Wiki identity"}]
        unresolved.append("Multiple descriptions refer to one Wiki identity. Review the additional open material before combining them.")
    for group in resolution.get("joint_groups", []):
        members = {resolve(key) for key in group["members"]}
        if members - records.keys():
            raise ContractError("unknown_joint_group_member")
        for prior_group in {records[key]["group"] for key in members} - {""}:
            members.update(key for key, r in records.items() if r["group"] == prior_group)
        label = "joint-" + sha256("|".join(sorted(members)).encode()).hexdigest()[:24]
        for member in members:
            records[member]["group"] = label
    for record in records.values():
        record["links"] = list({canonical(link): link for link in
                                ({**link, "target": resolve(link["target"])} for link in record["links"])}.values())
        record["requires"] = list(dict.fromkeys(resolve(key) for key in record["requires"] if resolve(key) != record["key"]))
    result = {"records": list(records.values()), "feedback": [*resolution["feedback"], *(f for p in parts for f in p["feedback"])],
              "unresolved": list(dict.fromkeys([*unresolved, *resolution["unresolved"], *(u for p in parts for u in p["unresolved"])])),
              "limitations": [*resolution["limitations"], *(l for p in parts for l in p["limitations"])]}
    validate(SYNTHESIS, result)
    return result
