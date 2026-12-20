"""Numeric measurements of one authoring provider attempt."""
import json
from time import monotonic


# Match CGS's request vocabulary. Never derive metric names from arbitrary
# input keys, which might contain private project information.
INPUT_COMPONENTS = frozenset({
    "original", "challenges", "source_manifest", "permitted_context",
    "intermediate_interpretation", "previous_feedback", "source_read_limits",
    "readings", "earlier_proposals", "session_index", "reading_links",
    "proposals", "reading_index", "evidence_table", "related_readings",
    "source_ids", "prior_open_questions",
})


def indexed_request_text(context):
    """Place the complete session directory before the batch-specific data."""
    index = json.dumps(context["session_index"], ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    remaining = {key: value for key, value in context.items() if key != "session_index"}
    suffix = json.dumps(remaining, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return '{"session_index":' + index + (',' + suffix[1:] if remaining else '}')


def request_metrics(instructions, input_text):
    """Return only integer sizes of the actual instruction and input strings.

    The authoring input is compact JSON. The known component sizes count
    the UTF-8 bytes of their serialized values, including nested structure.
    Other fields, field names, delimiters and whitespace occupy other bytes.
    Noncanonical or non-object input still receives an exact overall size.
    These are text bytes before transport encoding, not model token counts.
    """
    instruction_bytes = len(instructions.encode("utf-8"))
    input_bytes = len(input_text.encode("utf-8"))
    result = {"provider_attempts": 1, "instruction_bytes": instruction_bytes,
              "input_bytes": input_bytes, "request_text_bytes": instruction_bytes + input_bytes}
    component_sizes = {}
    try:
        parsed = json.loads(input_text)
    except (ValueError, RecursionError):
        parsed = None
    if isinstance(parsed, dict):
        # CGS builds the input with this same canonical JSON format. Only
        # attribute byte counts to component values if it exactly matches.
        try:
            canonical = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            if canonical == input_text or ("session_index" in parsed and indexed_request_text(parsed) == input_text):
                for component in sorted(INPUT_COMPONENTS & parsed.keys()):
                    serialized = json.dumps(parsed[component], ensure_ascii=False, separators=(",", ":"), sort_keys=True)
                    component_sizes[f"input_{component}_bytes"] = len(serialized.encode("utf-8"))
        except (ValueError, RecursionError):
            pass
    result.update(component_sizes)
    result["input_other_bytes"] = input_bytes - sum(component_sizes.values())
    return result


def elapsed_ms(start, end=None):
    """Elapsed monotonic milliseconds suitable for numeric usage accumulation."""
    return max(0, round(((monotonic() if end is None else end) - start) * 1000))
