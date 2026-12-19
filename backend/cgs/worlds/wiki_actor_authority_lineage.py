"""Derive journal positions from taught references, without inventing bodies."""
from copy import deepcopy

from .wiki_expressions import InvalidExpression
from .wiki_work_budget import charge_nodes


LINEAGE_PROFILE = "cgs.taught-initial-correction-lineage.v1"


def _validate_kernel(authority):
    from .wiki_authority_profiles import AUTHORITY_SELECTION_PROFILE
    if (authority.get("kind"), authority.get("version"), authority.get("profile")) != (
            "canonical_authority_question_snapshot", 6, AUTHORITY_SELECTION_PROFILE):
        raise InvalidExpression("Retain this derived-lineage kernel reader.")


def derive_initial_anchors(records, lesson_evidence):
    rows = {row["id"]: row for row in records if row["definition"]["purpose"] == "instrument"}
    positions, occupied, corrections = {}, {}, {}

    def assign(identity, family, ordinal, evidence):
        if type(ordinal) is not int or ordinal < 1:
            raise InvalidExpression("Retain the disclosed positive journal ordinal.")
        previous = positions.get(identity)
        other = occupied.setdefault(family, {}).get(ordinal)
        if previous and previous[:2] != (family, ordinal) or other and other != identity:
            raise InvalidExpression("The taught journal references conflict.")
        positions[identity] = (family, ordinal, set(evidence) | (previous[2] if previous else set()))
        occupied[family][ordinal] = identity

    for identity, row in sorted(rows.items()):
        charge_nodes()
        family, ordinal = row["definition"]["family"], row["revision"]
        evidence = lesson_evidence[identity]
        assign(identity, family, ordinal, evidence)
        predecessor = row["supersedes"]
        if (ordinal == 1) != (predecessor is None):
            raise InvalidExpression("The taught immediate predecessor conflicts with its ordinal.")
        if predecessor:
            assign(predecessor, family, ordinal - 1, evidence)
        intent = row["definition"].get("revision_intent", {})
        if row["definition"].get("format_version") in (3, 4) and intent.get("kind") == "correction":
            target = intent["corrects"]
            corrections.setdefault(target, []).append((identity, family, ordinal - 1, set(evidence)))

    # An ordinal interval minus disclosed occupied positions can be solved
    # without enumerating a potentially large, mostly untaught journal.
    changed = True
    while changed:
        changed = False
        for target, sources in sorted(corrections.items()):
            charge_nodes()
            families = {source[1] for source in sources}
            if len(families) != 1:
                raise InvalidExpression("A taught correction must retain its family.")
            family, upper = sources[0][1], min(source[2] for source in sources)
            evidence = set().union(*(source[3] for source in sources))
            known = positions.get(target)
            if known:
                if known[0] != family or known[1] > upper:
                    raise InvalidExpression("A correction must name an earlier same-family record.")
                continue
            excluded = {ordinal: identity for ordinal, identity in occupied[family].items() if ordinal <= upper}
            count = upper - len(excluded)
            if count < 1:
                raise InvalidExpression("No earlier journal position remains for the corrected record.")
            if count == 1:
                candidate = 1
                while candidate in excluded:
                    candidate += 1
                for identity in excluded.values():
                    evidence.update(positions[identity][2])
                assign(target, family, candidate, evidence)
                changed = True

    initial, unresolved = {}, []
    for target, sources in sorted(corrections.items()):
        if target in rows:
            continue
        position = positions.get(target)
        if position and position[1] == 1:
            initial[target] = {"family": position[0], "ordinal": 1,
                "supporting_correction": sources[0][0], "evidence": sorted(position[2] | set().union(*(source[3] for source in sources)))}
        else:
            unresolved.append({"corrected": target, "corrections": sorted(source[0] for source in sources),
                "ordinal": position[1] if position else None})
    return {"kind": "actor_derived_lineage", "version": 1, "profile": LINEAGE_PROFILE,
        "lesson_evidence": {identity: sorted(lesson_evidence[identity]) for identity in sorted(rows)},
        "initial_anchors": initial, "unresolved_corrections": unresolved}


def capture_derived_authority(authority, lineage):
    _validate_kernel(authority)
    return {"kind": "actor_derived_authority_snapshot", "version": 1, "profile": LINEAGE_PROFILE,
        "authority": deepcopy(authority), "lineage": deepcopy(lineage)}


def replay_derived_authority(snapshot, *, audit=None, progress=None):
    from .wiki_authority import replay_authority_question
    if (snapshot.get("kind"), snapshot.get("version"), snapshot.get("profile")) != (
            "actor_derived_authority_snapshot", 1, LINEAGE_PROFILE):
        raise InvalidExpression("Retain this actor's derived-lineage reader.")
    lineage = snapshot["lineage"]
    _validate_kernel(snapshot["authority"])
    if derive_initial_anchors(snapshot["authority"]["revisions"], lineage["lesson_evidence"]) != lineage:
        raise InvalidExpression("Retain the exact derived journal evidence.")
    return replay_authority_question(snapshot["authority"], audit=audit, progress=progress,
        _initial_anchors=lineage["initial_anchors"])
