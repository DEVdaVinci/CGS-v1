"""Explicit record corrections retain the priority of the corrected record."""


def logical_revisions(rows, *, initial_anchors=None, _taught_order=None):
    """Collapse only named corrections; legacy rows keep their old positions."""
    if _taught_order is not None:
        actual = {row["id"]: row for row in rows}
        if (sorted(actual) != _taught_order["known_ids"] or any(row["definition"]["family"] != _taught_order["family"]
                for row in rows) or any(item["id"] not in actual for item in _taught_order["representatives"])):
            raise ValueError("Use the actual taught bodies with their validated private journal order.")
        return [{**actual[item["id"]], **item} for item in _taught_order["representatives"]]
    ordered = sorted(rows, key=lambda row: row["revision"])
    by_id, anchors, representatives, paths, ordinals, intents = {}, {}, {}, {}, {}, {}
    for row in ordered:
        identity = row["id"]
        intent = row["definition"].get("revision_intent", {})
        if row["definition"].get("format_version") in (3, 4, 6) and intent.get("kind") == "correction":
            target = intent["corrects"]
            if target not in by_id:
                fact = (initial_anchors or {}).get(target, {})
                if (type(fact.get("ordinal")) is not int or fact["ordinal"] != 1
                        or fact.get("family") != row["definition"]["family"]
                        or fact.get("supporting_correction") != identity or row["revision"] <= 1):
                    raise ValueError("Capture the earlier same-family corrected record.")
                anchor, path = target, [target]
                ordinals[anchor], intents[anchor] = 1, None
            else:
                if by_id[target]["definition"]["family"] != row["definition"]["family"]:
                    raise ValueError("Capture the earlier same-family corrected record.")
                anchor, path = anchors[target], [target, *paths[target]]
            if anchor in representatives and representatives[anchor]["id"] != target:
                raise ValueError("Review the current corrected record before correcting it again.")
        else:
            anchor, path = identity, []
            ordinals[anchor], intents[anchor] = row["revision"], intent.get("kind")
        by_id[identity], anchors[identity], paths[identity] = row, anchor, path
        representatives[anchor] = row
    return [{**row, "logical_revision": ordinals[anchor], "logical_intent": intents[anchor], "correction_path": paths[row["id"]]}
        for anchor, row in sorted(representatives.items(), key=lambda item: ordinals[item[0]], reverse=True)]
