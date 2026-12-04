"""Joint writer-valid metadata for identified untaught journal records."""
from copy import deepcopy
from itertools import permutations

from .wiki_actor_authority_journal import derive_taught_journal, MAX_JOURNAL_CASES
from .wiki_actor_authority_lineage import derive_initial_anchors
from .wiki_authority import AuthorityProfileExceeded
from .wiki_expressions import InvalidExpression
from .wiki_work_budget import charge_nodes


MULTIPLE_JOURNAL_PROFILE = "cgs.taught-multiple-journal.v1"
TYPED_JOURNAL_PROFILE = "cgs.taught-typed-journal.v1"
OPAQUE_ISSUING_JOURNAL_PROFILE = "cgs.taught-opaque-issuing-journal.v1"


def derive_multiple_journal(records, lesson_evidence):
    return derive_typed_journal(records, lesson_evidence, _legacy=True)


def derive_typed_journal(records, lesson_evidence, *, _legacy=False, _issuing_family=None, _opaque_family=None,
        _allow_positions=False, _modifier=False):
    if _opaque_family is not None and (_legacy or _issuing_family is not None):
        raise InvalidExpression("Choose one compatible opaque journal reader.")
    opaque_family = _opaque_family if _opaque_family is not None else _issuing_family
    lineage = derive_initial_anchors(records, lesson_evidence)
    unresolved = lineage["unresolved_corrections"]
    if not unresolved and opaque_family is None:
        return None
    corrected = {item["corrected"]: item for item in unresolved}
    correctors = {identity for item in unresolved for identity in item["corrections"]}
    families = {opaque_family} if opaque_family is not None else {
        row["definition"]["family"] for row in records if row["id"] in correctors}
    if len(families) != 1:
        raise InvalidExpression("Retain one same-kind journal before combining missing records.")
    family = next(iter(families))
    rows = [row for row in records if row["definition"]["family"] == family]
    if _legacy:
        if any(row["definition"]["purpose"] != "instrument" or row["definition"].get("result_domain") != "waiver"
                or row["definition"]["expression"].get("operator") != "O14.waiver" for row in rows):
            raise InvalidExpression("This joint-order reader requires one waiver journal.")
        maximum_format = 4
    else:
        from .wiki_authority_definitions import MODIFIER_PERMISSIONS
        domains = {row["definition"].get("result_domain") for row in rows}
        if len(domains) != 1 or any(row["definition"]["purpose"] != "instrument" for row in rows):
            raise InvalidExpression("Keep this family's one declared legal-effect kind.")
        domain = next(iter(domains))
        if _issuing_family is not None and domain != "issuing_authority":
            raise InvalidExpression("Only an identified issuing journal may retain opaque governing records.")
        if _opaque_family is not None and domain != "waiver" and not (_modifier and domain in ("replacement", "priority")):
            raise InvalidExpression("This net-effect reader requires one typed waiver journal.")
        operators = {operator for operator in MODIFIER_PERMISSIONS if operator.split(".")[1] == domain}
        if domain == "issuing_authority":
            operators = {"O14.root", "O14.delegation"}
        if not operators or any(row["definition"]["expression"].get("operator") not in operators for row in rows):
            raise InvalidExpression("Retain this legal-effect family's existing typed authority reader.")
        maximum_format = 4 if domain != "issuing_authority" else 3
    # Format 2 belongs to use/mechanism definitions. Older captured profiles
    # retain their legacy enumeration; new typed authority histories do not.
    allowed_formats = tuple(range(1, maximum_format + 1)) if _legacy else tuple(
        version for version in (1, 3, 4) if version <= maximum_format)
    by_id, by_ordinal = {row["id"]: row for row in rows}, {row["revision"]: row for row in rows}
    if (len(by_id) != len(rows) or len(by_ordinal) != len(rows)
            or len({row["definition"]["entry"] for row in rows}) != 1
            or any(type(position) is not int or position < 1 for position in by_ordinal)):
        raise InvalidExpression("Retain distinct journal identities, positive ordinals and one original article.")
    last = max(by_ordinal)
    if last > 512:
        raise AuthorityProfileExceeded("The joint journal exceeds its 512-position profile.")
    holes = sorted(set(range(1, last + 1)) - set(by_ordinal))
    if _legacy and len(unresolved) == 1 and len(holes) == 1 and holes[0] > 1:
        return derive_taught_journal(records, lesson_evidence)
    missing = ({row["supersedes"] for row in rows if row["supersedes"]} | set(corrected)
        | {identity for identity, anchor in lineage["initial_anchors"].items() if anchor["family"] == family}) - set(by_id)
    unnamed = len(holes) - len(missing)
    if unnamed < 0 or unnamed and not (_allow_positions and opaque_family is not None):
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
    if len(unplaced) + unnamed != len(free):
        raise InvalidExpression("Retain a distinct position for every identified missing record.")
    if len(free) > 6:
        raise AuthorityProfileExceeded("The joint journal exceeds its bounded position-assignment profile.")
    cases = []

    def apply(state, identity, ordinal, version, kind, target):
        charge_nodes()
        if (version not in allowed_formats or state["format"] >= 3 and version < state["format"]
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
        if identity in missing or isinstance(identity, int):
            value["hypotheses"][identity] = {"format_version": version, "kind": kind, "corrects": target}
        return value

    # Unreferenced positions have no identity. Only permute disclosed references
    # over the free positions, without manufacturing revisions or lessons.
    assignments = ((dict(zip(slots, unplaced)) for slots in permutations(free, len(unplaced)))
        if unnamed else (dict(zip(free, order)) for order in permutations(unplaced)))
    for assignment in assignments:
        charge_nodes()
        identities = {ordinal: identity for identity, ordinal in positions.items()} | assignment
        for slot in free:
            identities.setdefault(slot, slot)
        if any(row["supersedes"] != (identities[row["revision"] - 1] if row["revision"] > 1 else None) for row in rows):
            continue
        states = [{"representatives": {}, "anchors": {}, "intents": {}, "paths": {}, "format": 0, "hypotheses": {}}]
        for ordinal in range(1, last + 1):
            next_states = []
            identity = identities[ordinal]
            for state in states:
                if identity in missing or isinstance(identity, int):
                    choices = [(version, "legacy_revision" if version < 3 else "initial" if ordinal == 1 else "amendment", None)
                        for version in allowed_formats]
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
            if opaque_family is None and any(identity not in by_id for identity in state["representatives"].values()):
                raise InvalidExpression("A governing body remains untaught; retain its compatible completion reader.")
            representatives = [{"id": identity, "logical_revision": anchor, "logical_intent": state["intents"][anchor],
                "correction_path": state["paths"][identity]} for anchor, identity in sorted(state["representatives"].items(), reverse=True)]
            order = {"family": family, "known_ids": sorted(by_id),
                "representatives": [item for item in representatives if item["id"] in by_id]}
            if opaque_family is not None:
                order["opaque_representatives"] = [item for item in representatives if item["id"] not in by_id]
            hypothesis = {"positions": {identity: ordinal for ordinal, identity in sorted(identities.items()) if identity in missing},
                "records": state["hypotheses"]}
            if unnamed:
                def reference(value):
                    return {"position": value} if isinstance(value, int) else value
                for item in representatives:
                    if isinstance(item["id"], int):
                        item["position"], item["id"] = item["id"], None
                    item["correction_path"] = [reference(value) for value in item["correction_path"]]
                hypothesis["unnamed_positions"] = []
                hypothesis["records"] = {}
                for key, values in state["hypotheses"].items():
                    described = {**values, "corrects": reference(values["corrects"])}
                    if isinstance(key, int):
                        hypothesis["unnamed_positions"].append({"position": key, **described})
                    else:
                        hypothesis["records"][key] = described
            cases.append({"hypothesis": hypothesis, "order": order})
            if len(cases) > MAX_JOURNAL_CASES:
                raise AuthorityProfileExceeded("The joint journal exceeds its 64-order-case profile.")
    if not cases:
        raise InvalidExpression("The disclosed joint journal has no valid correction history.")
    return {"kind": "taught_opaque_waiver_journal_order" if _opaque_family is not None else (
        "taught_opaque_issuing_journal_order" if _issuing_family is not None else (
            "taught_multiple_journal_order" if _legacy else "taught_typed_journal_order")), "version": 1,
        "profile": "cgs.taught-opaque-waiver-journal.v1" if _opaque_family is not None else (
            OPAQUE_ISSUING_JOURNAL_PROFILE if _issuing_family is not None else (
                MULTIPLE_JOURNAL_PROFILE if _legacy else TYPED_JOURNAL_PROFILE)),
        **({"kind": "taught_modifier_order", "profile": "cgs.taught-modifier-journal.v1"} if _modifier else {}),
        **({"unnamed_count": unnamed, "version": 2, "profile": "cgs.taught-positional-journal.v2"} if unnamed else {}),
        "family": family, "holes": [{"id": identity, "ordinal": positions.get(identity), "intent": "unknown", "logical_anchor": "unknown"}
            for identity in sorted(missing)], "lesson_evidence": {identity: sorted(lesson_evidence[identity]) for identity in sorted(by_id)}, "cases": cases}
