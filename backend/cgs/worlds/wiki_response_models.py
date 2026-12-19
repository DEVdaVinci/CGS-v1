"""Compare model predictions for one receiver without combining their writes."""
from copy import deepcopy
from decimal import Decimal

from .wiki_responses import metadata, reference


POLICIES = ("prefer_baseline", "prefer_detailed", "require_agreement")


def model_pairs(candidates, applicable, profiles):
    """Require an exact pair at this tick, including receiver compatibility."""
    result = {}
    eligible = {row.pk for row in applicable}
    for detailed in candidates:
        if detailed.definition.get("format_version") != 7:
            continue
        output = profiles[str(detailed.pk)]["output"]
        baseline = reference(detailed.definition, "baseline", "response")
        peers = [row for row in candidates if profiles[str(row.pk)]["output"] == output]
        matches = [row for row in peers if str(row.family.entry_id) == baseline and row.definition.get("format_version") != 7]
        policy = metadata(detailed.definition, "reconciliation", "text")["value"]
        if (len(peers) != 2 or len(matches) != 1 or policy not in POLICIES
                or not all(row.pk in eligible for row in peers)):
            result[output] = None
        else:
            result[output] = (str(matches[0].pk), str(detailed.pk), policy)
    return result


def reconcile(pieces, pair):
    """Keep raw calculations immutable in continuation caches and on replay."""
    predictions = deepcopy(pieces)
    if pair is None or len(predictions) != 2:
        for piece in predictions:
            row = piece["row"]
            row.update(state="conflict", reason="The selected response models need one compatible baseline and one detailed prediction.")
            row.pop("proposal", None)
            piece["operation"] = None
        return predictions
    baseline, detailed, policy = pair
    rows = {piece["row"]["response_revision"]: piece["row"] for piece in predictions}
    low, high = rows[baseline], rows[detailed]
    complete = all(row["state"] == "ready" for row in rows.values())
    agree = complete and Decimal(low["delta"]["decimal"]) == Decimal(high["delta"]["decimal"])
    selected = baseline if policy == "prefer_baseline" else detailed
    if not complete or policy == "require_agreement" and not agree:
        selected = None
    for piece in predictions:
        row = piece["row"]
        revision = row["response_revision"]
        row["model"] = {"role": "baseline" if revision == baseline else "detailed", "policy": policy,
            "baseline_revision": baseline, "detailed_revision": detailed, "selected_revision": selected,
            "agreement": agree if complete else None}
        if revision == selected:
            continue
        row.pop("proposal", None)
        piece["operation"] = None
        if row["state"] != "ready":
            continue
        if selected:
            row.update(state="comparison", reason="Comparison only. This prediction adds no second change.")
        elif complete:
            row.update(state="conflict", reason="The two predictions differ and the policy requires agreement.")
        else:
            row.update(state="unresolved", reason="The other model needs compatible inputs before selection.")
    return predictions
