"""Describe saved author corrections without including previous field values."""

from collections import Counter
import json


def _attributes(payload):
    groups = {}
    for item in payload.get("attributes", []):
        groups.setdefault(item["field"].casefold(), []).append(item)
    return groups


def _attribute_signature(items):
    # A label can have multiple claims. Compare the full multiset rather than
    # allowing the last claim to hide changes to an earlier claim of that label.
    return Counter(json.dumps(item, sort_keys=True) for item in items)


def _label(items):
    return min(item["field"] for item in items)


def reviewed_field_changes(revisions):
    """Return keys and attribute labels corrected in an ordered record history.

    Pass a single selected record's revisions in ascending revision order.
    Saved proposals are compared with the model's original proposal, while
    manual corrections and reversals are compared with the preceding save.
    Ordinary acceptance of model output adds no correction metadata. Previously
    corrected labels remain tracked; their classification reflects the latest
    saved state, including an approved reintroduction of a removed label.
    """
    fields = set()
    labels = {}
    previous = None
    latest_attributes = {}
    missing = object()
    for revision in revisions:
        payload = revision.payload
        latest_attributes = _attributes(payload)
        baseline = None
        if revision.proposal is not None and revision.receipt.operation == "save_selection":
            baseline = revision.proposal.original
        elif revision.receipt.operation == "edit_record":
            baseline = previous
        if baseline is not None:
            fields.update(
                field for field in baseline.keys() | payload.keys()
                if field != "attributes" and baseline.get(field, missing) != payload.get(field, missing)
            )
            before_attributes = _attributes(baseline)
            for key in before_attributes.keys() | latest_attributes.keys():
                before = before_attributes.get(key, [])
                after = latest_attributes.get(key, [])
                if _attribute_signature(before) != _attribute_signature(after):
                    labels[key] = _label(after or before)
        # Keep the most recent spelling of each tracked label, even if its
        # latest appearance came from an approved proposal without an edit.
        for key in labels.keys() & latest_attributes.keys():
            labels[key] = _label(latest_attributes[key])
        previous = payload

    result = {}
    if fields:
        result["fields"] = sorted(fields)
    removed = sorted(label for key, label in labels.items() if key not in latest_attributes)
    if removed:
        result["removed_attributes"] = removed
    changed = sorted(label for key, label in labels.items() if key in latest_attributes)
    if changed:
        result["changed_attributes"] = changed
    return result
