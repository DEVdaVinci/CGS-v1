"""Select a conservative, reviewable scope for follow-up interpretation.

The original candidate inventory is kept as a base; this module never edits
it. A broadly affected or unidentifiable scope requires comprehensive mapping.
"""
import re


_MEANING_LINKS = {"qualifies", "opposes", "supersedes", "alternative_to", "depends_on", "before", "after"}
_GENERIC_REFERENCES = {"it", "they", "he", "she", "this", "that", "someone", "something", "unknown", "unnamed", "unidentified",
                       "person", "character", "event", "scene", "thing", "note", "question", "relationship"}


def _name(value):
    words = re.findall(r"[^\W_]+", value.casefold())
    if len(words) > 1 and words[0] in ("the", "a", "an"):
        words = words[1:]
    return " ".join(words)


def _text(row):
    values = [row.get("title", ""), row.get("description", ""), row.get("holder", ""),
              *row.get("qualifiers", []), *row.get("alternatives", [])]
    values.extend(anchor.get("quote", "") for anchor in row.get("evidence", []))
    for attribute in row.get("attributes", []):
        values.extend((attribute.get("field", ""), str(attribute.get("value", "")), attribute.get("holder", ""),
                       attribute.get("qualifier", "")))
    for link in row.get("links", []):
        values.extend((link["target"], link.get("role", ""), link.get("qualifier", "")))
    return " " + " ".join(re.findall(r"[^\W_]+", " ".join(values).casefold())) + " "


def _identity_aliases(record):
    return {value for value in (record["key"], record.get("target"), record.get("canonical_ref")) if value}


def _matching_name(row, cue_titles, cue_text):
    title = _name(row.get("title", ""))
    return bool(title and (title in cue_titles or (title not in _GENERIC_REFERENCES and " " + title + " " in cue_text)))


def _full(by_id, reason, affected=()):
    return {"mode": "full", "reason": reason, "reading_ids": list(by_id), "affected_targets": sorted(affected)}


def followup_scope(readings, baseline, *, challenged_ids=(), broad_region_ids=(), context_only=False, max_fraction=0.5):
    readings = list(readings)
    challenged_ids = set(challenged_ids)
    broad_region_ids = set(broad_region_ids)
    by_id = {reading["key"]: reading for reading in readings}
    baseline_ids = set((baseline or {}).get("reading_ids", []))
    base_records = (baseline or {}).get("records", [])
    records = {record["key"]: record for record in base_records}
    if (not baseline_ids or not baseline_ids <= by_id.keys() or (not records and not (baseline or {}).get("confirmations")) or
            len(records) != len(base_records) or
            any(not record.get("reading_ids") or not set(record["reading_ids"]) <= baseline_ids or
                not set(record.get("requires", [])) <= records.keys() for record in records.values())):
        return _full(by_id, "baseline_source_or_candidates_unavailable")

    if (not challenged_ids <= by_id.keys() or
            not broad_region_ids <= {row["source_region"] for row in readings}):
        return _full(by_id, "affected_evidence_scope_unavailable")

    new_ids = set(by_id) - baseline_ids
    if not new_ids and not challenged_ids and not broad_region_ids:
        return {"mode": "incremental", "reason": "unchanged_grounded_inventory", "reading_ids": [], "affected_targets": []}
    if context_only and not new_ids and not broad_region_ids:
        # Comparing omitted detail in an unchanged grounded inventory is not
        # itself a change to every connected fact. Keep other candidates intact;
        # requested/undertaken changes are still fenced and globally reconciled.
        affected = {key for key, record in records.items() if set(record["reading_ids"]) & challenged_ids}
        if len(challenged_ids) == len(by_id) or len(challenged_ids) > max(2, len(by_id) * max_fraction):
            return _full(by_id, "requested_context_scope_is_broad", affected)
        return {"mode": "incremental", "reason": "targeted_existing_context",
                "reading_ids": [key for key in by_id if key in challenged_ids], "affected_targets": sorted(affected)}
    scope = new_ids | challenged_ids
    scope.update(row["key"] for row in readings if row["source_region"] in broad_region_ids)

    # Seed possible identity matches from changed evidence. Names are relevance
    # cues, never proof of identity or permission to merge distinct occurrences.
    changed = [row for row in readings if row["key"] in scope]
    cue_titles = {_name(row.get("title", "")) for row in changed}
    cue_text = "".join(_text(row) for row in changed)
    scope.update(key for key, row in by_id.items() if _matching_name(row, cue_titles, cue_text))
    record_aliases = {key: _identity_aliases(record) for key, record in records.items()}
    known_names = {_name(row.get("title", "")) for row in [*readings, *records.values()]} - {""}
    prior_aliases = set().union(*record_aliases.values(), baseline_ids)
    known_aliases = prior_aliases | by_id.keys()
    for row in changed:
        # A correction or qualification aimed at an unidentifiable earlier
        # referent cannot safely be limited to a guessed set of proposals.
        for link in row.get("links", []):
            if (link.get("relation") in _MEANING_LINKS and link["target"] not in known_aliases and
                    _name(link["target"]) not in known_names):
                return _full(by_id, "affected_identity_scope_unavailable")
        if not any(anchor.get("support_id") for anchor in row.get("evidence", [])):
            return _full(by_id, "affected_evidence_scope_unavailable")

    affected = {key for key, record in records.items() if _matching_name(record, cue_titles, cue_text)}
    if any(_name(row.get("title", "")) in _GENERIC_REFERENCES or not _name(row.get("title", "")) for row in changed):
        # An unnamed correction or generic unresolved fragment with no clear
        # prior identity needs the comprehensive context, even if few IDs changed.
        known_name = any(key in baseline_ids for key in scope) or bool(affected)
        known_link = any(link["target"] in prior_aliases for row in changed for link in row.get("links", []))
        old_support = {anchor.get("support_id") for key in baseline_ids for anchor in by_id[key].get("evidence", [])}
        known_support = any(anchor.get("support_id") in old_support for row in changed for anchor in row.get("evidence", []))
        if not (known_name or known_link or known_support):
            return _full(by_id, "affected_identity_scope_unavailable")

    while True:
        previous = len(scope), len(affected)
        # Follow exact origins and explicit reading links to a fixed point, also
        # including incoming links. Newly discovered support can expose other records.
        support = {anchor["support_id"] for key in scope for anchor in by_id[key]["evidence"] if anchor.get("support_id")}
        related = {link["target"] for key in scope for link in by_id[key].get("links", [])}
        related_names = {_name(target) for target in related if target not in known_aliases}
        scope.update(key for key, row in by_id.items() if key in related or _name(row.get("title", "")) in related_names or
                     any(link["target"] in scope for link in row.get("links", [])) or
                     any(anchor.get("support_id") in support for anchor in row.get("evidence", [])))
        affected.update(key for key, record in records.items() if set(record["reading_ids"]) & scope)
        affected.update(key for key, record in records.items() if record_aliases[key] & related or
                        _name(record.get("title", "")) in related_names)
        groups = {records[key]["group"] for key in affected if records[key].get("group")}
        aliases = set().union(*(record_aliases[key] for key in affected))
        required = {target for key in affected for target in records[key].get("requires", [])}
        meaning_targets = {link["target"] for key in affected for link in records[key].get("links", [])
                           if link.get("relation") in _MEANING_LINKS}
        # Propagate through joint groups, required proposals in both directions,
        # dependents and explicitly meaning-changing links. Other outbound
        # referenced identities remain available as context without remapping.
        affected.update(key for key, record in records.items() if record.get("group") in groups or key in required or
                        set(record.get("requires", [])) & affected or record_aliases[key] & (aliases | meaning_targets) or
                        any(link["target"] in aliases for link in record.get("links", [])))
        scope.update(reading for key in affected for reading in records[key]["reading_ids"] if reading in by_id)
        if previous == (len(scope), len(affected)):
            break
    # Two precisely scoped readings can remain local even in a tiny fixture;
    # remapping every reading provides no incremental advantage.
    if len(scope) == len(by_id) or len(scope) > max(2, len(by_id) * max_fraction):
        return _full(by_id, "affected_dependency_scope_is_broad", affected)
    return {"mode": "incremental", "reason": "localized_new_or_challenged_evidence", "reading_ids": [key for key in by_id if key in scope],
            "affected_targets": sorted(affected)}
