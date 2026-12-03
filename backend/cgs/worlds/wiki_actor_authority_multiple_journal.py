"""Joint writer-valid metadata for identified untaught journal records."""
from copy import deepcopy
from itertools import permutations

from .wiki_actor_authority_journal import derive_taught_journal, MAX_JOURNAL_CASES
from .wiki_actor_authority_lineage import derive_initial_anchors
from .wiki_authority import AuthorityProfileExceeded
from .wiki_expressions import InvalidExpression
from .wiki_work_budget import charge_nodes


MULTIPLE_JOURNAL_PROFILE = "cgs.taught-multiple-journal.v1"


def derive_multiple_journal(records, lesson_evidence):
    lineage = derive_initial_anchors(records, lesson_evidence)
    unresolved = lineage["unresolved_corrections"]
    if not unresolved:
        return None
    corrected = {item["corrected"]: item for item in unresolved}
    correctors = {identity for item in unresolved for identity in item["corrections"]}
    families = {row["definition"]["family"] for row in records if row["id"] in correctors}
    if len(families) != 1:
        raise InvalidExpression("Retain one same-kind journal before combining missing records.")
    family = next(iter(families))
    rows = [row for row in records if row["definition"]["family"] == family]
    if any(row["definition"]["purpose"] != "instrument" or row["definition"].get("result_domain") != "waiver"
            or row["definition"]["expression"].get("operator") != "O14.waiver" for row in rows):
        raise InvalidExpression("This joint-order reader requires one waiver journal.")
    by_id, by_ordinal = {row["id"]: row for row in rows}, {row["revision"]: row for row in rows}
    if (len(by_id) != len(rows) or len(by_ordinal) != len(rows)
            or len({row["definition"]["entry"] for row in rows}) != 1
            or any(type(position) is not int or position < 1 for position in by_ordinal)):
        raise InvalidExpression("Retain distinct journal identities, positive ordinals and one original article.")
    last = max(by_ordinal)
    if last > 512:
        raise AuthorityProfileExceeded("The joint journal exceeds its 512-position profile.")
    holes = sorted(set(range(1, last + 1)) - set(by_ordinal))
    if len(unresolved) == 1 and len(holes) == 1 and holes[0] > 1:
        return derive_taught_journal(records, lesson_evidence)
    missing = ({row["supersedes"] for row in rows if row["supersedes"]} | set(corrected)
        | {identity for identity, anchor in lineage["initial_anchors"].items() if anchor["family"] == family}) - set(by_id)
    if len(missing) != len(holes):
        raise InvalidExpression("Identify every absent record; an unnamed journal body cannot be invented.")
    positions, occupied = {}, {}

    def assign(identity, ordinal):
        if (type(ordinal) is not int or ordinal < 1 or ordinal > last
                or identity in positions and positions[identity] != ordinal
                or ordinal in occupied and occupied[ordinal] != identity):
            raise InvalidExpression("The disclosed joint journal positions conflict.")
        positions[identity], occupied[ordinal] = ordinal, identity

    for row in rows:
        assign(row["id"], row["revision"])
        if row["supersedes"]:
            assign(row["supersedes"], row["revision"] - 1)
        elif row["revision"] != 1:
            raise InvalidExpression("Retain the disclosed immediate journal predecessor.")
    for identity, item in corrected.items():
        if item["ordinal"] is not None:
            assign(identity, item["ordinal"])
    for identity, anchor in lineage["initial_anchors"].items():
        if anchor["family"] == family:
            assign(identity, 1)
    unplaced = sorted(missing - set(positions))
    free = sorted(set(holes) - set(occupied))
    if len(unplaced) != len(free):
        raise InvalidExpression("Retain a distinct position for every identified missing record.")
    if len(unplaced) > 6:
        raise AuthorityProfileExceeded("The joint journal exceeds its bounded position-assignment profile.")
    cases = []

    def apply(state, identity, ordinal, version, kind, target):
        charge_nodes()
        if (version not in (1, 2, 3, 4) or state["format"] >= 3 and version < state["format"]
                or ordinal == 1 and version == 4
                or kind == "initial" and ordinal != 1
                or ordinal == 1 and kind not in ("initial", "legacy_revision")):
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
        if identity in missing:
            value["hypotheses"][identity] = {"format_version": version, "kind": kind, "corrects": target}
        return value

    for arrangement in permutations(unplaced):
        charge_nodes()
        identities = {ordinal: identity for identity, ordinal in positions.items()} | dict(zip(free, arrangement))
        if any(row["supersedes"] != (identities[row["revision"] - 1] if row["revision"] > 1 else None) for row in rows):
            continue
        states = [{"representatives": {}, "anchors": {}, "intents": {}, "paths": {}, "format": 0, "hypotheses": {}}]
        for ordinal in range(1, last + 1):
            next_states = []
            identity = identities[ordinal]
            for state in states:
                if identity in missing:
                    choices = [(version, "legacy_revision" if version < 3 else "initial" if ordinal == 1 else "amendment", None)
                        for version in (1, 2, 3, 4)]
                    if ordinal > 1:
                        choices.extend((version, "correction", target) for version in (3, 4)
                            for unused, target in sorted(state["representatives"].items()))
                else:
                    definition = by_id[identity]["definition"]
                    version = definition.get("format_version", 1)
                    intent = definition.get("revision_intent", {})
                    choices = [(version, "legacy_revision" if version < 3 else intent.get("kind"), intent.get("corrects"))]
                for version, kind, target in choices:
                    result = apply(state, identity, ordinal, version, kind, target)
                    if result is not None:
                        # Once replaced, a record cannot become a current target
                        # again. A disclosed future correction therefore rules
                        # out this prefix before irrelevant formats multiply it.
                        stale = False
                        for future in rows:
                            charge_nodes()
                            if future["revision"] <= ordinal:
                                continue
                            intent = future["definition"].get("revision_intent", {})
                            target = intent.get("corrects") if future["definition"].get("format_version") in (3, 4) and intent.get("kind") == "correction" else None
                            if target in result["anchors"] and result["representatives"].get(result["anchors"][target]) != target:
                                stale = True
                                break
                        if stale:
                            continue
                        next_states.append(result)
                        if len(next_states) > MAX_JOURNAL_CASES:
                            raise AuthorityProfileExceeded("The joint journal exceeds its 64-order-case profile.")
            states = next_states
            if not states:
                break
        for state in states:
            if any(identity not in by_id for identity in state["representatives"].values()):
                raise InvalidExpression("A governing body remains untaught; retain its compatible completion reader.")
            representatives = [{"id": identity, "logical_revision": anchor, "logical_intent": state["intents"][anchor],
                "correction_path": state["paths"][identity]} for anchor, identity in sorted(state["representatives"].items(), reverse=True)]
            cases.append({"hypothesis": {"positions": {identity: ordinal for ordinal, identity in sorted(identities.items()) if identity in missing},
                "records": state["hypotheses"]}, "order": {"family": family, "known_ids": sorted(by_id), "representatives": representatives}})
            if len(cases) > MAX_JOURNAL_CASES:
                raise AuthorityProfileExceeded("The joint journal exceeds its 64-order-case profile.")
    if not cases:
        raise InvalidExpression("The disclosed joint journal has no valid correction history.")
    return {"kind": "taught_multiple_journal_order", "version": 1, "profile": MULTIPLE_JOURNAL_PROFILE,
        "family": family, "holes": [{"id": identity, "ordinal": positions.get(identity), "intent": "unknown", "logical_anchor": "unknown"}
            for identity in sorted(missing)], "lesson_evidence": {identity: sorted(lesson_evidence[identity]) for identity in sorted(by_id)}, "cases": cases}
