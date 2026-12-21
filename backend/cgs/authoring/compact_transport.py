"""Optional lossless model-facing transport experiments.

The ordinary schemas and persisted authoring representations remain authoritative.
These codecs are standalone, so callers can measure and validate an alternative
representation before selecting it for a model request.
"""
from collections import Counter
from copy import deepcopy
from functools import lru_cache
import json
import re

from .compact_output import _CONTENT_DEFAULTS, _RECORD_DEFAULTS
from .contracts import ContractError, FEEDBACK_V4, validate, validate_feedback_actions
from .metrics import indexed_request_text


PROMPT_SCHEMA_INSTRUCTIONS = "Resolve every standard JSON Schema $ref against the local $defs before producing the exact required response.\n"
SUPPORT_TUPLE_INSTRUCTIONS = """An augmentation that only adds grounded support to an existing candidate may be
[target, reading_ids, reason, evidence_ids]. The target must be an exact earlier P handle.
CGS restores its existing kind and empty links/prerequisites. Omit the fourth cell only when
every exact anchor of the selected readings is intended. Preserve a specific reason. Use the
ordinary augmentation object whenever there are any new description, attribute, qualification,
classification, alternative, link or prerequisite fields. This does not authorize a revision.
"""
FEEDBACK_TUPLE_INSTRUCTIONS = """Feedback rows are [route,trigger,reading_ids,resolution,action]. Keep every value and
exact reading handle. For source_reread alone, append reread_reading_ids,reread_question,reread_reason
as three more cells. CGS restores requires_recheck=true for source_reread and false otherwise,
plus empty reread fields and reread_reason=none for other actions. Retain every genuine uncertainty.
"""
DIRECT_REVIEW_COLUMNS = ("category", "reason", "subtype", "relation", "qualifier", "limits", "unresolved",
                         "source_id", "range", "candidate_ids", "reading_ids", "evidence_ids")
DIRECT_REVIEW_INSTRUCTIONS = ("Direct review issues use a table: each row follows the supplied columns exactly. "
    "Keep every issue in scope, including uncertain source ranges, limits, unresolved meanings and typed links. "
    "The current candidates use the same P handles as proposals; an older unaliased key may identify a retained "
    "finding whose candidate was superseded. Preserve that unresolved finding without inventing a current endpoint.\n")


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _schema_children(schema):
    """Yield only positions that are schemas under Draft 2020-12."""
    for keyword in ("properties", "patternProperties", "dependentSchemas", "$defs"):
        for name, child in schema.get(keyword, {}).items():
            if isinstance(child, dict):
                yield (keyword, name), child
    for keyword in ("allOf", "anyOf", "oneOf", "prefixItems"):
        for index, child in enumerate(schema.get(keyword, ())):
            if isinstance(child, dict):
                yield (keyword, index), child
    for keyword in ("items", "additionalProperties", "unevaluatedProperties", "propertyNames", "contains",
                    "unevaluatedItems", "not", "if", "then", "else", "contentSchema"):
        child = schema.get(keyword)
        if isinstance(child, dict):
            yield (keyword,), child


def _replace_schema_children(schema, replace):
    result = deepcopy(schema)
    for path, child in _schema_children(schema):
        if len(path) == 1:
            result[path[0]] = replace(child)
        else:
            result[path[0]][path[1]] = replace(child)
    return result


def compact_prompt_schema(schema):
    """Factor repeated, identical schema nodes into standard local definitions.

    The supplied authoring schemas are closed, inline schemas with no existing
    identifiers or references. Reject reference-bearing input rather than risk
    moving a node to a different reference scope. Each substitution is an exact
    subtree, and only byte-saving definitions are retained.
    """
    original = json.loads(_canonical(schema))
    counts = Counter()
    nodes = {}
    excluded = {"$id", "$anchor", "$dynamicAnchor", "$ref", "$dynamicRef", "$defs", "definitions"}

    def count(node, *, root=False):
        if excluded.intersection(node):
            raise ValueError("reference_bearing_prompt_schema")
        if not root:
            key = _canonical(node)
            counts[key] += 1
            nodes[key] = node
        for _, child in _schema_children(node):
            count(child)

    count(original, root=True)
    candidates = sorted((key for key, count in counts.items() if count > 1),
                        key=lambda key: (-(counts[key] - 1) * len(key), key))

    def render(definitions):
        def compact(node, root_definition=None):
            key = _canonical(node)
            if key in definitions and key != root_definition:
                return {"$ref": "#/$defs/" + definitions[key]}
            return _replace_schema_children(node, compact)

        result = compact(original)
        if definitions:
            result["$defs"] = {name: compact(nodes[key], root_definition=key) for key, name in definitions.items()}
        return result

    def size(value):
        return len(_canonical(value).encode("utf-8"))

    definitions = {}
    best = original
    best_size = size(best)
    for key in candidates:
        proposed = {**definitions, key: f"d{len(definitions) + 1}"}
        rendered = render(proposed)
        rendered_size = size(rendered)
        if rendered_size < best_size:
            best, best_size, definitions = rendered, rendered_size, proposed
    if expand_prompt_schema(best) != original:
        raise ValueError("prompt_schema_roundtrip_mismatch")
    return best


def expand_prompt_schema(schema):
    """Expand only this transport's local definitions; verify the original JSON tree."""
    normalized = json.loads(_canonical(schema))
    definitions = normalized.pop("$defs", {})
    if not isinstance(definitions, dict):
        raise ValueError("invalid_prompt_schema_definitions")

    def expand(node, visiting=frozenset()):
        if "$ref" in node:
            ref = node["$ref"]
            if set(node) != {"$ref"} or not isinstance(ref, str) or not ref.startswith("#/$defs/"):
                raise ValueError("invalid_prompt_schema_reference")
            name = ref.removeprefix("#/$defs/")
            if name not in definitions or name in visiting:
                raise ValueError("invalid_prompt_schema_reference")
            return expand(definitions[name], visiting | {name})
        if "$defs" in node:
            raise ValueError("invalid_prompt_schema_definitions")
        return _replace_schema_children(node, lambda child: expand(child, visiting))

    return expand(normalized)


# A stored row can omit an ordinary default only when the decoder can restore
# its exact presence. Revision and augmentation fields never acquire defaults.


ROW_ALIASES = {
    "key": "id", "kind": "k", "title": "title", "description": "desc", "commitment": "commit", "holder": "holder",
    "basis": "basis", "confidence": "conf", "qualifiers": "qual", "classifications": "classes", "attributes": "attrs",
    "time": "time", "links": "links", "alternatives": "alts", "reason": "why", "evidence": "ev", "evidence_ids": "ei",
    "reading_ids": "ri", "operation": "op", "target": "target", "group": "group", "requires": "req", "canonical_ref": "canon",
    "reading_stage": "stage", "source_region": "region", "legacy_polarity": "legacy", "prior_recheck": "reread", "changes": "changes",
}
_ALIAS_FIELDS = {alias: field for field, alias in ROW_ALIASES.items()}
_TIME_FIELDS = ("domain", "description", "lower", "upper", "exact")
_LINK_FIELDS = ("relation", "target", "role", "qualifier")
_ATTRIBUTE_FIELDS = ("field", "value_kind", "value", "unit", "polarity", "commitment", "qualifier", "holder", "time")
_QUOTE_FIELDS = ("quote", "relation")
_TIME_TAIL = ("unknown", "", None, None, None)
_LINK_TAIL = ("", "")
_ATTRIBUTE_TAIL = ("", "", [])


TRANSPORT_ROW_INSTRUCTIONS = """Compact reading and proposal rows use these field aliases:
id=key, k=kind, desc=description, commit=commitment, conf=confidence,
qual=qualifiers, classes=classifications, attrs=attributes, alts=alternatives,
why=reason, ev=evidence, ei=evidence_ids, ri=reading_ids, op=operation,
req=requires, canon=canonical_ref, stage=reading_stage, region=source_region,
legacy=legacy_polarity, reread=prior_recheck. Other field names are unchanged.
For reading and record rows, omitted optional fields mean the ordinary documented empty or
unknown defaults. An optional _missing list records fields that were absent in a stored row;
_extra contains unchanged extension fields if present. Neither is needed for ordinary output.
Reconciliation proposals use the same compact record rows; their _extra contains the
existing abbreviation indicators and support origins.
Links are [relation,target,role,qualifier]; trailing role and qualifier default to empty strings.
Time is [domain,description,lower,upper,exact]; trailing defaults are unknown, empty string,
null, null, null respectively. An empty time tuple is fully unknown.
Attributes are [field,value_kind,value,unit,polarity,commitment,qualifier,holder,time]; the first
six positions are mandatory. Trailing qualifier and holder default to empty strings, and
trailing time defaults to the fully unknown time. Preserve false, zero strings, null, bounds,
qualifiers, roles and every independent claim. Quote tuples are [exact_quote,relation]; local
E handles remain strings. For augmentations and revision changes, an absent field is absent;
include explicit empty arrays, empty strings or unknown time when those are the intended changes.
The positional representation is transport only: all meaning and references are expanded and
checked under the ordinary content and grounding contracts.
"""


def _pack_tuple(value, fields, tail_defaults=()):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ValueError("invalid_transport_tuple_fields")
    cells = [deepcopy(value[field]) for field in fields]
    for default in reversed(tail_defaults):
        if cells[-1] != default:
            break
        cells.pop()
    return cells


def _unpack_tuple(value, fields, tail_defaults=()):
    if not isinstance(value, list) or not len(fields) - len(tail_defaults) <= len(value) <= len(fields):
        raise ValueError("invalid_transport_tuple_length")
    missing = len(fields) - len(value)
    cells = [*deepcopy(value), *(deepcopy(tail_defaults[-missing:]) if missing else ())]
    return dict(zip(fields, cells))


def _pack_attributes(values):
    return [_pack_tuple({**attribute, "time": _pack_tuple(attribute["time"], _TIME_FIELDS, _TIME_TAIL)},
                        _ATTRIBUTE_FIELDS, _ATTRIBUTE_TAIL) for attribute in values]


def _unpack_attributes(values):
    attributes = [_unpack_tuple(attribute, _ATTRIBUTE_FIELDS, _ATTRIBUTE_TAIL) for attribute in values]
    for attribute in attributes:
        attribute["time"] = _unpack_tuple(attribute["time"], _TIME_FIELDS, _TIME_TAIL)
    return attributes


def _pack_field(field, value):
    if field == "links":
        return [_pack_tuple(link, _LINK_FIELDS, _LINK_TAIL) for link in value]
    if field == "time":
        return _pack_tuple(value, _TIME_FIELDS, _TIME_TAIL)
    if field == "attributes":
        return _pack_attributes(value)
    if field == "evidence":
        return [_pack_tuple(anchor, _QUOTE_FIELDS) if isinstance(anchor, dict) and set(anchor) == set(_QUOTE_FIELDS)
                else deepcopy(anchor) for anchor in value]
    if field == "changes":
        return _pack_row(value, {})
    return deepcopy(value)


def _unpack_field(field, value):
    if field == "links":
        return [_unpack_tuple(link, _LINK_FIELDS, _LINK_TAIL) for link in value]
    if field == "time":
        return _unpack_tuple(value, _TIME_FIELDS, _TIME_TAIL)
    if field == "attributes":
        return _unpack_attributes(value)
    if field == "evidence":
        return [_unpack_tuple(anchor, _QUOTE_FIELDS) if isinstance(anchor, list) else deepcopy(anchor) for anchor in value]
    if field == "changes":
        return _unpack_row(value, {})
    return deepcopy(value)


def _pack_row(row, defaults):
    if not isinstance(row, dict):
        raise ValueError("invalid_transport_row")
    result = {}
    extra = {}
    missing = [ROW_ALIASES[field] for field in defaults if field not in row]
    for field, value in row.items():
        if field not in ROW_ALIASES:
            extra[field] = deepcopy(value)
        elif field not in defaults or value != defaults[field]:
            result[ROW_ALIASES[field]] = _pack_field(field, value)
    if missing:
        result["_missing"] = missing
    if extra:
        result["_extra"] = extra
    return result


def _unpack_row(row, defaults):
    if not isinstance(row, dict):
        raise ValueError("invalid_transport_row")
    missing = row.get("_missing", [])
    if (not isinstance(missing, list) or any(not isinstance(alias, str) for alias in missing) or
            len(set(missing)) != len(missing) or set(missing) - {ROW_ALIASES[field] for field in defaults}):
        raise ValueError("invalid_transport_missing_fields")
    result = {field: deepcopy(value) for field, value in defaults.items() if ROW_ALIASES[field] not in missing}
    for alias, value in row.items():
        if alias in ("_missing", "_extra"):
            continue
        if alias not in _ALIAS_FIELDS or alias in missing:
            raise ValueError("invalid_transport_field")
        field = _ALIAS_FIELDS[alias]
        result[field] = _unpack_field(field, value)
    extra = row.get("_extra", {})
    if not isinstance(extra, dict) or set(extra) & ROW_ALIASES.keys():
        raise ValueError("invalid_transport_extra_fields")
    result.update(deepcopy(extra))
    return result


def pack_reading(row):
    return _pack_row(row, _CONTENT_DEFAULTS)


def unpack_reading(row):
    return _unpack_row(row, _CONTENT_DEFAULTS)


def pack_record(row):
    return _pack_row(row, _RECORD_DEFAULTS)


def unpack_record(row):
    return _unpack_row(row, _RECORD_DEFAULTS)


def pack_augmentation(row):
    return _pack_row(row, {})


def unpack_augmentation(row):
    return _unpack_row(row, {})


def pack_revision(row):
    return _pack_row(row, {})


def unpack_revision(row):
    return _unpack_row(row, {})


_PACKERS = {"readings": pack_reading, "records": pack_record, "augmentations": pack_augmentation,
            "revisions": pack_revision, "confirmations": pack_augmentation}
_UNPACKERS = {"readings": unpack_reading, "records": unpack_record, "augmentations": unpack_augmentation,
              "revisions": unpack_revision, "confirmations": unpack_augmentation}


_SUPPORT_ONLY_FIELDS = {"target", "kind", "reading_ids", "reason", "evidence_ids", "links", "requires"}


def _pack_support(row, kinds):
    if (set(row) == _SUPPORT_ONLY_FIELDS and not row["links"] and not row["requires"] and
            kinds.get(row["target"]) == row["kind"]):
        return [row["target"], deepcopy(row["reading_ids"]), row["reason"], deepcopy(row["evidence_ids"])]
    return pack_augmentation(row)


def _unpack_support(row, kinds):
    if not isinstance(row, list):
        return unpack_augmentation(row)
    if (len(row) not in (3, 4) or not isinstance(row[0], str) or row[0] not in kinds or
            not isinstance(row[1], list) or not isinstance(row[2], str) or
            (len(row) == 4 and not isinstance(row[3], list))):
        raise ValueError("invalid_support_augmentation_tuple")
    return {"target": row[0], "kind": kinds[row[0]], "reading_ids": deepcopy(row[1]), "reason": row[2],
            "evidence_ids": deepcopy(row[3]) if len(row) == 4 else [], "links": [], "requires": []}


_FEEDBACK_CELLS = ("route", "trigger", "reading_ids", "resolution", "action")
_FEEDBACK_REREAD_CELLS = ("reread_reading_ids", "reread_question", "reread_reason")


def _validate_feedback_tuple_row(row):
    try:
        validate(FEEDBACK_V4, row)
        # Check the action and exact subset semantics. The caller still checks
        # every reference against the actual authorized reading inventory.
        validate_feedback_actions([row], row["reading_ids"])
    except ContractError:
        raise ValueError("invalid_feedback_tuple") from None


def _pack_feedback(row):
    _validate_feedback_tuple_row(row)
    fields = (*_FEEDBACK_CELLS, *_FEEDBACK_REREAD_CELLS) if row["action"] == "source_reread" else _FEEDBACK_CELLS
    return [deepcopy(row[field]) for field in fields]


def _unpack_feedback(row):
    if not isinstance(row, list) or len(row) not in (5, 8) or (row[4] == "source_reread") != (len(row) == 8):
        raise ValueError("invalid_feedback_tuple")
    reread = row[4] == "source_reread"
    expanded = {"requires_recheck": reread, "reread_reading_ids": [], "reread_question": "", "reread_reason": "none"}
    expanded.update(zip((*_FEEDBACK_CELLS, *_FEEDBACK_REREAD_CELLS), deepcopy(row)))
    _validate_feedback_tuple_row(expanded)
    return expanded


def pack_output(value, *, support_kinds=None, feedback_tuples=False):
    result = {}
    for key, rows in value.items():
        if key == "feedback" and feedback_tuples:
            if not isinstance(rows, list):
                raise ValueError("invalid_feedback_tuple")
            result[key] = [_pack_feedback(row) for row in rows]
        elif key == "augmentations" and support_kinds is not None:
            result[key] = [_pack_support(row, support_kinds) for row in rows]
        elif key in _PACKERS:
            result[key] = [_PACKERS[key](row) for row in rows]
        else:
            result[key] = deepcopy(rows)
    return result


def unpack_output(value, *, support_kinds=None, feedback_tuples=False):
    result = {}
    for key, rows in value.items():
        if key == "feedback" and feedback_tuples:
            if not isinstance(rows, list):
                raise ValueError("invalid_feedback_tuple")
            result[key] = [_unpack_feedback(row) for row in rows]
        elif key == "augmentations" and support_kinds is not None:
            result[key] = [_unpack_support(row, support_kinds) for row in rows]
        elif key in _UNPACKERS:
            result[key] = [_UNPACKERS[key](row) for row in rows]
        else:
            result[key] = deepcopy(rows)
    return result


GLOBAL_INDEX_INSTRUCTIONS = """The global reading index may include codebooks. A numeric value in a coded
kind, commitment or holder column is the exact zero-based index in that named codebook.
In links(relation,target), a numeric relation is the zero-based relation codebook index;
a numeric target N means exact reading handle RN. A string target stays verbatim.
In support_ids a numeric N means exact support handle SN. A string support handle stays
verbatim. The key and title columns remain exact strings. Every original typed link,
support origin, reading identity and other index value remains represented. Resolve the
codebook before deciding meaning; output the ordinary exact R/E handles, not their numeric portions.
"""


def _handle_number(value, prefix):
    if not isinstance(value, str):
        raise ValueError("invalid_transport_handle")
    if re.fullmatch(prefix + r"[1-9][0-9]*", value):
        return int(value[1:])
    return value


def _restore_handle(value, prefix):
    if type(value) is int and value > 0:
        return prefix + str(value)
    if not isinstance(value, str):
        raise ValueError("invalid_transport_handle")
    return value


def _decode_index_value(value, codebook):
    if type(value) is not int or not 0 <= value < len(codebook):
        raise ValueError("invalid_transport_codebook_value")
    return codebook[value]


def pack_global_index(index, *, encode_handles=True):
    """Compress repeated labels and handles without hiding any global rows or links."""
    if "codebooks" in index:
        raise ValueError("global_index_already_encoded")
    result = deepcopy(index)
    columns = {name: position for position, name in enumerate(result["columns"])}
    rows = result["rows"]
    codebooks = {}
    for name in ("kind", "commitment", "holder"):
        if name not in columns:
            continue
        position = columns[name]
        values = [row[position] for row in rows]
        if any(not isinstance(value, str) for value in values):
            raise ValueError("invalid_transport_index_label")
        codebook = sorted(set(values))
        codes = {value: code for code, value in enumerate(codebook)}
        encoded = [codes[value] for value in values]
        if len(_canonical(encoded)) + len(_canonical({name: codebook})) < len(_canonical(values)):
            codebooks[name] = codebook
            for row, code in zip(rows, encoded):
                row[position] = code
    if "links(relation,target)" in columns:
        position = columns["links(relation,target)"]
        relations = [relation for row in rows for relation, _ in row[position]]
        if any(not isinstance(value, str) for value in relations):
            raise ValueError("invalid_transport_link_relation")
        codebook = sorted(set(relations))
        codes = {value: code for code, value in enumerate(codebook)}
        if len(_canonical([codes[value] for value in relations])) + len(_canonical({"relation": codebook})) < len(_canonical(relations)):
            codebooks["relation"] = codebook
        for row in rows:
            row[position] = [[codes[relation] if "relation" in codebooks else relation, _handle_number(target, "R") if encode_handles else target]
                             for relation, target in row[position]]
    if encode_handles and "support_ids" in columns:
        position = columns["support_ids"]
        for row in rows:
            row[position] = [_handle_number(value, "S") for value in row[position]]
    if codebooks:
        result["codebooks"] = codebooks
    return result


def unpack_global_index(index):
    result = deepcopy(index)
    codebooks = result.pop("codebooks", {})
    if not isinstance(codebooks, dict) or set(codebooks) - {"kind", "commitment", "holder", "relation"}:
        raise ValueError("invalid_transport_codebooks")
    for entries in codebooks.values():
        if not isinstance(entries, list) or any(not isinstance(value, str) for value in entries) or len(set(entries)) != len(entries):
            raise ValueError("invalid_transport_codebook")
    columns = {name: position for position, name in enumerate(result["columns"])}
    for name in ("kind", "commitment", "holder"):
        if name in codebooks:
            position = columns[name]
            for row in result["rows"]:
                row[position] = _decode_index_value(row[position], codebooks[name])
    if "links(relation,target)" in columns:
        position = columns["links(relation,target)"]
        for row in result["rows"]:
            row[position] = [[_decode_index_value(relation, codebooks["relation"]) if "relation" in codebooks else relation,
                              _restore_handle(target, "R")] for relation, target in row[position]]
    if "support_ids" in columns:
        position = columns["support_ids"]
        for row in result["rows"]:
            row[position] = [_restore_handle(value, "S") for value in row[position]]
    return result


def pack_partition_context(context):
    """Pack known detailed and indexed context components; copy all others unchanged."""
    result = deepcopy(context)
    for key in ("readings", "related_readings"):
        if key in result:
            result[key] = [pack_reading(row) for row in result[key]]
    for key in ("session_index", "reading_index"):
        if key in result:
            result[key] = pack_global_index(result[key])
    if "earlier_proposals" in result:
        earlier = result["earlier_proposals"]
        earlier["index"] = pack_global_index(earlier["index"], encode_handles=False)
        earlier["details"] = [pack_record(row) for row in earlier["details"]]
    if "proposals" in result:
        result["proposals"] = [pack_record(row) for row in result["proposals"]]
    if "direct_review" in result:
        review = result["direct_review"]
        issues = review["issues"]
        if any(set(row) != set(DIRECT_REVIEW_COLUMNS) for row in issues):
            raise ValueError("invalid_direct_review_transport")
        review["issues"] = {"columns": list(DIRECT_REVIEW_COLUMNS),
                            "rows": [[row[key] for key in DIRECT_REVIEW_COLUMNS] for row in issues]}
    return result


def unpack_partition_context(context):
    result = deepcopy(context)
    for key in ("readings", "related_readings"):
        if key in result:
            result[key] = [unpack_reading(row) for row in result[key]]
    for key in ("session_index", "reading_index"):
        if key in result:
            result[key] = unpack_global_index(result[key])
    if "earlier_proposals" in result:
        earlier = result["earlier_proposals"]
        earlier["index"] = unpack_global_index(earlier["index"])
        earlier["details"] = [unpack_record(row) for row in earlier["details"]]
    if "proposals" in result:
        result["proposals"] = [unpack_record(row) for row in result["proposals"]]
    if "direct_review" in result:
        review = result["direct_review"]
        table = review["issues"]
        if table["columns"] != list(DIRECT_REVIEW_COLUMNS):
            raise ValueError("invalid_direct_review_transport")
        review["issues"] = [dict(zip(DIRECT_REVIEW_COLUMNS, row, strict=True)) for row in table["rows"]]
    return result


def _positional_schema(schema, fields, required_count, *, nested_time=False):
    properties = schema["properties"]
    if set(properties) != set(fields) or set(schema["required"]) != set(fields) or schema["additionalProperties"] is not False:
        raise ValueError("unsupported_transport_tuple_schema")
    items = [deepcopy(properties[field]) for field in fields]
    if nested_time:
        items[-1] = _positional_schema(items[-1], _TIME_FIELDS, 0)
    return {"type": "array", "prefixItems": items, "items": False, "minItems": required_count, "maxItems": len(fields)}


def _transport_field_schema(field, schema):
    if field == "time":
        return _positional_schema(schema, _TIME_FIELDS, 0)
    if field == "links":
        return {**deepcopy(schema), "items": _positional_schema(schema["items"], _LINK_FIELDS, 2)}
    if field == "attributes":
        return {**deepcopy(schema), "items": _positional_schema(schema["items"], _ATTRIBUTE_FIELDS, 6, nested_time=True)}
    if field == "evidence":
        return {**deepcopy(schema), "items": _positional_schema(schema["items"], _QUOTE_FIELDS, 2)}
    if field == "changes":
        return _transport_row_schema(schema, {})
    return deepcopy(schema)


def _alias_conditions(schema):
    """Rename top-level record conditions (e.g. update target required)."""
    result = deepcopy(schema)
    if "properties" in result:
        result["properties"] = {ROW_ALIASES[field]: value for field, value in result["properties"].items()}
    if "required" in result:
        result["required"] = [ROW_ALIASES[field] for field in result["required"]]
    for key in ("if", "then", "else", "not"):
        if key in result:
            result[key] = _alias_conditions(result[key])
    for key in ("allOf", "anyOf", "oneOf"):
        if key in result:
            result[key] = [_alias_conditions(child) for child in result[key]]
    return result


def _transport_row_schema(schema, defaults):
    result = deepcopy(schema)
    fields = result["properties"]
    required = result["required"]
    if not set(fields) <= ROW_ALIASES.keys() or result.get("additionalProperties") is not False:
        raise ValueError("unsupported_transport_row_schema")
    result["properties"] = {ROW_ALIASES[field]: _transport_field_schema(field, value) for field, value in fields.items()}
    result["required"] = [ROW_ALIASES[field] for field in required]
    optional_defaults = [ROW_ALIASES[field] for field in defaults if field in fields and field not in required]
    if optional_defaults:
        result["properties"]["_missing"] = {"type": "array", "items": {"enum": optional_defaults},
                                            "uniqueItems": True, "maxItems": len(optional_defaults)}
    for key in ("allOf", "anyOf", "oneOf"):
        if key in result:
            result[key] = [_alias_conditions(child) for child in result[key]]
    return result


def _feedback_tuple_schema(schema):
    if schema != FEEDBACK_V4:
        raise ValueError("feedback_tuples_require_v4_feedback")
    fields = schema["properties"]
    ordinary = [deepcopy(fields[key]) for key in _FEEDBACK_CELLS]
    reread = [*deepcopy(ordinary), *(deepcopy(fields[key]) for key in _FEEDBACK_REREAD_CELLS)]
    ordinary[4]["enum"] = [action for action in ordinary[4]["enum"] if action != "source_reread"]
    reread[4]["enum"] = ["source_reread"]
    reread[5]["minItems"] = 1
    reread[6]["minLength"] = 1
    reread[7]["enum"] = [reason for reason in reread[7]["enum"] if reason != "none"]
    return {"oneOf": [{"type": "array", "prefixItems": cells, "items": False, "minItems": len(cells),
                       "maxItems": len(cells)} for cells in (ordinary, reread)]}


def transport_output_schema(schema, *, support_tuples=False, feedback_tuples=False):
    """Derive a closed generation schema for the alternative output rows.

    Decode with unpack_output, then use the existing compact/original authoring
    validators. In particular the decoder enforces exact omission semantics and
    rejects contradictory _missing references before ordinary validation.
    """
    result = json.loads(_canonical(schema))
    for key in _PACKERS.keys() & result["properties"].keys():
        defaults = _CONTENT_DEFAULTS if key == "readings" else _RECORD_DEFAULTS if key == "records" else {}
        result["properties"][key]["items"] = _transport_row_schema(result["properties"][key]["items"], defaults)
    if support_tuples:
        augment = result["properties"].get("augmentations")
        if augment is None:
            raise ValueError("support_tuples_require_augmentations")
        fields = schema["properties"]["augmentations"]["items"]["properties"]
        positional = {"type": "array", "prefixItems": [deepcopy(fields[key]) for key in
            ("target", "reading_ids", "reason", "evidence_ids")], "items": False, "minItems": 3, "maxItems": 4}
        augment["items"] = {"oneOf": [augment["items"], positional]}
    if feedback_tuples:
        feedback = result["properties"].get("feedback")
        if feedback is None:
            raise ValueError("feedback_tuples_require_v4_feedback")
        feedback["items"] = _feedback_tuple_schema(feedback["items"])
    return result


@lru_cache(maxsize=16)
def _cached_prompt_schema(schema_text, packed, support_tuples=False, feedback_tuples=False):
    schema = json.loads(schema_text)
    if packed:
        schema = transport_output_schema(schema, support_tuples=support_tuples, feedback_tuples=feedback_tuples)
    return _canonical(compact_prompt_schema(schema))


def mapping_request(instructions, schema, context, mode, *, index_first=False, support_tuples=False, feedback_tuples=False):
    """Select an explicitly pinned transport without changing grounding semantics."""
    if support_tuples and mode != "packed":
        raise ValueError("support_tuples_require_packed_transport")
    if feedback_tuples and mode != "packed":
        raise ValueError("feedback_tuples_require_packed_transport")
    if mode == "standard":
        return instructions + _canonical(schema), _canonical(context)
    if mode not in ("schema", "packed"):
        raise ValueError("invalid_mapping_transport")
    packed = mode == "packed"
    if packed:
        context = pack_partition_context(context)
        instructions += TRANSPORT_ROW_INSTRUCTIONS + GLOBAL_INDEX_INSTRUCTIONS
        if support_tuples:
            instructions += SUPPORT_TUPLE_INSTRUCTIONS
        if feedback_tuples:
            instructions += FEEDBACK_TUPLE_INSTRUCTIONS
        if "direct_review" in context:
            instructions += DIRECT_REVIEW_INSTRUCTIONS
    schema_text = _cached_prompt_schema(_canonical(schema), packed, support_tuples, feedback_tuples)
    data = indexed_request_text(context) if packed and index_first else _canonical(context)
    return instructions + PROMPT_SCHEMA_INSTRUCTIONS + schema_text, data
