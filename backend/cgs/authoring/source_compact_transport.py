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
    canonical, content_from, validate,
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


def _unpack_reading(row, extent, protocol):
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
    quotes = []
    spans = []
    for relation, locator in reading["evidence"]:
        first, last = extent.resolve(locator, protocol=protocol)
        quote = extent.text[first:last]
        _require(len(quote) <= 2000, "source_compact_quote_limit")
        span = (extent.start + first, extent.start + last, relation)
        _require(span not in spans, "source_compact_duplicate_evidence")
        quotes.append({"quote": quote, "relation": relation})
        spans.append(span)
    reading["evidence"] = quotes
    expanded = expand_reading(reading)
    content_from(expanded)
    return expanded, tuple(spans)


@dataclass(frozen=True)
class DecodedSource:
    output: dict
    spans: dict
    extent: SourceExtent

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


def decode_response(request, raw, *, current_extent, current_context_basis, current_known_ids=(), current_protocol=1):
    """Strictly decode to the ordinary EXTRACT schema and exact absolute spans."""
    expected = prepare_request(current_extent, context_basis=current_context_basis, known_ids=current_known_ids,
                               protocol=current_protocol)
    _require(request == expected, "source_compact_stale_request")
    value = _strict_json(raw)
    validate(_protocol_contract(current_protocol)[2], value)
    _require(value["key"] == request.key, "source_compact_wrong_request")
    output = {name: value[name] for name in ("unresolved", "coverage", "limits")}
    output["readings"] = []
    spans = {}
    for row in value["readings"]:
        reading, coordinates = _unpack_reading(row, current_extent, current_protocol)
        key = reading["key"]
        _require(key not in spans and key not in request.known_ids, "source_compact_duplicate_reading")
        spans[key] = coordinates
        output["readings"].append(reading)
    allowed = set(spans) | set(request.known_ids)
    _require(all(link["target"] in allowed for reading in output["readings"] for link in reading["links"]),
             "source_compact_unknown_link_target")
    validate(EXTRACT, output)
    return DecodedSource(output, spans, current_extent)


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
