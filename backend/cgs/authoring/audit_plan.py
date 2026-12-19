"""Select independent audit windows after the initial grounded extraction.

Only metadata and grounded reading signals determine the selection. An omitted
audit is not proof of coverage; retain the extraction's reported coverage and
the fact that no independent audit was selected for that window.
"""
from collections import defaultdict
from math import ceil
import re


_MEANING_RISKS = {"qualifies", "opposes", "supersedes", "alternative_to"}


def extraction_audit_reasons(result):
    """Return deterministic reasons to independently inventory a grounded window."""
    result = result or {}
    reasons = []
    if result.get("coverage") == "partial":
        reasons.append("partial_coverage")
    elif result.get("coverage") != "checked":
        reasons.append("unverified_coverage")
    readings = result.get("readings") or []
    if not readings:
        reasons.append("missing_reading_inventory")
        return reasons
    if len(readings) >= 200:
        reasons.append("dense_reading_inventory")
    if any(row.get("confidence") not in ("strong", "mixed") for row in readings):
        reasons.append("missing_or_weak_confidence")
    mixed = sum(row.get("confidence") == "mixed" for row in readings)
    if mixed >= ceil(len(readings) / 4):
        reasons.append("substantial_mixed_confidence")
    if any(not row.get("evidence") for row in readings):
        reasons.append("missing_grounded_support")
    if any(row.get("basis") in (None, "defeasible", "speculative", "unknown") for row in readings):
        reasons.append("uncertain_inference")
    if any(row.get("commitment") in ("disputed", "superseded") or
           any(link.get("relation") in _MEANING_RISKS for link in row.get("links", [])) for row in readings):
        reasons.append("meaning_changing_or_conflicting_readings")
    if any(attribute.get("polarity") == "denied" and
           (attribute.get("value") is False or attribute.get("value_kind") == "unknown" or
            (attribute.get("value_kind") == "decimal" and re.fullmatch(r"[+-]?(?:0+(?:\.0+)?|\.0+)", str(attribute.get("value")))))
           for row in readings for attribute in row.get("attributes", [])):
        reasons.append("ambiguous_attribute_polarity")
    return reasons


def plan_selective_audits(extractions, *, sample_fraction=0.20, minimum_per_source=1):
    """Return selected extract ordinals and reason codes, ordered by ordinal.

    Each extraction is the completed window's ordinal, source_id, start, end,
    and grounded result. Risky windows are mandatory. Within every source,
    distribute the additional sample through equal bands of the remaining
    non-risky windows. All selection depends on pinned extraction metadata.
    """
    if not 0 <= sample_fraction <= 1 or not isinstance(minimum_per_source, int) or minimum_per_source < 0:
        raise ValueError("invalid_selective_audit_sample")
    selected = {}
    healthy = defaultdict(list)
    seen = set()
    for extraction in extractions:
        ordinal = extraction["ordinal"]
        if ordinal in seen:
            raise ValueError("duplicate_selective_audit_ordinal")
        seen.add(ordinal)
        reasons = extraction_audit_reasons(extraction.get("result"))
        if reasons:
            selected[ordinal] = reasons
        else:
            healthy[extraction["source_id"]].append(extraction)
    for candidates in healthy.values():
        candidates.sort(key=lambda row: (row["start"], row["end"], row["ordinal"]))
        count = min(len(candidates), max(minimum_per_source, ceil(len(candidates) * sample_fraction)))
        for index in range(count):
            # Midpoint of a disjoint equal-size band; no random state or duplicate windows.
            position = (2 * index + 1) * len(candidates) // (2 * count)
            selected[candidates[position]["ordinal"]] = ["distributed_source_sample"]
    return [{"ordinal": ordinal, "reasons": selected[ordinal]} for ordinal in sorted(selected)]
