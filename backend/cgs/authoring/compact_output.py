"""Lossless omission of inapplicable top-level fields in model output.

The model-facing schema is smaller in required fields only. Callers validate
the compact response before expansion and validate the expanded content with
the ordinary grounding contracts. Grounding, attributes and nested field
schemas are unchanged; all persisted records keep the ordinary representation.
"""
from copy import deepcopy


COMPACT_OUTPUT_INSTRUCTIONS = """For each reading or proposed record, include the required identity, kind, title,
description, commitment and exact grounding references. Include every applicable
or known optional field; do not omit a known value or meaningful qualifier to
save space. Omit holder or reason only when empty; qualifiers, classifications,
attributes, links and alternatives only when empty; basis or confidence only
when unknown; and time only when its entire description and numeric bounds
are unknown. For a proposed record include operation and at least one exact
reading handle; include target for updates, and group, requires and canonical_ref
whenever applicable. An omitted evidence_ids selects the ordinary grounding rule
that inherits all evidence of the cited reading handles. Include evidence_ids
when a narrower supported subset is intended. For source reading include at
least one exact original quotation. Preserve all known attribute values including
false, decimal zero, polarity, time, holder, unit and commitment. Omitted fields
receive only the documented empty or unknown defaults; explicit null is allowed
only where the field's original schema permits it. All supplied nested fields
must satisfy their complete original schema. Do not omit fields on an explicit
revision when omission would mean leaving that field unchanged."""


_CONTENT_DEFAULTS = {
    "holder": "",
    "basis": "unknown",
    "confidence": "unknown",
    "qualifiers": [],
    "classifications": [],
    "attributes": [],
    "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None},
    "links": [],
    "alternatives": [],
    "reason": "",
}
_RECORD_DEFAULTS = {
    **_CONTENT_DEFAULTS,
    "evidence_ids": [],
    "target": "",
    "group": "",
    "requires": [],
    "canonical_ref": "",
}


def compact_content_schema(properties, required_extra=()):
    """Derive a closed compact reading or synthesis record schema.

    Only fields possessing explicit defaults can be optional. Unknown additional
    properties stay required unless the caller supplies a specific separate
    schema. Reading/synthesis grounding references must be nonempty.
    """
    fields = deepcopy(properties)
    extra = set(required_extra)
    if extra - fields.keys():
        raise ValueError("unknown_required_compact_field")
    defaults = _RECORD_DEFAULTS if "operation" in fields else _CONTENT_DEFAULTS
    required = [key for key in fields if key not in defaults or key in extra]
    for key in ("evidence", "reading_ids"):
        if key in fields:
            fields[key]["minItems"] = max(1, fields[key].get("minItems", 0))
    schema = {"type": "object", "properties": fields, "required": required, "additionalProperties": False}
    if "operation" in fields and "target" in fields:
        # An empty target is inapplicable for create. An update needs an exact
        # existing target before expansion and the normal grounding checks.
        schema["allOf"] = [{
            "if": {"properties": {"operation": {"const": "update"}}, "required": ["operation"]},
            "then": {"properties": {"target": {"minLength": 1}}, "required": ["target"]},
        }]
    return schema


def _expand(row, defaults):
    # Work on independent nested structures. An already supplied value (including
    # null, zero and empty containers) must never be replaced by a default.
    result = deepcopy(defaults)
    result.update(deepcopy(row))
    return result


def expand_reading(row):
    """Expand a validated compact reading to the normal grounding input."""
    return _expand(row, _CONTENT_DEFAULTS)


def expand_record(row):
    """Expand a validated compact synthesis record to the normal input."""
    return _expand(row, _RECORD_DEFAULTS)


def _omit_defaults(row, defaults):
    return {key: deepcopy(value) for key, value in row.items()
            if key not in defaults or value != defaults[key]}


def compact_reading(row):
    """Omit only default-valued reading fields for lossless comparison."""
    return _omit_defaults(row, _CONTENT_DEFAULTS)


def compact_record(row):
    """Omit only default-valued synthesis fields for lossless comparison."""
    return _omit_defaults(row, _RECORD_DEFAULTS)
