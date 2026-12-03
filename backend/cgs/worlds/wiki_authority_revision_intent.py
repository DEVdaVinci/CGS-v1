"""Explicit record corrections retain the priority of the corrected record."""


def logical_revisions(rows):
    """Collapse only named corrections; legacy rows keep their old positions."""
    ordered = sorted(rows, key=lambda row: row["revision"])
    by_id, anchors, representatives, paths = {}, {}, {}, {}
    for row in ordered:
        identity = row["id"]
        intent = row["definition"].get("revision_intent", {})
        if row["definition"].get("format_version") in (3, 4) and intent.get("kind") == "correction":
            target = intent["corrects"]
            if target not in by_id or by_id[target]["definition"]["family"] != row["definition"]["family"]:
                raise ValueError("Capture the earlier same-family corrected record.")
            anchor = anchors[target]
            if representatives[anchor]["id"] != target:
                raise ValueError("Review the current corrected record before correcting it again.")
            path = [target, *paths[target]]
        else:
            anchor, path = identity, []
        by_id[identity], anchors[identity], paths[identity] = row, anchor, path
        representatives[anchor] = row
    return [{**row, "logical_revision": by_id[anchor]["revision"], "logical_intent": by_id[anchor]["definition"].get("revision_intent", {}).get("kind"), "correction_path": paths[row["id"]]}
        for anchor, row in sorted(representatives.items(), key=lambda item: by_id[item[0]]["revision"], reverse=True)]
