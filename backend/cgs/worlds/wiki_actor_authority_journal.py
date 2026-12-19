"""Possible writer-valid journal metadata, never invented instrument bodies."""
from copy import deepcopy

from .wiki_actor_authority_lineage import derive_initial_anchors
from .wiki_authority import AuthorityProfileExceeded
from .wiki_expressions import InvalidExpression
from .wiki_work_budget import charge_nodes


JOURNAL_PROFILE = "cgs.taught-noninitial-journal.v1"
MAX_JOURNAL_CASES = 64


def derive_taught_journal(records, lesson_evidence):
    lineage = derive_initial_anchors(records, lesson_evidence)
    unresolved = lineage["unresolved_corrections"]
    if not unresolved:
        return None
    if len(unresolved) != 1:
        raise InvalidExpression("These missing corrections require a compatible multiple-hole journal reader.")
    hole_id = unresolved[0]["corrected"]
    correctors = [row for row in records if row["id"] in unresolved[0]["corrections"]]
    families = {row["definition"]["family"] for row in correctors}
    if len(families) != 1:
        raise InvalidExpression("Retain the corrected record's one disclosed family.")
    family = next(iter(families))
    rows = [row for row in records if row["definition"]["family"] == family]
    if any(row["definition"]["purpose"] != "instrument" or row["definition"].get("result_domain") != "waiver"
            or row["definition"]["expression"].get("operator") != "O14.waiver" for row in rows):
        raise InvalidExpression("This unknown-order reader requires one waiver journal.")
    by_id = {row["id"]: row for row in rows}
    by_ordinal = {row["revision"]: row for row in rows}
    if len({row["definition"]["entry"] for row in rows}) != 1:
        raise InvalidExpression("Retain this journal's one original article identity.")
    if len(by_id) != len(rows) or len(by_ordinal) != len(rows) or hole_id in by_id:
        raise InvalidExpression("Use distinct disclosed journal identities and ordinals.")
    if any(type(ordinal) is not int or ordinal < 1 for ordinal in by_ordinal):
        raise InvalidExpression("Retain positive disclosed journal ordinals.")
    last = max(by_ordinal)
    if last > 512 or last - len(rows) != 1:
        raise InvalidExpression("This correction requires a compatible contiguous one-hole journal reader.")
    hole = next(ordinal for ordinal in range(1, last + 1) if ordinal not in by_ordinal)
    if hole <= 1 or hole == last or unresolved[0]["ordinal"] != hole:
        raise InvalidExpression("Establish the missing noninitial record's journal position.")
    identities = {ordinal: row["id"] for ordinal, row in by_ordinal.items()} | {hole: hole_id}
    for ordinal, row in by_ordinal.items():
        charge_nodes()
        if row["supersedes"] != (identities[ordinal - 1] if ordinal > 1 else None):
            raise InvalidExpression("The disclosed immediate predecessor contradicts this journal.")
    before = by_ordinal[hole - 1]["definition"].get("format_version", 1)
    after = by_ordinal[hole + 1]["definition"].get("format_version", 1)
    formats = [version for version in (1, 2, 3, 4) if (before < 3 or version >= before)
        and (version < 3 or after >= version)]
    states = [{"representatives": {}, "anchors": {}, "intents": {}, "paths": {}, "format": 0, "hypothesis": None}]

    def apply(state, identity, ordinal, version, kind, target):
        charge_nodes()
        if version not in (1, 2, 3, 4) or state["format"] >= 3 and version < state["format"]:
            return None
        if ordinal == 1 and version == 4:
            return None
        if kind == "initial" and ordinal != 1 or ordinal == 1 and kind not in ("initial", "legacy_revision"):
            return None
        value = deepcopy(state)
        if kind == "correction":
            anchor = value["anchors"].get(target)
            if anchor is None or value["representatives"].get(anchor) != target:
                return None
            path = [target, *value["paths"][target]]
        elif kind in ("initial", "amendment", "legacy_revision"):
            anchor, path = ordinal, []
            value["intents"][anchor] = None if kind == "legacy_revision" else kind
        else:
            return None
        value["representatives"][anchor] = identity
        value["anchors"][identity], value["paths"][identity], value["format"] = anchor, path, version
        if ordinal == hole:
            value["hypothesis"] = {"format_version": version, "kind": kind, "corrects": target}
        return value

    for ordinal in range(1, last + 1):
        next_states = []
        for state in states:
            if ordinal == hole:
                choices = [(version, "legacy_revision" if version < 3 else "amendment", None) for version in formats]
                choices.extend((version, "correction", target) for version in formats if version >= 3
                    for unused, target in sorted(state["representatives"].items()))
            else:
                definition = by_ordinal[ordinal]["definition"]
                version = definition.get("format_version", 1)
                intent = definition.get("revision_intent", {})
                choices = [(version, "legacy_revision" if version < 3 else intent.get("kind"), intent.get("corrects"))]
            for version, kind, target in choices:
                result = apply(state, identities[ordinal], ordinal, version, kind, target)
                if result is not None:
                    next_states.append(result)
                    if len(next_states) > MAX_JOURNAL_CASES:
                        raise AuthorityProfileExceeded("The taught journal exceeds its 64-order-case profile.")
        if not next_states:
            raise InvalidExpression("The disclosed journal has no valid correction history.")
        states = next_states
    cases = []
    for state in states:
        if any(identity not in by_id for identity in state["representatives"].values()):
            raise InvalidExpression("A governing body remains untaught; retain its compatible completion reader.")
        representatives = [{"id": identity, "logical_revision": anchor, "logical_intent": state["intents"][anchor],
            "correction_path": state["paths"][identity]} for anchor, identity in sorted(state["representatives"].items(), reverse=True)]
        cases.append({"hypothesis": state["hypothesis"], "order": {"family": family,
            "known_ids": sorted(by_id), "representatives": representatives}})
    return {"kind": "taught_journal_order", "version": 1, "profile": JOURNAL_PROFILE,
        "family": family, "hole": {"id": hole_id, "ordinal": hole, "intent": "unknown", "logical_anchor": "unknown"},
        "lesson_evidence": {identity: sorted(lesson_evidence[identity]) for identity in sorted(by_id)},
        "cases": cases}
