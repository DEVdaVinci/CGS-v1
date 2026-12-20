"""Select a conservative, reviewable scope for follow-up interpretation.

The original candidate inventory is kept as a base; this module never edits
it. A broadly affected or unidentifiable scope requires comprehensive mapping.
"""
import re
from hashlib import sha256

from .contracts import CONTENT, ContractError, canonical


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


def reading_basis(readings):
    """Locally fingerprint semantic fields and exact evidence of each reading.

    Reading region ordinals and reread planning hints can change on legitimate
    reuse. They are not interpreted content. Anchor order likewise has no
    bearing on the identity of the recorded exact locators.
    """
    result = {}
    for reading in readings:
        if reading["key"] in result:
            raise ContractError("duplicate_reading_basis_identity")
        fields = {field: {"present": field in reading, "value": reading.get(field)}
                  for field in CONTENT}
        fields["evidence"] = sorted(reading.get("evidence", []), key=canonical)
        result[reading["key"]] = {
            "fields": {field: sha256(canonical(value).encode("utf-8")).hexdigest()
                       for field, value in fields.items()},
            "link_targets": sorted({link["target"] for link in reading.get("links", [])}),
            "support_ids": sorted({anchor["support_id"] for anchor in reading.get("evidence", [])
                                   if anchor.get("support_id")}),
            "names": [reading.get("title", ""), reading.get("holder", "")],
        }
    return result


def _full(by_id, reason, affected=()):
    return {"mode": "full", "reason": reason, "reading_ids": list(by_id), "affected_targets": sorted(affected)}


def followup_scope(readings, baseline, *, challenged_ids=(), broad_region_ids=(), context_only=False, max_fraction=0.5):
    readings = list(readings)
    challenged_ids = set(challenged_ids)
    broad_region_ids = set(broad_region_ids)
    by_id = {reading["key"]: reading for reading in readings}
    if len(by_id) != len(readings):
        return _full(by_id, "duplicate_reading_basis_identity")
    baseline_ids = set((baseline or {}).get("reading_ids", []))
    base_records = (baseline or {}).get("records", [])
    records = {record["key"]: record for record in base_records}
    if (not baseline_ids or len(baseline_ids) != len((baseline or {}).get("reading_ids", []))
            or not baseline_ids <= by_id.keys() or (not records and not (baseline or {}).get("confirmations")) or
            len(records) != len(base_records) or
            any(not record.get("reading_ids") or not set(record["reading_ids"]) <= baseline_ids or
                not set(record.get("requires", [])) <= records.keys() for record in records.values())):
        return _full(by_id, "baseline_source_or_candidates_unavailable")

    if (not challenged_ids <= by_id.keys() or
            not broad_region_ids <= {row["source_region"] for row in readings}):
        return _full(by_id, "affected_evidence_scope_unavailable")

    # Source identity alone is insufficient when an earlier reading was
    # repaired or restored. Only a checkpoint that recorded its entire basis
    # can authorize byte-for-byte reuse after such a change.
    changed_fields = {}
    old_targets, old_support, old_names = set(), set(), set()
    if "reading_basis" in (baseline or {}):
        previous_basis = baseline["reading_basis"]
        current_basis = reading_basis(readings)
        if (not isinstance(previous_basis, dict) or set(previous_basis) != baseline_ids
                or any(not isinstance(previous_basis[key], dict)
                       or set(previous_basis[key]) != set(current_basis[key])
                       or not isinstance(previous_basis[key]["fields"], dict)
                       or set(previous_basis[key]["fields"]) != set(current_basis[key]["fields"])
                       or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                              for value in previous_basis[key]["fields"].values())
                       or any(not isinstance(previous_basis[key][field], list)
                              or any(not isinstance(value, str) for value in previous_basis[key][field])
                              for field in ("link_targets", "support_ids", "names"))
                       for key in baseline_ids)):
            return _full(by_id, "baseline_reading_basis_unavailable")
        changed_fields = {key: sorted(field for field in current_basis[key]["fields"]
                                      if current_basis[key]["fields"][field] != previous_basis[key]["fields"][field])
                          for key in by_id if key in baseline_ids and current_basis[key]["fields"] != previous_basis[key]["fields"]}
        for key in baseline_ids:
            prior, current = previous_basis[key], current_basis[key]
            fields = changed_fields.get(key, [])
            if (("links" not in fields and prior["link_targets"] != current["link_targets"])
                    or ("evidence" not in fields and prior["support_ids"] != current["support_ids"])
                    or (not {"title", "holder"} & set(fields) and prior["names"] != current["names"])):
                return _full(by_id, "baseline_reading_basis_unavailable")
        for key, fields in changed_fields.items():
            previous = previous_basis[key]
            if "links" in fields:
                old_targets.update(previous["link_targets"])
            if "evidence" in fields:
                old_support.update(previous["support_ids"])
            if {"title", "holder"} & set(fields):
                old_names.update(_name(value) for value in previous["names"] if value)
        challenged_ids.update(changed_fields)

    def with_basis_changes(scope):
        if changed_fields:
            scope["changed_reading_fields"] = changed_fields
        return scope

    new_ids = set(by_id) - baseline_ids
    if not new_ids and not challenged_ids and not broad_region_ids:
        return {"mode": "incremental", "reason": "unchanged_grounded_inventory", "reading_ids": [], "affected_targets": []}
    if context_only and not new_ids and not broad_region_ids and not changed_fields:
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
    scope.update(key for key, row in by_id.items() if key in old_targets
                 or any(anchor.get("support_id") in old_support for anchor in row.get("evidence", [])))

    # Seed possible identity matches from changed evidence. Names are relevance
    # cues, never proof of identity or permission to merge distinct occurrences.
    changed = [row for row in readings if row["key"] in scope]
    cue_titles = {_name(row.get("title", "")) for row in changed} | old_names | {_name(value) for value in old_targets}
    cue_text = "".join(_text(row) for row in changed)
    scope.update(key for key, row in by_id.items() if _matching_name(row, cue_titles, cue_text))
    record_aliases = {key: _identity_aliases(record) for key, record in records.items()}
    known_names = {_name(row.get("title", "")) for row in [*readings, *records.values()]} - {""}
    prior_aliases = set().union(*record_aliases.values(), baseline_ids)
    known_aliases = prior_aliases | by_id.keys()
    if any(target not in known_aliases and _name(target) not in known_names for target in old_targets):
        return with_basis_changes(_full(by_id, "affected_identity_scope_unavailable"))
    for row in changed:
        # A correction or qualification aimed at an unidentifiable earlier
        # referent cannot safely be limited to a guessed set of proposals.
        for link in row.get("links", []):
            if (link.get("relation") in _MEANING_LINKS and link["target"] not in known_aliases and
                    _name(link["target"]) not in known_names):
                return with_basis_changes(_full(by_id, "affected_identity_scope_unavailable"))
        if not any(anchor.get("support_id") for anchor in row.get("evidence", [])):
            return with_basis_changes(_full(by_id, "affected_evidence_scope_unavailable"))

    affected = {key for key, record in records.items() if _matching_name(record, cue_titles, cue_text)
                or record_aliases[key] & old_targets}
    if any(_name(row.get("title", "")) in _GENERIC_REFERENCES or not _name(row.get("title", "")) for row in changed):
        # An unnamed correction or generic unresolved fragment with no clear
        # prior identity needs the comprehensive context, even if few IDs changed.
        known_name = any(key in baseline_ids for key in scope) or bool(affected)
        known_link = any(link["target"] in prior_aliases for row in changed for link in row.get("links", []))
        old_support = {anchor.get("support_id") for key in baseline_ids for anchor in by_id[key].get("evidence", [])}
        known_support = any(anchor.get("support_id") in old_support for row in changed for anchor in row.get("evidence", []))
        if not (known_name or known_link or known_support):
            return with_basis_changes(_full(by_id, "affected_identity_scope_unavailable"))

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
        return with_basis_changes(_full(by_id, "affected_dependency_scope_is_broad", affected))
    return with_basis_changes({"mode": "incremental", "reason": "localized_new_or_challenged_evidence",
        "reading_ids": [key for key in by_id if key in scope], "affected_targets": sorted(affected)})
