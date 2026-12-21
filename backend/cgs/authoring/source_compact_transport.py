"""Versioned sparse source reading wire format with exact, reversible locators.

This is an opt-in codec, independent of the worker and grounded storage. The
ordinary grounding path can consume unique reconstructed quotations directly.
For repeated quotations it must consume explicit spans or reject the response.
"""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from hashlib import sha256
import json
import re

from .compact_output import compact_reading, expand_reading
from .contracts import (
    ATTRIBUTE, EXTRACT, EVIDENCE_QUOTE, LINK, READING_FIELDS, ContractError,
    canonical, content_from, recovery_notice, validate,
)

VERSION = "cgs.source-compact.v1"
VERSION_V2 = "cgs.source-compact.v2"
CELL_WORDS = 16
READING_KEYS = ("key", "kind", "title", "description", "commitment", "evidence")
OPTIONAL_KEYS = ("holder", "basis", "confidence", "qualifiers", "classifications",
                 "attributes", "time", "links", "alternatives", "reason")
ATTRIBUTE_KEYS = ("field", "value_kind", "value", "unit", "holder", "commitment",
                  "polarity", "time", "qualifier")
LINK_KEYS = ("relation", "target", "role", "qualifier")

INSTRUCTIONS = """Use the ordinary source reading and independent audit semantics. Read the full exact
source extent; cells are consecutive strings without separators. Return an object
with key (echo the request key), readings, unresolved, limits, and coverage
(checked or partial). Each reading is [key,kind,title,description,commitment,
evidence,optional]. Evidence is a nonempty array of [relation,locator] entries;
relation is supports, qualifies, opposes or supersedes. A locator is an exact
unique verbatim quote, [startCell,exactQuote] unique among starts in that cell,
or [startCell,exactStartFragment,endCell,exactEndFragment]. Both boundary
fragments must occur exactly once inside their stated cells and delimit the
entire intended citation; do not normalize spacing or infer omitted text.
When unable to ground a claim exactly, preserve the issue in unresolved/limits
and mark coverage partial. Never fabricate a locator or silently omit material.
Optional is a list of [index,value] pairs, each index used at most once:
0 holder, 1 basis, 2 confidence, 3 qualifiers, 4 classifications, 5 attributes,
6 time, 7 links, 8 alternatives, 9 reason. Include every known or applicable
field, including uncertain commitments and alternative readings. Omissions
mean only the ordinary empty or unknown defaults. Attribute rows are
[field,value_kind,value,unit,holder,commitment,polarity,time,qualifier]. Link
rows are [relation,target,role,qualifier]. Time is the ordinary complete object
with domain, description, lower, upper, exact. Preserve all nested meanings,
including false, zero, sign, actor, stance, modality, polarity, chronology and
negation. Link targets must be local reading keys or explicitly supplied IDs.
Do not treat independent audit as approval, and keep unresolved claims visible."""


INSTRUCTIONS_V2 = INSTRUCTIONS.replace(
    "unique verbatim quote, [startCell,exactQuote] unique among starts in that cell,\n"
    "or [startCell,exactStartFragment,endCell,exactEndFragment]. Both boundary\n"
    "fragments must occur exactly once inside their stated cells and delimit the\n"
    "entire intended citation; do not normalize spacing or infer omitted text.",
    "unique full verbatim quote, or [startCell,exactFullQuote] unique among starts\n"
    "in that cell. In either form copy the entire contiguous citation, including\n"
    "every intervening character even across cell boundaries. Never use a pair of\n"
    "start/end fragments. If the full quote has repeated starts in the selected\n"
    "cell, select a longer exact quote that uniquely identifies the intended\n"
    "occurrence and supports the same reading, or leave the issue unresolved.\n"
    "Do not normalize spacing, infer omitted text or guess which occurrence.",
)


def _require(condition, code):
    if not condition:
        raise ContractError(code)


def _tuple_schema(fields):
    fields = list(fields)
    return {"type": "array", "prefixItems": fields, "items": False,
            "minItems": len(fields), "maxItems": len(fields)}


def _array(schema, limit, minimum=0):
    return {"type": "array", "items": schema, "minItems": minimum, "maxItems": limit}


_CELL = {"type": "integer", "minimum": 0}
_QUOTE = EVIDENCE_QUOTE["properties"]["quote"]
_LOCATOR = {"oneOf": [_QUOTE, _tuple_schema((_CELL, _QUOTE)),
                      _tuple_schema((_CELL, _QUOTE, _CELL, _QUOTE))]}
_EVIDENCE = _array(_tuple_schema((EVIDENCE_QUOTE["properties"]["relation"], _LOCATOR)), 24, 1)
_OPTIONAL_FIELDS = {**READING_FIELDS,
                    "attributes": _array(_tuple_schema(ATTRIBUTE["properties"][k] for k in ATTRIBUTE_KEYS), 60),
                    "links": _array(_tuple_schema(LINK["properties"][k] for k in LINK_KEYS), 100)}
_OPTIONAL = _array({"oneOf": [_tuple_schema(({"const": index}, _OPTIONAL_FIELDS[name]))
                              for index, name in enumerate(OPTIONAL_KEYS)]}, len(OPTIONAL_KEYS))
_READING = _tuple_schema([*(READING_FIELDS[k] for k in READING_KEYS[:-1]), _EVIDENCE, _OPTIONAL])
SCHEMA = {**EXTRACT, "properties": {**EXTRACT["properties"], "key": {"type": "string"},
                                      "readings": _array(_READING, 250)},
          "required": [*EXTRACT["required"], "key"]}

_LOCATOR_V2 = {"oneOf": [_QUOTE, _tuple_schema((_CELL, _QUOTE))]}
_EVIDENCE_V2 = _array(_tuple_schema((EVIDENCE_QUOTE["properties"]["relation"], _LOCATOR_V2)), 24, 1)
_READING_V2 = _tuple_schema([*(READING_FIELDS[k] for k in READING_KEYS[:-1]), _EVIDENCE_V2, _OPTIONAL])
SCHEMA_V2 = {**SCHEMA, "properties": {**SCHEMA["properties"], "readings": _array(_READING_V2, 250)}}


def _protocol_contract(protocol):
    _require(type(protocol) is int and protocol in (1, 2), "source_compact_invalid_protocol")
    return (VERSION, INSTRUCTIONS, SCHEMA) if protocol == 1 else (VERSION_V2, INSTRUCTIONS_V2, SCHEMA_V2)


def _strict_json(raw):
    def unique_pairs(pairs):
        result = {}
        for name, value in pairs:
            _require(name not in result, "source_compact_duplicate_json_key")
            result[name] = value
        return result

    def invalid_constant(_):
        raise ContractError("source_compact_invalid_json")

    _require(isinstance(raw, str), "source_compact_invalid_json")
    try:
        return json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=invalid_constant)
    except (ValueError, RecursionError) as error:
        raise ContractError("source_compact_invalid_json") from error


def _missing_array_close(line):
    """Return the one schema-constrained row repair, if it is unambiguous.

    The only permitted edit is inserting a missing closing array delimiter
    outside a JSON string. Do not change a value, key, comma or quote.
    """
    try:
        json.loads(line)
    except json.JSONDecodeError as error:
        _require(error.pos == len(line), "source_compact_invalid_json")
    else:
        raise ContractError("source_compact_invalid_json")
    boundaries = []
    stack = []
    in_string = escaped = False
    for offset, char in enumerate(line):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            stack.append(char)
        elif char in "]}":
            _require(stack and stack.pop() == ("[" if char == "]" else "{"),
                     "source_compact_invalid_json")
        elif char == "," and stack and stack[-1] == "[":
            boundaries.append(offset)
    _require(not in_string and stack == ["["] and len(boundaries) <= 2000,
             "source_compact_invalid_json")
    alternatives = {}
    for offset in [*boundaries, len(line)]:
        repaired = line[:offset] + "]" + line[offset:]
        try:
            row = _strict_json(repaired)
            validate(_READING_V2, row)
            slots = [pair[0] for pair in row[-1]]
            _require(len(set(slots)) == len(slots), "source_compact_duplicate_field")
        except ContractError:
            continue
        alternatives.setdefault(canonical(row), offset)
        _require(len(alternatives) == 1, "source_compact_ambiguous_syntax_repair")
    _require(len(alternatives) == 1, "source_compact_invalid_json")
    return next(iter(alternatives.values()))


def repair_v2_reading_delimiters(raw):
    """Recover isolated complete reading lines with one missing `]` each.

    An entire ordinary envelope and every row must still pass strict decoding.
    This intentionally excludes arbitrary JSON repair and truncated responses.
    Positions refer to the original unmodified response.
    """
    _require(isinstance(raw, str) and 0 < len(raw) <= 2 * 1024 * 1024,
             "source_compact_invalid_json")
    lines = raw.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if re.fullmatch(r'\s*"readings"\s*:\s*\[\s*', line)]
    _require(len(starts) == 1, "source_compact_invalid_json")
    first = starts[0] + 1
    last = next((i for i in range(first, len(lines)) if re.fullmatch(r"\s*\]\s*,?\s*", lines[i])), None)
    _require(last is not None and 0 < last - first <= 250, "source_compact_invalid_json")
    positions = []
    absolute = sum(map(len, lines[:first]))
    for index in range(first, last):
        line = lines[index]
        stripped = line.strip()
        _require(stripped.startswith("[") and len(stripped) <= 65536 and
                 stripped.endswith(",") == (index < last - 1), "source_compact_invalid_json")
        row = stripped.removesuffix(",")
        try:
            _strict_json(row)
        except ContractError as error:
            _require(str(error) == "source_compact_invalid_json" and len(positions) < 8,
                     "source_compact_invalid_json")
            positions.append(absolute + len(line) - len(line.lstrip()) + _missing_array_close(row))
        absolute += len(line)
    _require(bool(positions), "source_compact_invalid_json")
    repaired = raw
    for position in reversed(positions):
        repaired = repaired[:position] + "]" + repaired[position:]
    value = _strict_json(repaired)
    validate(SCHEMA_V2, value)
    return value, {"raw_sha256": sha256(raw.encode("utf-8")).hexdigest(),
                   "repaired_sha256": sha256(repaired.encode("utf-8")).hexdigest(),
                   "inserted_closing_array_offsets": positions, "original": raw}


def recover_v2_structured_options(value):
    """Repair a uniquely nested optional pair; hold unknown relation values.

    All other content and all valid links remain exact. Do not infer a relation
    from its prose or strip an otherwise valid reading because one edge failed.
    """
    _require(isinstance(value, dict) and isinstance(value.get("readings"), list) and
             0 < len(value["readings"]) <= 250, "invalid_structured_output")
    validate(SCHEMA_V2, {**value, "readings": []})
    rows, splits, held = [], [], []
    for row in value["readings"]:
        _require(isinstance(row, list) and len(row) == 7 and isinstance(row[-1], list), "invalid_structured_output")
        validate(_READING_V2, [*row[:-1], []])
        options = []
        for pair in row[-1]:
            _require(isinstance(pair, list) and len(pair) >= 2, "invalid_structured_output")
            if len(pair) > 2:
                separated = [pair[:2], *pair[2:]]
                for option in separated:
                    validate(_OPTIONAL["items"], option)
                options.extend(separated)
                splits.append({"reading": row[0], "original": pair, "separated": separated})
                continue
            if pair[0] == 7 and isinstance(pair[1], list):
                links = []
                for link in pair[1]:
                    _require(isinstance(link, list) and len(link) == len(LINK_KEYS), "invalid_structured_output")
                    relation = link[0]
                    if relation not in LINK["properties"]["relation"]["enum"]:
                        _require(type(relation) is str and 0 < len(relation) <= 150, "invalid_structured_output")
                        for key, field_value in zip(LINK_KEYS[1:], link[1:], strict=True):
                            validate(LINK["properties"][key], field_value)
                        held.append({"reading": row[0], "link": dict(zip(LINK_KEYS, link)),
                                     "reason": "unrecognized_relation"})
                    else:
                        links.append(link)
                pair = [7, links]
            validate(_OPTIONAL["items"], pair)
            options.append(pair)
        slots = [pair[0] for pair in options]
        _require(len(set(slots)) == len(slots), "source_compact_duplicate_field")
        repaired_row = [*row[:-1], options]
        validate(_READING_V2, repaired_row)
        rows.append(repaired_row)
    _require(bool(splits or held), "invalid_structured_output")
    repaired = {**value, "readings": rows}
    validate(SCHEMA_V2, repaired)
    return repaired, {"split_optional_pairs": splits, "held_links": held}


def _unique_location(text, fragment):
    _require(type(fragment) is str and bool(fragment), "source_compact_invalid_locator")
    start = text.find(fragment)
    _require(start >= 0 and text.find(fragment, start + 1) == -1, "source_compact_ambiguous_locator")
    return start


@dataclass(frozen=True)
class SourceExtent:
    """Exact permitted range, including source identity and revision-by-digest."""

    source_id: str
    source_digest: str
    start: int
    end: int
    text: str

    def __post_init__(self):
        _require(type(self.source_id) is str and bool(self.source_id)
                 and type(self.source_digest) is str and re.fullmatch(r"[0-9a-f]{64}", self.source_digest)
                 and type(self.start) is int and type(self.end) is int and 0 <= self.start < self.end
                 and type(self.text) is str and len(self.text) == self.end - self.start,
                 "source_compact_invalid_extent")

    @classmethod
    def from_source(cls, source_id, source_text, start, end):
        _require(isinstance(source_id, str) and bool(source_id) and isinstance(source_text, str)
                 and type(start) is int and type(end) is int and 0 <= start < end <= len(source_text),
                 "source_compact_invalid_extent")
        return cls(source_id, sha256(source_text.encode("utf-8")).hexdigest(), start, end, source_text[start:end])

    @property
    def cuts(self):
        starts = [match.start() for match in re.finditer(r"\S+", self.text)][::CELL_WORDS]
        return (0, *starts[1:], len(self.text))

    def cells(self):
        cuts = self.cuts
        return [[index, self.text[first:last]] for index, (first, last) in enumerate(zip(cuts, cuts[1:]))]

    def resolve(self, locator, *, protocol=1):
        """Return exact half-open offsets relative to this immutable extent."""
        _require(type(protocol) is int and protocol in (1, 2), "source_compact_invalid_protocol")
        if type(locator) is str:
            first = _unique_location(self.text, locator)
            return first, first + len(locator)
        lengths = (2, 4) if protocol == 1 else (2,)
        _require(type(locator) is list and len(locator) in lengths, "source_compact_invalid_locator")
        cuts = self.cuts
        first_cell = locator[0]
        _require(type(first_cell) is int and 0 <= first_cell < len(cuts) - 1,
                 "source_compact_invalid_locator")
        left = locator[1]
        _require(type(left) is str and bool(left), "source_compact_invalid_locator")
        cell_start, cell_end = cuts[first_cell:first_cell + 2]
        if len(locator) == 2:
            found = self.text.find(left, cell_start)
            another = self.text.find(left, found + 1) if found >= 0 else -1
            _require(cell_start <= found < cell_end and (another < 0 or another >= cell_end),
                     "source_compact_ambiguous_locator")
            return found, found + len(left)
        last_cell, right = locator[2:]
        _require(type(last_cell) is int and first_cell <= last_cell < len(cuts) - 1,
                 "source_compact_invalid_locator")
        first = cell_start + _unique_location(self.text[cell_start:cell_end], left)
        last_start, last_end = cuts[last_cell:last_cell + 2]
        last = last_start + _unique_location(self.text[last_start:last_end], right) + len(right)
        _require(first < last and first + len(left) <= last and last - len(right) >= first,
                 "source_compact_invalid_boundary_order")
        return first, last

    def encode(self, first, last, *, protocol=1):
        """Choose a reversible compact locator for a previously verified span."""
        _require(type(first) is int and type(last) is int and 0 <= first < last <= len(self.text),
                 "source_compact_invalid_boundary_order")
        _require(type(protocol) is int and protocol in (1, 2), "source_compact_invalid_protocol")
        text = self.text
        cuts = self.cuts
        start_cell = bisect_right(cuts, first) - 1
        quote = text[first:last]
        options = [quote, [start_cell, quote]]
        if protocol == 1:
            end_cell = bisect_left(cuts, last) - 1
            for width in (4, 8, 12, 16, 24):
                left = text[first:min(first + width, cuts[start_cell + 1], last)]
                right = text[max(last - width, cuts[end_cell], first):last]
                options.append([start_cell, left, end_cell, right])
        exact = []
        for locator in options:
            try:
                if self.resolve(locator, protocol=protocol) == (first, last):
                    exact.append(locator)
            except ContractError:
                continue
        _require(bool(exact), "source_compact_unlocatable_quote")
        return min(exact, key=lambda locator: len(canonical(locator).encode("utf-8")))


@dataclass(frozen=True)
class SourceRequest:
    extent: SourceExtent
    context_basis: str
    known_ids: tuple
    key: str
    input: str
    protocol: int = 1


def prepare_request(extent, *, context_basis, known_ids=(), protocol=1):
    """Pin the exact extent, context/caller contract and allowed external IDs.

    The caller supplies its own immutable hash of model, role, instructions,
    prior readings and other delivered context as context_basis. Verify against
    the current source and context again at decode time.
    """
    _require(isinstance(extent, SourceExtent) and isinstance(context_basis, str) and bool(context_basis),
             "source_compact_invalid_request")
    _require(not isinstance(known_ids, (str, bytes)), "source_compact_invalid_known_ids")
    ids = tuple(known_ids)
    _require(all(type(key) is str and 0 < len(key) <= 80 for key in ids) and len(ids) == len(set(ids)),
             "source_compact_invalid_known_ids")
    ids = tuple(sorted(ids))
    version, instructions, schema = _protocol_contract(protocol)
    body = {"schema": version, "source_id": extent.source_id, "source_digest": extent.source_digest,
            "start": extent.start, "end": extent.end, "context_basis": context_basis,
            "known_ids": ids, "cells": extent.cells()}
    key = sha256(canonical([instructions, schema, body]).encode("utf-8")).hexdigest()
    return SourceRequest(extent, context_basis, ids, key, canonical({**body, "key": key}), protocol)


def _unpack_reading(row, extent, protocol, *, recover_locators=False):
    reading = dict(zip(READING_KEYS, row[:-1]))
    seen = set()
    for index, value in row[-1]:
        _require(type(index) is int and index not in seen, "source_compact_duplicate_field")
        seen.add(index)
        name = OPTIONAL_KEYS[index]
        if name in ("attributes", "links"):
            keys = ATTRIBUTE_KEYS if name == "attributes" else LINK_KEYS
            value = [dict(zip(keys, entry)) for entry in value]
        reading[name] = value
    # Validate the semantic fields independently of evidence resolution. Invalid
    # content must not be accepted simply because its citation also failed.
    expanded = expand_reading(reading)
    content_from(expanded)
    quotes, spans, corrected, rejected = [], [], [], []
    for relation, locator in reading["evidence"]:
        try:
            first, last = extent.resolve(locator, protocol=protocol)
        except ContractError as error:
            if not recover_locators or str(error) not in ("source_compact_ambiguous_locator", "source_compact_invalid_locator"):
                raise
            # A globally unique, exact full quote determines its position
            # without choosing between occurrences or editing any characters.
            if isinstance(locator, list) and len(locator) == 2:
                try:
                    first, last = extent.resolve(locator[1], protocol=protocol)
                except ContractError:
                    rejected.append({"relation": relation, "locator": locator, "reason": str(error)})
                    continue
                corrected.append({"relation": relation, "locator": locator,
                                  "start": extent.start + first, "end": extent.start + last})
            else:
                rejected.append({"relation": relation, "locator": locator, "reason": str(error)})
                continue
        quote = extent.text[first:last]
        _require(len(quote) <= 2000, "source_compact_quote_limit")
        span = (extent.start + first, extent.start + last, relation)
        _require(span not in spans, "source_compact_duplicate_evidence")
        quotes.append({"quote": quote, "relation": relation})
        spans.append(span)
    expanded["evidence"] = quotes
    return expanded, tuple(spans), corrected, rejected


@dataclass(frozen=True)
class DecodedSource:
    output: dict
    spans: dict
    extent: SourceExtent
    syntax_recovery: dict | None = None
    locator_recovery: dict | None = None
    structure_recovery: dict | None = None

    def ordinary_grounding_input(self, extent):
        """Fail closed if the legacy quote matcher would add extra occurrences."""
        _require(extent == self.extent, "source_compact_stale_extent")
        for reading in self.output["readings"]:
            for citation, (first, last, relation) in zip(reading["evidence"], self.spans[reading["key"]], strict=True):
                _require(citation["relation"] == relation, "source_compact_span_mismatch")
                local = _unique_location(extent.text, citation["quote"])
                _require((first, last) == (extent.start + local, extent.start + local + len(citation["quote"])),
                         "source_compact_stale_extent")
        return canonical(self.output)


def decode_response(request, raw, *, current_extent, current_context_basis, current_known_ids=(), current_protocol=1,
                    recover_delimiters=False, recover_locators=False, recover_structure=False):
    """Strictly decode to the ordinary EXTRACT schema and exact absolute spans."""
    expected = prepare_request(current_extent, context_basis=current_context_basis, known_ids=current_known_ids,
                               protocol=current_protocol)
    _require(request == expected, "source_compact_stale_request")
    syntax_recovery = None
    try:
        value = _strict_json(raw)
    except ContractError as error:
        if not recover_delimiters or current_protocol != 2 or str(error) != "source_compact_invalid_json":
            raise
        value, syntax_recovery = repair_v2_reading_delimiters(raw)
    structure_recovery = None
    try:
        validate(_protocol_contract(current_protocol)[2], value)
    except ContractError:
        if not recover_structure or current_protocol != 2:
            raise
        value, structure_recovery = recover_v2_structured_options(value)
        structure_recovery.update(original_sha256=sha256(raw.encode("utf-8")).hexdigest(), original=raw)
    _require(value["key"] == request.key, "source_compact_wrong_request")
    output = {name: value[name] for name in ("unresolved", "coverage", "limits")}
    output["readings"] = []
    spans = {}
    keys, rejected, corrected, removed_links = set(), {}, {}, []
    all_readings = []
    for row in value["readings"]:
        reading, coordinates, corrections, failures = _unpack_reading(row, current_extent, current_protocol,
            recover_locators=recover_locators and current_protocol == 2)
        key = reading["key"]
        _require(key not in keys and key not in request.known_ids, "source_compact_duplicate_reading")
        keys.add(key)
        all_readings.append(reading)
        if corrections:
            corrected[key] = corrections
        if failures:
            # A reading can express several linked meanings. Do not retain its
            # claims merely because some of its evidence verified. Quarantine
            # the entire row, including the original locators and all content.
            rejected[key] = {"title": reading["title"], "locators": failures, "row": row}
            continue
        spans[key] = coordinates
        output["readings"].append(reading)
    allowed = keys | set(request.known_ids)
    _require(all(link["target"] in allowed for reading in all_readings for link in reading["links"]),
             "source_compact_unknown_link_target")
    if structure_recovery and structure_recovery["held_links"]:
        held_links = structure_recovery["held_links"]
        _require(all(item["link"]["target"] in allowed for item in held_links), "source_compact_unknown_link_target")
        output["coverage"] = "partial"
        by_key = {reading["key"]: reading for reading in output["readings"]}
        for item in held_links:
            if item["reading"] in by_key:
                reading = by_key[item["reading"]]
                reading["qualifiers"] = recovery_notice(reading["qualifiers"],
                    "A relationship with an unrecognized type is held for independent review; this reading's verified content is retained.",
                    READING_FIELDS["qualifiers"])
            link = item["link"]
            output["unresolved"] = recovery_notice(output["unresolved"],
                f"Relationship type '{link['relation']}' from {item['reading']} to {link['target']} remains unresolved; no substitute relation was assigned.",
                EXTRACT["properties"]["unresolved"])
        output["limits"] = recovery_notice(output["limits"],
            f"{len(held_links)} unrecognized relationship type(s) were held. All other verified relationships are retained.",
            EXTRACT["properties"]["limits"])
    if rejected:
        _require(bool(output["readings"]), "source_compact_unverified_readings")
        output["coverage"] = "partial"
        for reading in output["readings"]:
            retained = []
            removed = 0
            for link in reading["links"]:
                if link["target"] in rejected:
                    removed_links.append({"reading": reading["key"], "link": link})
                    removed += 1
                else:
                    retained.append(link)
            reading["links"] = retained
            if removed:
                reading["qualifiers"] = recovery_notice(reading["qualifiers"],
                    f"{removed} relationship(s) to readings with unresolved exact source evidence are held for recovery.",
                    READING_FIELDS["qualifiers"])
        notice = (f"Exact source evidence could not be located for {len(rejected)} reading(s); their claims and "
                  f"{len(removed_links)} link(s) to them remain unresolved. Retained readings have exact evidence.")
        output["limits"] = recovery_notice(output["limits"], notice, EXTRACT["properties"]["limits"])
        for key, item in rejected.items():
            output["unresolved"] = recovery_notice(output["unresolved"],
                f"Source evidence unresolved for {item['title']} ({key}); the reading is held for recovery.",
                EXTRACT["properties"]["unresolved"])
    validate(EXTRACT, output)
    locator_recovery = None
    if corrected or rejected:
        locator_recovery = {"corrected": corrected, "held": rejected, "removed_links": removed_links,
                            "original_sha256": sha256(raw.encode("utf-8")).hexdigest(), "original": raw}
    return DecodedSource(output, spans, current_extent, syntax_recovery, locator_recovery, structure_recovery)


def encode_response(request, output, spans):
    """Reversible encoder for already verified ordinary outputs (offline replay).

    Spans are absolute (start, end, relation), indexed by reading key in the
    exact evidence order. Never infer offsets from a prior model quote.
    """
    validate(EXTRACT, output)
    _require(len(spans) == len(output["readings"]), "source_compact_span_mismatch")
    encoded = {name: output[name] for name in ("unresolved", "coverage", "limits")}
    encoded["key"] = request.key
    encoded["readings"] = []
    extent = request.extent
    for original in output["readings"]:
        reading = compact_reading(expand_reading(original))
        coordinates = spans.get(reading["key"], ())
        _require(len(coordinates) == len(reading["evidence"]), "source_compact_span_mismatch")
        evidence = []
        for citation, (first, last, relation) in zip(reading["evidence"], coordinates, strict=True):
            _require(type(first) is int and type(last) is int and extent.start <= first < last <= extent.end
                     and citation["quote"] == extent.text[first - extent.start:last - extent.start]
                     and citation["relation"] == relation, "source_compact_span_mismatch")
            evidence.append([relation, extent.encode(first - extent.start, last - extent.start, protocol=request.protocol)])
        reading["evidence"] = evidence
        optional = []
        for index, name in enumerate(OPTIONAL_KEYS):
            if name in reading:
                value = reading[name]
                if name in ("attributes", "links"):
                    keys = ATTRIBUTE_KEYS if name == "attributes" else LINK_KEYS
                    value = [[entry[key] for key in keys] for entry in value]
                optional.append([index, value])
        encoded["readings"].append([*(reading[key] for key in READING_KEYS), optional])
    wire = canonical(encoded)
    decode_response(request, wire, current_extent=extent, current_context_basis=request.context_basis,
                    current_known_ids=request.known_ids, current_protocol=request.protocol)
    return wire
