"""Author-only captured scoped questions; pure replay never reads Wiki canon."""
from copy import deepcopy
from collections import deque
from decimal import DivisionByZero, InvalidOperation
import json
from uuid import NAMESPACE_URL, uuid5

from django.db import connection, transaction

from cgs.api import CgsError
from .drafts import _scoped_read
from .models import WikiRuleRevision, WikiWorld
from .wiki import entry_for, wiki_access
from .wiki_authority_definitions import (AUTHORITY_REGISTRY, atom, class_scope, clause_node, issued_tick,
    literal_ref, literal_text, nodes, MODIFIER_PERMISSIONS, validate_authority_definition)
from .wiki_authority_precedence import effective_clauses, PrecedenceProfileExceeded
from .wiki_authority_profiles import (ADOPTION_VERSIONS, ENACTMENT_VERSIONS, SELECTION_VERSIONS, AUTHORITY_PROFILE,
    AUTHORITY_TEMPORAL_PROFILE, AUTHORITY_INTENT_PROFILE, AUTHORITY_SELECTION_PROFILE, WORLD_LAW_PROFILE,
    authority_capture_supported, shared_authority_capture)
from .wiki_authority_revision_intent import logical_revisions
from .wiki_expressions import InvalidExpression, UnsupportedCalculation, evaluate_expression
from .wiki_fixed_temporal import capture_numeric_read, slot_has_history
from .wiki_rule_revisions import matches_rule_time
from .wiki_temporal_source import temporal_visible_source
from .wiki_work_budget import charge_nodes, candidate_check


MAX_AUTHORITY_REVISIONS = 512
MAX_AUTHORITY_READS = 64
UNKNOWN = {"kind": "unknown", "reason": "Independent issuing authority or its required evidence is unresolved."}


class AuthorityProfileExceeded(Exception):
    pass


class AuthorityTemporalInputRequired(Exception):
    pass


class AuthorityContextRequired(Exception):
    pass


class NeedAuthorityRead(Exception):
    def __init__(self, key, subject, field, qualifier, tick, *, member=None):
        self.key, self.subject, self.field, self.qualifier, self.tick = key, subject, field, qualifier, tick
        self.member = member


class NeedAdoptionChoice(Exception):
    def __init__(self, identity):
        self.identity = identity


def _key(subject, field, qualifier, tick):
    return json.dumps([subject, field, qualifier, tick], sort_keys=True, separators=(",", ":"))


def _compute_authority_question(snapshot, *, audit=None, temporal_read=None, temporal_applicable=None, temporal_before=None, _adoptions=None,
        _initial_anchors=None, _taught_journals=None, _opaque_power=None):
    """Use only the exact captured definitions, scope and field values."""
    if not authority_capture_supported(snapshot):
        raise ValueError("Retain this authority question's compatible reader.")
    definition, bindings = snapshot["definition"], snapshot["bindings"]
    if definition["registry"] != AUTHORITY_REGISTRY:
        raise ValueError("The authority capture requires its declared registry.")
    rows = {row["id"]: row for row in snapshot["revisions"]}
    families = {}
    for row in rows.values():
        if row["definition"]["purpose"] == "instrument":
            families.setdefault(row["definition"]["family"], []).append(row)
    families = {family: logical_revisions(values, initial_anchors=_initial_anchors,
        _taught_order=(_taught_journals or {}).get("orders", {}).get(family)) for family, values in families.items()}
    reads = {row["key"]: row for row in snapshot["reads"]}
    reasons, dependencies, pins = [], [], set(snapshot["selected_revisions"])
    point = snapshot.get("query") or snapshot["frame"]["time"]["terms"][0]["tick"]
    adoption_scope = 0
    adopted_choices = {}
    enactment_evidence = {}
    selection_trace = {}

    def reason(code, clause, evidence=(), actual=None, expected=None, *, refs=()):
        ids = sorted(set(evidence))
        reason_ids = sorted({*ids, *(ref["id"] for ref in refs)})
        reasons.append({"id": str(uuid5(NAMESPACE_URL, clause + code + ":".join(reason_ids))), "code": code,
            "clause": clause, "actual": actual, "expected": expected,
            "evidence": [{"id": identity, "kind": "definition_revision"} for identity in ids] + list(refs), "parents": []})

    def pin(row):
        pins.add(row["id"])
        pins.update(row.get("correction_path", []))
        if row.get("correction_path"):
            reason("RECORDED_CORRECTION_APPLIED", row["definition"]["expression"]["clause"],
                [row["id"], *row["correction_path"]])

    def read_value(subject, field, qualifier, tick, *, member=None):
        key = _key(subject, field, {"member": member} if member is not None else qualifier, tick)
        if key not in reads:
            if temporal_read is not None:
                value = temporal_read(key, subject, field, qualifier, tick)
                if value is not None:
                    return value
            raise NeedAuthorityRead(key, subject, field, qualifier, tick, member=member)
        value = reads[key]
        return value["values"], value["evidence"], value["dependency"]

    def evaluate(node, tick, overrides=None, *, phase="effective", bound_roles=None):
        def read(subject, field, qualifier):
            return read_value(subject, field, qualifier, tick)
        def requirement(node, visit):
            if node.get("operator") != "O14.requirement":
                return None
            if overrides is None or node["clause"] not in overrides:
                return visit(node["args"][0])
            disposition = atom(node["bindings"]["when_waived"], "boolean")
            state = overrides[node["clause"]]
            if isinstance(state, dict):
                return state
            if state == "conflict":
                return UNKNOWN
            if state is True:
                return disposition
            raw = visit(node["args"][0])
            return raw if raw == disposition else UNKNOWN
        value, details, consumed = evaluate_expression(node, bindings if bound_roles is None else bound_roles, read, special_value=requirement)
        for item in details:
            time_key = json.dumps(tick, sort_keys=True, separators=(",", ":")) if isinstance(tick, dict) else str(tick)
            item["id"] = str(uuid5(NAMESPACE_URL, item["id"] + phase + time_key))
            item["evidence"] = list({(row["kind"], row["id"]): {"id": row["id"], "kind": row["kind"]}
                for row in item["evidence"]}.values())
            if phase == "raw":
                item["code"] = "RAW_" + item["code"]
        reasons.extend(details)
        dependencies.extend(consumed)
        return value.get("value") if value["kind"] == "boolean" else None

    def applicable(row, tick):
        if temporal_applicable is not None:
            return temporal_applicable(row["definition"], tick)
        return matches_rule_time(row["definition"]["effective"]["terms"], tick)

    def class_applies(candidate, tick):
        scope = class_scope(candidate)
        if scope is None:
            return True
        field, target = scope
        subject = bindings[next(iter(candidate["roles"]))]
        member = target["id"] if field == "extra_class" else None
        values, evidence, dependency = read_value(subject, field, None, tick, member=member)
        dependencies.append(dependency)
        actual = values[0] if len(values) == 1 and values[0]["kind"] == "ref" else None
        applies = actual["ref"] == target if actual is not None else False if dependency.get("empty") else None
        code = ("LAW_CLASS_SCOPE_UNRESOLVED" if applies is None else
            "LAW_CLASS_SCOPE_MATCH" if applies else "LAW_CLASS_SCOPE_OUTSIDE")
        reason(code, candidate["expression"]["clause"], actual=actual,
            expected={"kind": "ref", "ref": target}, refs=evidence)
        return applies

    def selected(family, tick, start=0, depth=0):
        nonlocal adoption_scope
        if depth > 32:
            raise AuthorityProfileExceeded("The scoped predecessor chain exceeds this 32-level enactment profile.")
        values = families.get(family, [])
        for index, row in enumerate(values[start:], start):
            if snapshot["version"] in SELECTION_VERSIONS:
                selection_trace.setdefault(family, {})[row["id"]] = row
            enactment = row["definition"].get("enactment", {}) if snapshot["version"] in ENACTMENT_VERSIONS else {}
            if enactment.get("kind") == "exact_scope" and enactment["bindings"] != bindings:
                pin(row)
                enactment_evidence[row["id"]] = {"scope": deepcopy(enactment), "issuance_path": [],
                    "adopted": None, "outside_scope": True}
                reason("ENACTMENT_OUTSIDE_DISPLACEMENT_SCOPE", row["definition"]["expression"]["clause"], [row["id"]])
                continue
            if not applicable(row, tick):
                continue
            if snapshot["version"] not in ADOPTION_VERSIONS or row.get("logical_intent") != "amendment":
                return row
            node, metadata = row["definition"]["expression"], row["definition"]["expression"]["bindings"]
            if node["operator"] not in MODIFIER_PERMISSIONS:
                return row
            pin(row)
            target = rows.get(literal_ref(metadata["target"])["id"])
            path, state = [], None
            enactment_bindings = enactment.get("bindings")
            if snapshot["version"] in ENACTMENT_VERSIONS:
                enactment_evidence[row["id"]] = {"scope": deepcopy(enactment), "issuance_path": path, "adopted": None}
            if target is not None:
                adoption_scope += 1
                try:
                    state, path = power(literal_ref(metadata["authority"])["id"], literal_ref(metadata["issuer"]),
                        target["definition"], literal_ref(metadata["clause"])["id"], issued_tick(metadata["issued_at"]),
                        (row["id"],), permission=MODIFIER_PERMISSIONS[node["operator"]], enactment_bindings=enactment_bindings)
                finally:
                    adoption_scope -= 1
            evidence = [row["id"], *path]
            if snapshot["version"] in ENACTMENT_VERSIONS:
                enactment_evidence[row["id"]].update(issuance_path=list(path), adopted=state)
            if state is False:
                reason("AUTHORITY_ADOPTION_REJECTED", node["clause"], evidence)
                continue
            if state is None:
                reason("AUTHORITY_ADOPTION_UNRESOLVED", node["clause"], evidence)
                if row["id"] not in (_adoptions or {}):
                    raise NeedAdoptionChoice(row["id"])
                if not _adoptions[row["id"]]:
                    continue
            prior = selected(family, tick, index + 1, depth + 1) if snapshot["version"] in ENACTMENT_VERSIONS else next(iter(values[index + 1:]), None)
            if snapshot["version"] in ENACTMENT_VERSIONS:
                enactment_evidence[row["id"]]["predecessor"] = prior["id"] if prior else None
                if prior is not None:
                    pin(prior)
            if prior and literal_ref(prior["definition"]["expression"]["bindings"]["issuer"]) != literal_ref(metadata["issuer"]):
                raise AuthorityContextRequired("Declare the independent power to displace this different issuer's instrument, or use an explicitly targeted withdrawal.")
            adopted_choices[row["id"]] = True
            return row
        return None

    outside = False
    scope_unresolved = False
    question_candidates = snapshot.get("definition_candidates", [])
    if snapshot["version"] != 7 and question_candidates and any(row["definition"].get("format_version") in (3, 4) for row in question_candidates):
        logical = logical_revisions(question_candidates)
        chosen = next((row for row in logical if applicable(row, point)), None)
        outside = chosen is None
        if chosen:
            definition = chosen["definition"]
            pin(chosen)
    elif snapshot["version"] != 7 and question_candidates:
        by_id = {row["id"]: row for row in question_candidates}
        active = [row for row in question_candidates if applicable(row, point)]
        superseded = set()
        for row in active:
            previous, seen = row.get("supersedes"), set()
            while previous is not None:
                if previous in seen or previous not in by_id:
                    raise ValueError("Capture the complete acyclic question revision lineage.")
                seen.add(previous)
                superseded.add(previous)
                previous = by_id[previous].get("supersedes")
        surviving = [row for row in active if row["id"] not in superseded]
        if len(surviving) > 1:
            raise AuthorityContextRequired("The question has incompatible governing revisions in this placement.")
        outside = not surviving
        if surviving:
            definition = surviving[0]["definition"]
    question = definition["expression"]

    def reference_state(revision_id, target_definition, target_clause):
        target = rows.get(revision_id)
        if target is None:
            return None
        if target["definition"]["family"] != target_definition["family"]:
            return False
        pins.add(target["id"])
        try:
            original = clause_node(target["definition"], target_clause)
            current = clause_node(target_definition, target_clause)
        except ValueError:
            return None
        return True if original == current else None


    def target_state(instrument, target_definition, target_clause):
        metadata = instrument["definition"]["expression"]["bindings"]
        if literal_ref(metadata["clause"], "clause")["id"] != target_clause:
            return False
        return reference_state(literal_ref(metadata["target"], "definition_revision")["id"], target_definition, target_clause)

    def scope_matches(metadata, expected=None):
        expected = question["bindings"] if expected is None else expected
        return (literal_ref(metadata["jurisdiction"]) == literal_ref(expected["jurisdiction"])
            and literal_text(metadata["operation"]) == literal_text(expected["operation"]))

    def power(family, issuer, target_definition, target_clause, tick, excluded=(), *, permission="waive", need_delegate=False, enactment_bindings=None):
        """Validate adoption independently before selecting the governing law.

        A candidate never proves its own adoption. Earlier independent powers
        remain available, including a prior revision in the same family.
        Uncertain adoption retains both its possible effect and prior state.
        """
        charge_nodes()
        if len(excluded) > 32:
            raise AuthorityProfileExceeded("The independent issuing chain exceeds the 32-level authority profile.")
        candidates = families.get(family, [])
        if _opaque_power is not None:
            candidates = _opaque_power.candidates(family, candidates)
        possible, evidence = set(), set()

        def rights(row):
            node = row["definition"]["expression"]
            metadata = node["bindings"]
            if (not scope_matches(metadata, target_definition["expression"]["bindings"]) or literal_ref(metadata["recipient"]) != issuer
                    or literal_text(metadata["permission"]) != permission
                    or need_delegate and not metadata.get("can_delegate", {}).get("value", {}).get("value", False)):
                return False
            match = target_state(row, target_definition, target_clause)
            if match is not True:
                return match
            if adoption_scope and any(value.get("kind") == "role" for value in nodes(node["args"][0])):
                if enactment_bindings is None or set(enactment_bindings) != set(row["definition"]["roles"]) or any(
                        enactment_bindings[name]["kind"] != kind for name, kind in row["definition"]["roles"].items()):
                    raise AuthorityContextRequired("Bind the enactment's own beneficiary scope; the queried subject cannot establish global amendment authority.")
            return evaluate(node["args"][0], tick, phase="authority:" + row["id"], bound_roles=enactment_bindings)

        def resolve(values):
            return next(iter(values)) if len(values) == 1 else None

        for row in candidates:
            charge_nodes()
            if row.get("_opaque_issuing"):
                if row["id"] in excluded:
                    continue
                # Repeated calls share the same hypothesis only within this
                # family and ordinal. A position never becomes an evidence ID.
                reference = row["id"] if row["id"] is not None else {"family": family, "position": row["position"]}
                state = _opaque_power.value(reference, issuer, target_definition, target_clause, tick,
                    permission=permission, need_delegate=need_delegate, enactment_bindings=enactment_bindings)
                if state == "skip":
                    continue
                possible.add(state)
                return resolve(possible), sorted(evidence)
            pin(row)
            evidence.add(row["id"])
            if not applicable(row, tick):
                continue
            if row["id"] in excluded:
                reason("SELF_AUTHORITY_EXCLUDED", target_clause, [row["id"]])
                continue
            node = row["definition"]["expression"]
            metadata = node["bindings"]
            if snapshot["version"] == 7 and permission == "enact" and node["operator"] in ("O14.root", "O14.delegation"):
                if temporal_before(tick, issued_tick(metadata["issued_at"])):
                    reason("LAW_POWER_NOT_YET_ISSUED", target_clause, [row["id"]])
                    continue
            adopted = True
            continuing = True
            if node["operator"] == "O14.delegation":
                parent = literal_ref(metadata["authority"], "definition_family")["id"]
                target = rows.get(literal_ref(metadata["target"], "definition_revision")["id"])
                if target is None:
                    adopted = None
                else:
                    pins.add(target["id"])
                    arguments = (parent, literal_ref(metadata["issuer"]), target["definition"],
                        literal_ref(metadata["clause"], "clause")["id"])
                    controls = {"permission": literal_text(metadata["permission"]), "need_delegate": True, "enactment_bindings": enactment_bindings}
                    adopted, path = power(*arguments, issued_tick(metadata["issued_at"]), (*excluded, row["id"]), **controls)
                    evidence.update(path)
                    if literal_text(metadata["chain_policy"]) == "continuing":
                        continuing, path = power(*arguments, tick, (*excluded, row["id"]), **controls)
                        evidence.update(path)
                if adopted is False:
                    reason("AUTHORITY_ADOPTION_REJECTED", target_clause, sorted(evidence))
                    continue
            elif node["operator"] != "O14.root":
                continue
            state = rights(row)
            if continuing is False:
                state = False
            elif continuing is None and state is not False:
                state = None
            if adopted is None:
                possible.update((False, True) if state is None else (state,))
                reason("AUTHORITY_ADOPTION_UNRESOLVED", target_clause, sorted(evidence))
                continue
            possible.update((False, True) if state is None else (state,))
            return resolve(possible), sorted(evidence)
        if not candidates:
            return None, sorted(evidence)
        possible.add(False)
        return resolve(possible), sorted(evidence)

    def governing(rows_to_review, tick, *, enactment_target=None, depth=0):
        nonlocal adoption_scope
        if depth > 32:
            raise AuthorityProfileExceeded("The scoped law predecessor chain exceeds this 32-level profile.")
        for index, row in enumerate(rows_to_review):
            charge_nodes()
            current = row["definition"]
            if not applicable(row, tick):
                continue
            metadata = current["expression"]["bindings"]
            if enactment_target is None:
                scope = class_applies(current, tick)
                if scope is False:
                    continue
                if scope is None:
                    return row, None
            elif (class_scope(current) != class_scope(enactment_target)
                    or not scope_matches(metadata, enactment_target["expression"]["bindings"])):
                continue
            if row.get("logical_intent", current.get("revision_intent", {}).get("kind")) != "amendment":
                return row, True
            if "adopted_at" not in metadata:
                if current.get("format_version") == 6:
                    raise AuthorityContextRequired("Retain the law amendment's independent adoption evidence.")
                return row, True
            if "id" not in row:
                raise AuthorityContextRequired("Review enactment with its saved predecessor and independent issuing path.")
            enacted_at = issued_tick(metadata["adopted_at"])
            if temporal_before is None:
                raise AuthorityTemporalInputRequired("Place the law and its adoption in the same authored history.")
            if temporal_before(tick, enacted_at):
                continue
            target_id = literal_ref(metadata["adoption_target"], "definition_revision")["id"]
            target = rows.get(target_id)
            state, evidence = None, []
            if target is not None:
                earlier, known = governing(rows_to_review[index + 1:], enacted_at, enactment_target=target["definition"], depth=depth + 1)
                state = False if earlier is None else None
                clause = target["definition"]["expression"]["clause"]
                if earlier is not None and known:
                    pin(earlier)
                    state = reference_state(target_id, earlier["definition"], clause) if target_id in (
                        earlier["id"], *earlier.get("correction_path", [])) else False
                    if state is True:
                        arguments = (literal_ref(metadata["adoption_authority"], "definition_family")["id"],
                            literal_ref(metadata["enacted_by"]), earlier["definition"], clause)
                        adoption_scope += 1
                        try:
                            state, evidence = power(*arguments, enacted_at, (row["id"],), permission="enact")
                            if state is not False and literal_text(metadata["adoption_policy"]) == "continuing":
                                continuing, current_evidence = power(*arguments, tick, (row["id"],), permission="enact")
                                evidence = sorted(set(evidence + current_evidence))
                                state = False if continuing is False else None if continuing is None else state
                        finally:
                            adoption_scope -= 1
            pin(row)
            law_clause = current["expression"]["clause"]
            records = [row["id"], target_id, *evidence]
            if state is False:
                reason("LAW_ADOPTION_REJECTED", law_clause, records)
                continue
            if state is None:
                reason("LAW_ADOPTION_UNRESOLVED", law_clause, records)
                if row["id"] not in (_adoptions or {}):
                    raise NeedAdoptionChoice(row["id"])
                if not _adoptions[row["id"]]:
                    continue
            else:
                reason("LAW_ADOPTION_PROVEN", law_clause, records)
            return row, True
        return None, False

    if snapshot["version"] == 7:
        logical = logical_revisions(question_candidates) if question_candidates else [{"definition": definition}]
        chosen, known = governing(logical, point)
        outside = chosen is None
        scope_unresolved = chosen is not None and known is None
        if chosen is not None:
            definition, question = chosen["definition"], chosen["definition"]["expression"]
            if "id" in chosen:
                pin(chosen)
                if audit is not None:
                    audit["governing_revision"] = {"id": chosen["id"], "clause": question["clause"]}

    if scope_unresolved:
        applicability = "undetermined"
        outcome = {"type": definition["result_domain"],
            "value": {"kind": "unknown", "reason": "The subject's membership in the governing Class is unresolved."}}
    elif outside or not applicable({"definition": definition}, point):
        applicability, outcome = "outside", None
    else:
        applicability = "applies"
        predicate = question["args"][0]
        raw = evaluate(predicate, point, phase="raw")
        def address(owner, clause):
            return owner["family"] + ":" + clause
        declared = {address(definition, node["clause"]): (definition, node) for node in nodes(predicate)
            if node.get("operator") == "O14.requirement"}
        base = dict(declared)
        selected_rows = {family: selected(family, point) for family in families}
        candidates = {family: selected_rows[family] or values[0]
            for family, values in families.items()}
        incoming, linked = {}, {}
        for family, row in sorted(candidates.items()):
            charge_nodes()
            node = row["definition"]["expression"]
            if node["operator"] not in MODIFIER_PERMISSIONS:
                continue
            metadata = node["bindings"]
            target_id = literal_ref(metadata["target"])["id"]
            target = rows.get(target_id)
            # A taught journal can establish the referenced family without
            # supplying the original clause. Route that possible edge, then
            # let reference_state retain the absent-body uncertainty.
            target_family = target["definition"]["family"] if target is not None else (
                (_initial_anchors or {}).get(target_id, {}).get("family") or
                (_taught_journals or {}).get("reference_families", {}).get(target_id))
            if target_family is not None:
                destination = target_family + ":" + literal_ref(metadata["clause"])["id"]
                incoming.setdefault(destination, []).append(row)
        pending = deque(sorted(declared))
        while pending:
            destination = pending.popleft()
            for row in incoming.get(destination, []):
                charge_nodes()
                node = row["definition"]["expression"]
                key = address(row["definition"], node["clause"])
                if key not in linked:
                    pins.add(literal_ref(node["bindings"]["target"])["id"])
                    linked[key] = (row, destination)
                    declared[key] = (row["definition"], node)
                    pending.append(key)
        states = {key: True for key in base}
        paths, edges, preferred_keys = {}, [], {}
        for key, (row, destination) in sorted(linked.items()):
            node = row["definition"]["expression"]
            metadata = node["bindings"]
            target_definition, target_node = declared[destination]
            clause = target_node["clause"]
            pin(row)
            # Retain the negative selection evidence only for a connected
            # modifier family, including records suppressed by a correction.
            family = row["definition"]["family"]
            trace = selection_trace.get(family, {}).values() if snapshot["version"] in SELECTION_VERSIONS else families[family]
            for candidate in trace:
                pin(candidate)
                if snapshot["version"] in SELECTION_VERSIONS and not applicable(candidate, point):
                    reason("INSTRUMENT_OUTSIDE_EFFECTIVE_TIME", clause, [candidate["id"]])
                if snapshot["version"] != 6 and applicable(candidate, point):
                    break
            paths[key] = [row["id"]]
            states[key] = False
            if node["operator"] != "O14.priority":
                edges.append((key, destination, ()))
            # Old readers retain their exact fallback behavior. Current captures
            # keep negative linkage without applying a rejected/unselected row.
            if snapshot["version"] in SELECTION_VERSIONS and selected_rows[row["definition"]["family"]] is None:
                continue
            if not applicable(row, point):
                reason("INSTRUMENT_OUTSIDE_EFFECTIVE_TIME", clause, paths[key])
                continue
            match = target_state(row, target_definition, clause)
            if match is False:
                continue
            if not scope_matches(metadata, target_definition["expression"]["bindings"]):
                reason("INSTRUMENT_SCOPE_MISMATCH", clause, paths[key])
                continue
            if match is None:
                reason("INSTRUMENT_TARGET_REVIEW_REQUIRED", clause, [row["id"], literal_ref(metadata["target"])["id"]])
            scope = evaluate(node["args"][0], point, phase="scope:" + row["id"])
            if scope is False:
                reason("INSTRUMENT_BENEFICIARY_OUTSIDE", clause, paths[key])
                continue
            issuer = literal_ref(metadata["issuer"])
            authority = literal_ref(metadata["authority"], "definition_family")["id"]
            arguments = (authority, issuer, target_definition, clause)
            permission = MODIFIER_PERMISSIONS[node["operator"]]
            issuance, issuing_evidence = power(*arguments, issued_tick(metadata["issued_at"]), (), permission=permission)
            if row["id"] in adopted_choices:
                issuance = True
            continuing, continuing_evidence = power(*arguments, point, (), permission=permission) if literal_text(metadata["chain_policy"]) == "continuing" else (True, [])
            paths[key].extend((*issuing_evidence, *continuing_evidence))
            if issuance is False or continuing is False:
                reason("INSTRUMENT_UNAUTHORIZED", clause, paths[key])
                continue
            states[key] = True if match is True and scope is True and issuance is True and continuing is True else None
            if node["operator"] == "O14.priority":
                preferred = rows.get(literal_ref(metadata["preferred"])["id"])
                clause_id = literal_ref(metadata["preferred_clause"])["id"]
                preferred_key = address(preferred["definition"], clause_id) if preferred else None
                if preferred_key not in declared:
                    raise AuthorityContextRequired("This preferred clause needs its compatible external question/binding context.")
                preferred_definition, unused = declared[preferred_key]
                preferred_match = reference_state(preferred["id"], preferred_definition, clause_id)
                if preferred_match is not True:
                    states[key] = None
                    reason("PRIORITY_PREFERRED_REVIEW_REQUIRED", clause, [row["id"], preferred["id"]])
                preferred_keys[key] = preferred_key
                edges.append((preferred_key, destination, (key,)))
        graph = effective_clauses(states, edges)
        if audit is not None:
            audit.update(profile="cgs.authority-precedence.v1", states=states,
                edges=[[source, target, list(guards)] for source, target, guards in edges],
                graph=graph, records={key: row["id"] for key, (row, unused) in linked.items()})
            if snapshot["version"] in ADOPTION_VERSIONS:
                audit["raw_value"] = raw
            if snapshot["version"] in ENACTMENT_VERSIONS:
                audit["enactments"] = deepcopy(enactment_evidence)
        for key, (row, destination) in sorted(linked.items()):
            active = graph["effective"][key]
            clause = declared[destination][1]["clause"]
            if active is True:
                operator = row["definition"]["expression"]["operator"]
                code = "CLAUSE_WAIVED" if operator == "O14.waiver" else "REPLACEMENT_APPLIES" if operator == "O14.replacement" else "PRIORITY_APPLIES"
                if operator == "O14.priority" and graph["effective"][preferred_keys[key]] is not True:
                    code = "PRIORITY_PREFERRED_INACTIVE" if graph["effective"][preferred_keys[key]] is False else "PRIORITY_PREFERRED_UNRESOLVED"
                reason(code, clause, paths[key])
            elif active is None:
                operator = row["definition"]["expression"]["operator"]
                reason("CLAUSE_WAIVER_UNRESOLVED" if operator == "O14.waiver" else "REPLACEMENT_UNRESOLVED" if operator == "O14.replacement" else "PRIORITY_UNRESOLVED", clause, paths[key])
            elif states[key] is not False:
                incoming = [factor for source, target, guards in edges if target == key
                    and all(graph["effective"][factor] is True for factor in (source, *guards)) for factor in (source, *guards)]
                reason("INSTRUMENT_DISPLACED", row["definition"]["expression"]["clause"],
                    [row["id"], *(linked[parent][0]["id"] for parent in incoming if parent in linked)])
        for cycle in graph["cycles"]:
            members = set(cycle["clauses"])
            participants = {linked[factor][0]["id"] for source, target, guards in edges
                if source in members and target in members for factor in (source, *guards) if factor in linked}
            if members & base.keys():
                participants.update(snapshot["selected_revisions"])
            reason("CONDITIONAL_PRECEDENCE_CYCLE" if cycle["conditional"] else "AUTHORITY_PRECEDENCE_CYCLE",
                question["clause"], sorted(participants))
        overrides, replacement_values = {}, {}
        for key, (unused, node) in base.items():
            if graph["effective"][key] is True:
                continue
            if key in graph["cycle_affected"]:
                overrides[node["clause"]] = UNKNOWN
                continue
            values, concrete_replacements, concrete_dispositions = [], [], []
            if graph["effective"][key] is None:
                raw_value = evaluate(node["args"][0], point, phase="raw-clause:" + node["clause"])
                values.append(raw_value)
            for source, target, guards in edges:
                if target != key or any(graph["effective"][factor] is False for factor in (source, *guards)):
                    continue
                controller = guards[0] if guards else source
                record = linked[controller][0]
                modifier = record["definition"]["expression"]
                if modifier["operator"] == "O14.waiver":
                    value = atom(node["bindings"]["when_waived"], "boolean")["value"]
                elif modifier["operator"] == "O14.replacement":
                    value = evaluate(modifier["args"][1], point, phase="replacement:" + record["id"])
                    replacement_values[record["id"]] = UNKNOWN if value is None else {"kind": "boolean", "value": value}
                    if graph["effective"][controller] is True and value is not None:
                        concrete_replacements.append((record["id"], value))
                else:
                    value = atom(node["bindings"]["when_displaced"], "boolean")["value"]
                values.append(value)
                if value is not None and all(graph["effective"][factor] is True for factor in (source, *guards)):
                    concrete_dispositions.append((record["id"], value))
            if len({value for unused, value in concrete_replacements}) > 1:
                reason("AUTHORITY_REPLACEMENT_CONFLICT", node["clause"], [identity for identity, unused in concrete_replacements],
                    actual={"kind": "collection", "members": [{"kind": "boolean", "value": value} for unused, value in concrete_replacements]},
                    expected={"kind": "text", "value": "Compatible replacement conclusions or an authorized priority."})
            elif len({value for unused, value in concrete_dispositions}) > 1:
                reason("AUTHORITY_DISPOSITION_CONFLICT", node["clause"], [identity for identity, unused in concrete_dispositions])
            known = {value for value in values if value is not None}
            overrides[node["clause"]] = {"kind": "boolean", "value": next(iter(known))} if values and None not in values and len(known) == 1 else UNKNOWN
        if audit is not None:
            audit.update(replacement_values=replacement_values, dispositions=deepcopy(overrides))
        effective = evaluate(predicate, point, overrides) if overrides else raw
        outcome = {"type": definition.get("result_domain", definition["purpose"]), "value": UNKNOWN if effective is None else {"kind": "boolean", "value": effective}}
    from .wiki_rule_preview import project_author_result
    reasons = list({row["id"]: row for row in reasons}.values())
    refs = [{"id": identity, "kind": "definition_revision"} for identity in sorted(pins)]
    dependencies.append({"authority": True, "evidence": sorted(pins), "evidence_refs": refs})
    result = project_author_result(snapshot["frame"], revisions=sorted(pins), reasons=reasons,
        effects=[], dependencies=dependencies, outcome=outcome)
    result["applicability"] = applicability
    return result, dependencies


def resolve_authority_adoptions(snapshot, *, audit=None, temporal_read=None, temporal_applicable=None, temporal_before=None,
        _initial_anchors=None, _taught_journals=None, _opaque_power=None):
    """Evaluate missing adoption evidence without selecting a convenient branch."""
    if snapshot.get("version") not in ADOPTION_VERSIONS:
        return _compute_authority_question(snapshot, audit=audit, temporal_read=temporal_read,
            temporal_applicable=temporal_applicable, temporal_before=temporal_before, _initial_anchors=_initial_anchors, _taught_journals=_taught_journals,
            _opaque_power=_opaque_power)
    pending, completed = [{}], []
    while pending:
        charge_nodes()
        if len(pending) + len(completed) > 64:
            raise AuthorityProfileExceeded("The amendment adoption alternatives exceed this 64-case profile.")
        choices = pending.pop()
        details = {}
        try:
            result, dependencies = _compute_authority_question(snapshot, audit=details, temporal_read=temporal_read,
                temporal_applicable=temporal_applicable, temporal_before=temporal_before, _adoptions=choices, _initial_anchors=_initial_anchors,
                _taught_journals=_taught_journals, _opaque_power=_opaque_power)
        except NeedAdoptionChoice as request:
            pending.extend(({**choices, request.identity: False}, {**choices, request.identity: True}))
            continue
        completed.append((choices, result, dependencies, details))
    if len(completed) == 1:
        if audit is not None:
            audit.update(completed[0][3])
        return completed[0][1:3]
    dependencies = list({json.dumps(row, sort_keys=True): row for unused, result, rows, details in completed for row in rows}.values())
    outcomes = {json.dumps(row[1]["outcome"], sort_keys=True) for row in completed}
    outcome = completed[0][1]["outcome"] if len(outcomes) == 1 else {
        "type": snapshot["definition"].get("result_domain", snapshot["definition"]["purpose"]), "value": UNKNOWN}
    reasons = list({row["id"]: row for unused, result, rows, details in completed for row in result["reasons"]}.values())
    revisions = sorted({identity for unused, result, rows, details in completed for identity in result["revisions"]})
    from .wiki_rule_preview import project_author_result
    result = project_author_result(snapshot["frame"], revisions=revisions, reasons=reasons, effects=[], dependencies=dependencies, outcome=outcome)
    applicability = {row[1]["applicability"] for row in completed}
    result["applicability"] = next(iter(applicability)) if len(applicability) == 1 else "undetermined"
    if audit is not None:
        audit.update(profile=snapshot["profile"], adoption_cases=[{"choices": choices, "result": value, "precedence": details}
            for choices, value, unused, details in completed])
    return result, dependencies


def replay_authority_question(snapshot, *, audit=None, progress=None, _initial_anchors=None, _taught_journals=None, _opaque_power=None):
    """Preserve a captured unsupported computation without a database fallback."""
    try:
        if shared_authority_capture(snapshot):
            from .wiki_authority_temporal import replay_temporal_authority
            return replay_temporal_authority(snapshot, audit=audit, progress=progress,
                _initial_anchors=_initial_anchors, _taught_journals=_taught_journals, _opaque_power=_opaque_power)
        return resolve_authority_adoptions(snapshot, audit=audit, _initial_anchors=_initial_anchors,
            _taught_journals=_taught_journals, _opaque_power=_opaque_power)
    except UnsupportedCalculation as error:
        if isinstance(error.__cause__, (DivisionByZero, InvalidOperation)):
            raise CgsError(422, "AUTHORITY_CALCULATION_FAILED", str(error)) from error
        from .wiki_rule_preview import _result
        result = _result(snapshot["frame"], applicability="undetermined", computation="unsupported",
            revisions=snapshot["selected_revisions"])
        result.update(coverage="partial", outstanding=[str(error)])
        return result, [row["dependency"] for row in snapshot["reads"]]


def _capture_authority_inputs(wiki, visible, definition, frame, capture, candidate, symbolic):
    primary = list(WikiRuleRevision.objects.filter(family_id=definition["family"],
        family__entry__wiki=wiki, source_edit__lte=visible).order_by("revision")[:MAX_AUTHORITY_REVISIONS + 1])
    if len(primary) > MAX_AUTHORITY_REVISIONS:
        raise AuthorityProfileExceeded("The question revision lineage exceeds this provider profile.")
    if any(row.definition["registry"] != AUTHORITY_REGISTRY or row.definition["roles"] != definition["roles"] for row in primary):
        raise AuthorityContextRequired("This question lineage needs a compatible registry/role migration reader.")
    if not candidate:
        capture["definition_candidates"] = [{"id": str(row.pk), "revision": row.revision, "supersedes": str(row.supersedes_id) if row.supersedes_id else None,
            "definition": deepcopy(row.definition)} for row in primary]
        capture["selected_revisions"] = [str(row.pk) for row in primary]
    from .wiki_authority_inventory import capture_instrument_inventory
    inventory, instruments = capture_instrument_inventory(wiki, visible, primary,
        limit=MAX_AUTHORITY_REVISIONS, exceeded=AuthorityProfileExceeded)
    records = {row.pk: row for row in inventory}
    capture["revisions"] = [{"id": str(row.pk), "revision": row.revision, "definition": deepcopy(row.definition)} for row in records.values()]
    world_law = definition.get("format_version") == 6 or any(
        row.definition.get("format_version") == 6 for row in primary)
    if world_law and not capture.get("query"):
        capture["query"] = {"kind": "tick", "tick": frame["time"]["terms"][0]["tick"]}
    queries = {}
    if capture.get("query") is not None:
        queries[json.dumps(capture["query"], sort_keys=True)] = capture["query"]
    for row in records.values():
        for term in row.definition["effective"]["terms"]:
            if term["kind"] == "relative":
                query = {"kind": "occurrence", "id": term["event"]}
                queries[json.dumps(query, sort_keys=True)] = query
        metadata = row.definition["expression"].get("bindings", {})
        if row.definition["purpose"] == "instrument":
            query = issued_tick(metadata["issued_at"])
            if isinstance(query, dict):
                queries[json.dumps(query, sort_keys=True)] = query
        elif row.definition.get("format_version") == 6 and "adopted_at" in metadata:
            query = issued_tick(metadata["adopted_at"])
            query = query if isinstance(query, dict) else {"kind": "tick", "tick": query}
            queries[json.dumps(query, sort_keys=True)] = query
    if queries:
        from .wiki_authority_temporal import capture_authority_position
        if not symbolic:
            query = {"kind": "tick", "tick": frame["time"]["terms"][0]["tick"]}
            queries[json.dumps(query, sort_keys=True)] = query
        # Relative validity may be checked at each exact issuance too.
        for row in instruments:
            query = issued_tick(row.definition["expression"]["bindings"]["issued_at"])
            query = query if isinstance(query, dict) else {"kind": "tick", "tick": query}
            queries[json.dumps(query, sort_keys=True)] = query
        capture.update(version=2, profile=AUTHORITY_TEMPORAL_PROFILE)
        capture["positions"] = [capture_authority_position(wiki, visible, query) for query in queries.values()]
    if world_law:
        capture.update(temporal=True, version=7, profile=WORLD_LAW_PROFILE)
    elif any(row.definition.get("format_version") in (3, 4) for row in records.values()):
        capture.update(temporal=shared_authority_capture(capture), version=6, profile=AUTHORITY_SELECTION_PROFILE)
    return capture


@candidate_check
def authority_result(world_id, account_id, definition, bindings, frame, revisions, *, _query=None, _candidate=False, _cache=None):
    """Capture under one authorized source; stored replay has no DB fallback."""
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        if wiki.edit_counter != frame["source_edit"]:
            raise CgsError(409, "STALE_WIKI", "Reopen this question with current evidence.", conflict_revision=wiki.edit_counter)
        validate_authority_definition(wiki, definition)
        exact = (frame["time"]["kind"] == "constraints" and len(frame["time"]["terms"]) == 1
            and frame["time"]["terms"][0]["kind"] == "exact")
        occurrence = definition["expression"]["bindings"].get("occurrence")
        symbolic = frame["time"]["kind"] == "undefined" and (occurrence is not None or
            _query == {"kind": "range"} and definition["purpose"] == "retention")
        main_role = next(iter(definition["roles"]))
        if (frame["perspective"] != {"kind": "canon"} or frame["branch"] != str(world_id) or not (exact or symbolic)
                or set(bindings) != {main_role} or bindings[main_role]["kind"] != definition["roles"][main_role]):
            raise CgsError(422, "INVALID_AUTHORITY_FRAME", "Use this canonical branch, exact frame and declared subject.")
        from .wiki_operational_rules import entry_kinds
        if entry_for(wiki, bindings[main_role]["id"]).kind not in entry_kinds(bindings[main_role]["kind"]):
            raise CgsError(422, "INVALID_AUTHORITY_BINDING", "Bind the question's declared subject kind.")
        visible = temporal_visible_source(wiki.pk, wiki.edit_counter, nested=nested)
        capture = {"kind": "canonical_authority_question_snapshot", "version": 1, "profile": AUTHORITY_PROFILE,
            "frame": {**deepcopy(frame), "source_edit": visible}, "source_edit": visible,
            "definition": deepcopy(definition), "bindings": deepcopy(bindings), "selected_revisions": list(revisions),
            "revisions": [], "reads": []}
        if symbolic:
            capture.update(version=2, profile=AUTHORITY_TEMPORAL_PROFILE,
                query=_query or {"kind": "occurrence", "id": literal_ref(occurrence, "occurrence")["id"]}, positions=[], temporal_reads=[])
        elif _query is not None:
            if definition["purpose"] not in ("acquisition", "retention") or _query != {"kind": "tick", "tick": frame["time"]["terms"][0]["tick"]}:
                raise CgsError(422, "INVALID_AUTHORITY_QUERY", "Retain the grant phase's explicit query.")
            capture.update(version=2, profile=AUTHORITY_TEMPORAL_PROFILE, query=deepcopy(_query), positions=[], temporal_reads=[])
        cached = None
        if _cache is not None:
            from .wiki_preview_profiles import AUTHOR_AUTHORITY_PROFILE
            _cache.bind({"profile": AUTHOR_AUTHORITY_PROFILE, "principal": str(account_id),
                "capture": capture, "candidate": _candidate})
            cached = _cache.inventory()
        try:
            if cached is None:
                capture = _capture_authority_inputs(wiki, visible, definition, frame, capture, _candidate, symbolic)
                if _cache is not None:
                    _cache.capture_inventory(capture)
            else:
                capture = cached
            while True:
                try:
                    audit = {}
                    result, dependencies = replay_authority_question(capture, audit=audit,
                        progress=_cache.progress() if _cache is not None else None)
                    if capture["version"] not in (3, *ADOPTION_VERSIONS) and (capture["definition"].get("format_version") == 3 or
                            any(row["id"] in result["revisions"] and row["definition"].get("format_version") == 3
                                for row in capture["revisions"])):
                        capture.update(version=3, profile=AUTHORITY_INTENT_PROFILE)
                        if _cache is not None:
                            _cache.capture_inventory(capture)
                        continue
                    capture["precedence"] = audit
                    if shared_authority_capture(capture):
                        capture["regions"] = audit.get("regions", [])
                    if result["computation"] == "complete":
                        consumed = set(result["revisions"])
                        capture["revisions"] = [row for row in capture["revisions"] if row["id"] in consumed]
                    if _cache is not None:
                        _cache.store("capture", capture)
                    return result, [capture], dependencies
                except NeedAuthorityRead as request:
                    if len(capture["reads"]) + len(capture.get("temporal_reads", [])) >= MAX_AUTHORITY_READS:
                        raise AuthorityProfileExceeded("The authority question's captured input scope exceeds its profile.")
                    entry = entry_for(wiki, request.subject["id"])
                    query = request.tick if isinstance(request.tick, dict) else {"kind": "tick", "tick": request.tick}
                    if shared_authority_capture(capture) or query["kind"] != "tick" or slot_has_history(wiki, entry, request.field, request.qualifier["id"] if request.qualifier else None, tick=query.get("tick")):
                        from .wiki_operational_rules import field_type
                        from .wiki_temporal_inventory import read_author_inherited_temporal_slot
                        _, captured = read_author_inherited_temporal_slot(world_id, account_id, entry.pk, request.field,
                            source_edit=frame["source_edit"], qualifier_id=request.qualifier["id"] if request.qualifier else None,
                            member_value=request.member, tick=query.get("tick"), occurrence_id=query.get("id"),
                            _unbound_query=query["kind"] == "range")
                        if capture["version"] in ADOPTION_VERSIONS:
                            capture["temporal"] = True
                        elif capture["version"] != 3:
                            capture.update(version=2, profile=AUTHORITY_TEMPORAL_PROFILE)
                        capture.setdefault("temporal_reads", []).append({"key": request.key,
                            "type": list(field_type(request.subject["kind"], request.field,
                                ("ref", request.qualifier["kind"]) if request.qualifier else None,
                                request.member is not None)), "snapshot": captured})
                    else:
                        values, evidence, dependency = capture_numeric_read(entry, request.subject, request.field, request.qualifier, query["tick"])
                        capture["reads"].append({"key": request.key, "values": values, "evidence": evidence, "dependency": dependency})
                    if _cache is not None:
                        _cache.capture_inventory(capture)
        except (AuthorityProfileExceeded, PrecedenceProfileExceeded, AuthorityTemporalInputRequired, AuthorityContextRequired, UnsupportedCalculation) as error:
            from .wiki_rule_preview import _result
            result = _result(frame, applicability="undetermined", computation="exhausted" if isinstance(error, (AuthorityProfileExceeded, PrecedenceProfileExceeded)) else "unsupported")
            result.update(coverage="partial", outstanding=[str(error)])
            return result, [capture], []
        except InvalidExpression as error:
            raise CgsError(422, "AUTHORITY_CALCULATION_FAILED", str(error)) from error
