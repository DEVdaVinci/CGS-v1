"""Pinned O13 occurrence scopes over one shared, captured canonical inventory.

The public Frame stays unchanged. Actor consumers must use a separately
authorized permitted-evidence provider; this author provider grants no access.
"""

import json
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from django.db import connection, transaction

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiEvent, WikiWorld
from .wiki import entry_for, reject, wiki_access
from .wiki_expressions import InvalidExpression, evaluate_expression, validate_expression
from .wiki_operational_rules import entry_kinds, field_type, operational_domain
from .wiki_rule_revisions import _rule_bounds
from .wiki_schema import ENTITY_KINDS, MAX_CLOCK
from .wiki_schema import FIELDS
from .wiki_temporal import TemporalProfileExceeded, ZERO, SharedPlacement, UpperBound
from .wiki_temporal_inventory import prepare_captured_temporal_slot, read_author_inherited_temporal_slot
from .wiki_temporal_ordered import alias_question, substitute_condition
from .wiki_temporal_reads import QUERY, _row_data, _term, capture_temporal_position_graph, outstanding_exact_dates
from .wiki_temporal_regions import RegionalValue, evaluate_regions
from .wiki_temporal_source import temporal_visible_source
from .wiki_temporal_work import bounded_temporal_profile
from .wiki_work_budget import WorkBudget, candidate_check, charge_nodes, profile, retain_output, work_budget


TEMPORAL_REGISTRY_V1 = "00000000-0000-4000-8000-000000000020"
EXPRESSION_PROFILE = "cgs.shared-temporal-expression.v1"
PROGRESSION_PROFILE = "cgs.occurrence-progression.v1"
AUTHORED_UNIT_PROFILE = "cgs.authored-unit-expression.v1"
MAX_READS = 64


def _scope(node):
    return node.get("kind") == "call" and node.get("operator") == "O13"


def _scope_type(node, visit, *, qualification=False):
    if not _scope(node):
        return None
    keys = {"occurrence", "qualification"} if qualification else {"occurrence"}
    if len(node["args"]) != 1 or set(node["bindings"]) != keys:
        raise InvalidExpression("An occurrence scope needs one lazy child and one occurrence binding.")
    operand = node["bindings"]["occurrence"]
    if operand["kind"] not in ("role", "const") or visit(operand) != ("ref", "occurrence"):
        raise InvalidExpression("Bind an explicitly declared occurrence reference.")
    if qualification and visit(node["bindings"]["qualification"]) != ("boolean", None):
        raise InvalidExpression("The progression qualification must return a Boolean.")
    return visit(node["args"][0])


def validate_temporal_definition(wiki, definition):
    roles = definition["roles"]
    progression = definition["purpose"] == "progression"
    if (definition["registry"] != TEMPORAL_REGISTRY_V1 or definition.get("stages") or definition.get("outputs")
            or definition["purpose"] not in ("compliance", "feasibility", "progression")
            or definition.get("result_domain") != definition["purpose"]
            or "subject" not in roles or roles["subject"] not in (*ENTITY_KINDS, "character")
            or any(kind not in (*ENTITY_KINDS, "character", "occurrence") for kind in roles.values())):
        reject("INVALID_TEMPORAL_RULE", "Declare a typed subject, scoped roles and a compliance or feasibility result.")
    effective = definition["effective"]
    if (effective["kind"] != "constraints" or not effective.get("terms")
            or any(term["kind"] not in ("exact", "lower", "upper") for term in effective["terms"])):
        reject("UNSUPPORTED_EFFECTIVE_TIME", "Declare the rule's governing effective bounds.")
    if _rule_bounds(effective["terms"])[0] > _rule_bounds(effective["terms"])[1]:
        reject("EMPTY_EFFECTIVE_TIME", "Choose effective dates that share at least one tick.")
    for source in definition["source"]:
        if source["kind"] != "source":
            reject("INVALID_RULE_SOURCE", "Choose a Source record for rule provenance.")
        entry_for(wiki, source["id"], "source")
    from .wiki_unit_conversions import authorize_unit_operand
    from .wiki_unit_declarations import unit_slot_type

    root = definition["expression"]
    if progression and (not _scope(root) or set(roles) != {"subject", "occurrence"}
            or roles["occurrence"] != "occurrence" or root["bindings"].get("occurrence") != {"kind": "role", "name": "occurrence"}):
        reject("INVALID_PROGRESSION_SCOPE", "Bind one subject and the qualifying occurrence at the root of the progression rule.")
    pending = [root]
    while pending:
        node = pending.pop()
        try:
            authorize_unit_operand(wiki, node)
        except InvalidExpression as error:
            reject("INVALID_TYPED_EXPRESSION", str(error))
        if node["kind"] == "const" and node["value"]["kind"] == "ref":
            ref = node["value"]["ref"]
            if ref["kind"] == "occurrence":
                if not WikiEvent.objects.filter(pk=ref["id"], wiki=wiki).exclude(node_kind="group").exists():
                    raise resource_unavailable()
            elif entry_for(wiki, ref["id"]).kind not in entry_kinds(ref["kind"]):
                raise resource_unavailable()
        if node["kind"] == "call":
            pending.extend((*node["args"], *node["bindings"].values()))
    try:
        signature = validate_expression(root, field_type, roles, typed_read=unit_slot_type,
            authored_conversions=True, special_type=lambda node, visit: _scope_type(node, visit, qualification=progression and node is root))
        if progression and signature[0] != "quantity":
            raise InvalidExpression("A progression assessment must return a quantity.")
        if not progression and signature != ("boolean", None):
            raise InvalidExpression("A temporal operational rule must return a predicate.")
    except InvalidExpression as error:
        reject("INVALID_TYPED_EXPRESSION", str(error))


class _NeedRead(Exception):
    def __init__(self, key, ref, field, qualifier, query, member_value=None, link=False):
        self.key, self.ref, self.field, self.qualifier, self.query = key, ref, field, qualifier, query
        self.member_value, self.link = member_value, link


class _NeedConversion(Exception):
    def __init__(self, key, from_unit, to_unit, context, position):
        self.key, self.from_unit, self.to_unit = key, from_unit, to_unit
        self.context, self.position = context, position


def _uses_authored_units(root):
    from .wiki_unit_declarations import authored_unit_field

    pending = [root]
    while pending:
        node = pending.pop()
        if node["kind"] == "const" and node["value"].get("unit_version"):
            return True
        if node["kind"] != "call":
            continue
        if node["operator"] == "O08" and "unit_version" in node["bindings"]:
            return True
        field = node["bindings"].get("field", {}).get("value", {}).get("value")
        if isinstance(field, str) and authored_unit_field(field):
            return True
        pending.extend((*node["args"], *node["bindings"].values()))
    return False


def _read_key(ref, field, qualifier, query, member_value=None, link=False):
    return json.dumps([ref, field, qualifier, query, member_value, link], sort_keys=True, separators=(",", ":"))


def _point(query):
    return query["id"] if query["kind"] == "occurrence" else f"@query-position:{query['tick']}"


class _QueryFrame:
    def __init__(self, frame, query):
        self.frame, self.point = frame, _point(query)

    def test(self, term):
        return self.frame.test(substitute_condition(term, lambda name: alias_question(self.point, name)))

    def active(self, record):
        return all(self.test(term) for term in record.validity)


def _atom(packet, kind):
    value = packet["value"]
    if kind[0] == "quantity":
        decimal = format(Decimal(value), "f")
        if "unit_pins" in packet:
            from .wiki_unit_declarations import measurement_atom
            return measurement_atom(decimal, kind[1], packet["unit_pins"])
        return {"kind": "quantity", "decimal": decimal, "unit": kind[1]}
    if kind[0] == "ref":
        return {"kind": "ref", "ref": {"id": value, "kind": kind[1]}}
    return {"kind": kind[0], "value": value}


def replay_temporal_expression(snapshot, *, progress=None):
    """Replay only captured inputs. Callers reauthorize historical access."""
    from .wiki_fixed_temporal import FIXED_EXPRESSION_PROFILE
    from .wiki_rule_eligibility import RATING_REGISTRY_V1
    variant = snapshot.get("version"), snapshot.get("profile"), snapshot.get("definition", {}).get("registry")
    units = variant[:2] == (4, AUTHORED_UNIT_PROFILE) and variant[2] in (RATING_REGISTRY_V1, TEMPORAL_REGISTRY_V1)
    fixed = variant == (2, FIXED_EXPRESSION_PROFILE, RATING_REGISTRY_V1) or (units and variant[2] == RATING_REGISTRY_V1)
    progression_capture = variant == (3, PROGRESSION_PROFILE, TEMPORAL_REGISTRY_V1) or (
        units and snapshot["definition"]["purpose"] == "progression")
    if (snapshot.get("kind") != "canonical_temporal_expression_snapshot" or
            not (fixed or units or progression_capture or variant == (1, EXPRESSION_PROFILE, TEMPORAL_REGISTRY_V1))
            or (fixed and snapshot["frame"]["time"]["kind"] != "constraints")
            or progression_capture != (snapshot["definition"]["purpose"] == "progression")):
        raise ValueError("Retain the compatible temporal expression provider.")
    points, constraints, readers = set(), {}, {}
    fixed_reads = {row["key"]: row for row in snapshot.get("fixed_reads", [])} if fixed else {}
    conversions = snapshot["unit_conversions"] if units else {}

    def merge(graph, query):
        def alias(name):
            return alias_question(_point(query), name)
        points.update(alias(name) for name in graph.points)
        for term in graph.constraints:
            constraints.setdefault((alias(term.left), alias(term.right), term.upper), set()).update(term.evidence)

    for position in snapshot["positions"]:
        data = position["graph"]
        merge(SharedPlacement(data["points"], [UpperBound(t["left"], t["right"], t["upper"], tuple(t["evidence"]))
              for t in data["constraints"]]), position["query"])
    for row in snapshot["reads"]:
        captured = row["snapshot"]
        if captured["world"] != snapshot["frame"]["world"] or captured["source_edit"] != snapshot["source_edit"]:
            raise ValueError("Use one captured canonical source for the entire expression.")
        search = fixed and row.get("lookup_search") is True
        graph, reader = prepare_captured_temporal_slot(captured, lookup_search=search)
        merge(graph, captured["query"])
        readers[row["key"]] = reader, row["type"], search
    graph = SharedPlacement(points, [UpperBound(*key, tuple(sorted(refs))) for key, refs in sorted(constraints.items())])
    definition, roles = snapshot["definition"], snapshot["bindings"]
    unknown = {"kind": "unknown", "reason": "Required temporal evidence is unresolved."}

    def scope_query(node):
        operand = node["bindings"]["occurrence"]
        ref = roles[operand["name"]] if operand["kind"] == "role" else operand["value"]["ref"]
        return {"kind": "occurrence", "id": ref["id"]}

    outer = snapshot["frame"]["time"]
    query = ({"kind": "tick", "tick": outer["terms"][0]["tick"]} if outer["kind"] == "constraints" else None)
    progression = definition["purpose"] == "progression"
    governing = (scope_query(definition["expression"]) if progression else query if query is not None else
        scope_query(definition["expression"]) if _scope(definition["expression"]) else None)

    def evaluate(frame):
        conflicts = []
        selected = definition
        if progression and query is not None and not frame.test(UpperBound(_point(governing), _point(query), 0)):
            return RegionalValue("absent", details={"applicability": "outside"})
        candidates = snapshot.get("revision_candidates", [])
        if candidates:
            by_id = {row["id"]: row for row in candidates}
            applicable = []
            for row in candidates:
                lower, upper = _rule_bounds(row["definition"]["effective"]["terms"])
                point = _point(governing)
                if frame.test(UpperBound(ZERO, point, -lower)) and frame.test(UpperBound(point, ZERO, upper)):
                    applicable.append(row)
            superseded = set()
            for row in applicable:
                prior, seen = row.get("supersedes"), set()
                while prior is not None:
                    if prior in seen or prior not in by_id:
                        raise ValueError("Capture a complete acyclic revision lineage.")
                    seen.add(prior)
                    superseded.add(prior)
                    prior = by_id[prior].get("supersedes")
            surviving = [row for row in applicable if row["id"] not in superseded]
            if not surviving:
                return RegionalValue("absent", details={"applicability": "outside"})
            if len(surviving) != 1:
                return RegionalValue("conflict", evidence=tuple(row["id"] for row in surviving),
                                     details={"applicability": "undetermined"})
            selected = surviving[0]["definition"]
        lower, upper = _rule_bounds(selected["effective"]["terms"])

        def expression(node, position):
            lookups = []
            def scoped(child):
                if not _scope(child):
                    return None
                value, reasons, dependencies = expression(child["args"][0], scope_query(child))
                refs = [item for reason in reasons for item in reason["evidence"]]
                return value, refs, reasons, dependencies

            def read(ref, field, qualifier, member_value=None, link=False):
                if position is None:
                    return [unknown], [], {"subject": ref, "field": field, "qualifier": qualifier, "query": None}
                key = _read_key(ref, field, qualifier, position, member_value, link)
                if key in fixed_reads:
                    captured = fixed_reads[key]
                    return captured["values"], captured["evidence"], captured["dependency"]
                if key not in readers:
                    raise _NeedRead(key, ref, field, qualifier, position, member_value, link)
                reader, kind, search = readers[key]
                value = reader(_QueryFrame(frame, position))
                refs = [{"id": identity, "kind": "temporal_evidence"} for identity in value.evidence]
                if value.state == "conflict":
                    conflicts.append(key)
                atom = _atom(json.loads(value.value_json), kind) if value.state == "value" else unknown
                dependency = {"subject": ref, "field": field, "qualifier": qualifier, "query": position,
                              "evidence": list(value.evidence), "temporal": True, "empty": value.state == "absent"}
                if link:
                    dependency["member_value"] = member_value
                    if search:
                        dependency["search_disposition"] = "searched_no_match" if value.state == "absent" else "uncertain" if value.state != "value" else "matching_candidates"
                        dependency["closure"] = "caller_lookup_certificate"
                return ([] if link and value.state == "absent" else [atom]), refs, dependency

            def lookup(ref, field, qualifier, target):
                if target["kind"] == "unknown":
                    return [unknown], [], {"subject": ref, "field": field, "qualifier": qualifier, "query": position}
                member = target["ref"]["id"] if snapshot["field_catalog"][field]["many"] else None
                return read(ref, field, qualifier, member, True)
            def audit_lookup(clause, subject, qualifier, target, values, certificate):
                lookups.append({"clause": clause["clause"], "subject": subject,
                    "field": clause["bindings"]["field"]["value"]["value"], "qualifier": qualifier,
                    "target": target, "query": position,
                    "search_disposition": "matching" if target in values else "uncertain" if any(value["kind"] == "unknown" for value in values) else "searched_no_match",
                    "coverage_operand": clause["bindings"]["coverage"], "coverage_evaluated": certificate is not None,
                    "coverage": certificate})
            def conversion(source, target, scope):
                if position is None:
                    return {"state": "undetermined"}
                from_unit, to_unit = source["unit_version"], target["unit_version"]
                identities = sorted(ref["id"] for ref in scope)
                key = json.dumps([from_unit, to_unit, identities, position], sort_keys=True, separators=(",", ":"))
                if key not in conversions:
                    raise _NeedConversion(key, from_unit, to_unit, identities, position)
                return conversions[key]

            result = evaluate_expression(node, roles, read, scoped_evaluation=scoped, lookup=lookup,
                lookup_audit=audit_lookup if fixed else None, capture_conversion=conversion if units else None)
            if fixed:
                lookup_traces.extend(lookups)
            return result

        if governing is None:
            applies = lower == 0 and upper == MAX_CLOCK
            if not applies:
                return RegionalValue("undetermined", details={"applicability": "undetermined"})
        else:
            point = _point(governing)
            applies = frame.test(UpperBound(ZERO, point, -lower)) and frame.test(UpperBound(point, ZERO, upper))
            if not applies:
                return RegionalValue("absent", details={"applicability": "outside"})
        lookup_traces = []
        root = selected["expression"]
        if progression:
            qualified, reasons, dependencies = expression(root["bindings"]["qualification"], governing)
            if qualified != {"kind": "boolean", "value": True}:
                applicability = "outside" if qualified == {"kind": "boolean", "value": False} else "undetermined"
                evidence = tuple(sorted({ref["id"] for reason in reasons for ref in reason["evidence"]}))
                return RegionalValue("absent" if applicability == "outside" else "undetermined", evidence=evidence,
                    details={"applicability": applicability, "reasons": reasons, "dependencies": dependencies,
                        "conditions": [_term(term) for term in frame.conditions], "conflicts": conflicts})
            value, outputs, reads = expression(root["args"][0], governing)
            reasons.extend(outputs)
            dependencies.extend(reads)
        else:
            value, reasons, dependencies = expression(root, query)
        evidence = tuple(sorted({ref["id"] for reason in reasons for ref in reason["evidence"]}))
        details = {"applicability": "applies", "conditions": [_term(term) for term in frame.conditions],
                   "reasons": reasons, "dependencies": dependencies, "conflicts": conflicts}
        if fixed:
            details["lookups"] = lookup_traces
        if conflicts:
            return RegionalValue("conflict", evidence=evidence, details=details)
        return (RegionalValue("undetermined", evidence=evidence, details=details) if value["kind"] == "unknown" else
                RegionalValue("value", json.dumps(value, sort_keys=True, separators=(",", ":")), evidence, details))

    result = evaluate_regions(graph, evaluate, progress=progress)
    applicability = {row.value.details["applicability"] for row in result.alternatives if row.value.details}
    diagnostics = [row.value.details for row in result.alternatives if row.value.details and "reasons" in row.value.details]
    # A contradictory graph reaches no expression leaf; this is not outside.
    applies = next(iter(applicability)) if len(applicability) == 1 else "undetermined"
    return result, applies, diagnostics


@candidate_check
@bounded_temporal_profile
def temporal_operational_result(world_id, account_id, definition, bindings, frame, revisions, *, revision_candidates=(), fixed_registry=False):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            terms = frame["time"].get("terms", [])
            if (frame["world"] != str(world_id) or frame["branch"] != str(world_id)
                    or frame["perspective"] != {"kind": "canon"}
                    or (frame["time"]["kind"] != "undefined" and
                        (len(terms) != 1 or terms[0]["kind"] != "exact"))):
                reject("INVALID_TEMPORAL_FRAME", "Use this world's canonical undefined or exact frame.")
            wiki = WikiWorld.objects.get(pk=world_id)
            if wiki.edit_counter != frame["source_edit"]:
                raise CgsError(409, "STALE_WIKI", "Reopen the current temporal source.")
            from .wiki_fixed_temporal import FIXED_EXPRESSION_PROFILE, capture_numeric_read, slot_has_history
            if fixed_registry:
                from .wiki_operational_rules import validate_operational_definition
                from .wiki_rule_eligibility import RATING_REGISTRY_V1
                if definition["registry"] != RATING_REGISTRY_V1 or frame["time"]["kind"] != "constraints" or revision_candidates:
                    reject("INVALID_FIXED_RULE_PROVIDER", "Retain the stored exact-time registry and governing revision.")
                validate_operational_definition(wiki, definition)
            else:
                validate_temporal_definition(wiki, definition)
            for candidate in revision_candidates:
                validate_temporal_definition(wiki, candidate["definition"])
                if candidate["definition"]["roles"] != definition["roles"]:
                    reject("INCOMPATIBLE_TEMPORAL_ROLES", "Keep the saved check's explicitly bound roles compatible across its revision lineage.")
            if set(bindings) != set(definition["roles"]) or any(bindings[key]["kind"] != kind for key, kind in definition["roles"].items()):
                reject("INVALID_RULE_BINDING", "Bind every declared role with its declared type.")
            for ref in bindings.values():
                if ref["kind"] == "occurrence":
                    if not WikiEvent.objects.filter(wiki=wiki, pk=ref["id"]).exclude(node_kind="group").exists():
                        raise resource_unavailable()
                elif entry_for(wiki, ref["id"]).kind not in entry_kinds(ref["kind"]):
                    raise resource_unavailable()
            visible = temporal_visible_source(world_id, frame["source_edit"], nested=nested)
            progression = definition["purpose"] == "progression"
            snapshot = {"kind": "canonical_temporal_expression_snapshot", "version": 3 if progression else 2 if fixed_registry else 1,
                "profile": PROGRESSION_PROFILE if progression else FIXED_EXPRESSION_PROFILE if fixed_registry else EXPRESSION_PROFILE,
                "source_edit": visible, "definition": definition, "bindings": bindings, "frame": frame, "reads": [], "positions": [],
                "revision_candidates": list(revision_candidates), "field_catalog": {}}
            if fixed_registry:
                snapshot["fixed_reads"] = []
            if any(_uses_authored_units(item["expression"]) for item in
                    [definition, *(row["definition"] for row in revision_candidates)]):
                snapshot.update(version=4, profile=AUTHORED_UNIT_PROFILE, unit_conversions={})
            snapshot = json.loads(json.dumps(snapshot))
            from .wiki_temporal_work import temporal_continuation
            cache = temporal_continuation()
            # Capture even scopes whose child is constant: their occurrence and
            # governing applicability still need source-backed placement.
            queries, pending = {}, [definition["expression"], *(row["definition"]["expression"] for row in revision_candidates)]
            while pending:
                node = pending.pop()
                if _scope(node):
                    operand = node["bindings"]["occurrence"]
                    ref = bindings[operand["name"]] if operand["kind"] == "role" else operand["value"]["ref"]
                    queries[ref["id"]] = {"kind": "occurrence", "id": ref["id"]}
                if node["kind"] == "call":
                    if node["operator"] in ("O02", "O07"):
                        key = node["bindings"]["field"]["value"]["value"]
                        snapshot["field_catalog"][key] = {"many": FIELDS[key].many}
                    pending.extend((*node["args"], *node["bindings"].values()))
            if cache is not None:
                cache.bind({"principal": str(account_id), "snapshot": snapshot, "revisions": revisions})
            cached = cache.inventory() if cache is not None else None
            if frame["time"]["kind"] == "constraints":
                tick = frame["time"]["terms"][0]["tick"]
                queries[f"tick:{tick}"] = {"kind": "tick", "tick": tick}
            for query in (() if cached is not None else queries.values()):
                occurrence = query.get("id")
                points, terms, events, orders, _ = capture_temporal_position_graph(wiki, visible,
                    {occurrence} if occurrence else set(), tick=query.get("tick"), occurrence_id=occurrence)
                snapshot["positions"].append({"query": query, "graph": SharedPlacement(points, terms).snapshot(),
                    "events": [{"id": str(row.pk), **_row_data(row, ("name", "date_precision", "tick", "start_tick", "end_tick", "requires_exact_date"))} for row in events],
                    "orders": [{"id": str(row.pk), "source_id": str(row.source_id)} for row in orders.values()]})
            if cached is not None:
                snapshot = cached
            elif cache is not None:
                cache.capture_inventory(snapshot)
            while True:
                charge_nodes()
                try:
                    resolution, applicability, diagnostics = replay_temporal_expression(snapshot,
                        progress=cache.progress() if cache is not None else None)
                    break
                except _NeedConversion as needed:
                    from .wiki_unit_conversions import capture_conversion
                    if len(snapshot["unit_conversions"]) >= MAX_READS:
                        raise TemporalProfileExceeded("temporal unit conversions")
                    position = needed.position if needed.position["kind"] == "tick" else {
                        "kind": "event", "event_id": needed.position["id"]}
                    snapshot["unit_conversions"][needed.key] = capture_conversion(wiki, visible, needed.from_unit,
                        needed.to_unit, needed.context, position)
                    if cache is not None:
                        cache.capture_inventory(snapshot)
                except _NeedRead as needed:
                    from .wiki_unit_declarations import authored_unit_field
                    if len(snapshot["reads"]) + len(snapshot.get("fixed_reads", [])) >= MAX_READS:
                        raise TemporalProfileExceeded("temporal expression reads")
                    kind = (("quantity", needed.qualifier["id"]) if authored_unit_field(needed.field) else
                        field_type(needed.ref["kind"], needed.field,
                            ("ref", needed.qualifier["kind"]) if needed.qualifier else None, needed.link))
                    entry = entry_for(wiki, needed.ref["id"])
                    if fixed_registry and not slot_has_history(wiki, entry, needed.field, needed.qualifier["id"] if needed.qualifier else None, tick=needed.query.get("tick")):
                        values, evidence, dependency = capture_numeric_read(entry, needed.ref, needed.field, needed.qualifier, needed.query["tick"])
                        snapshot["fixed_reads"].append({"key": needed.key, "values": values, "evidence": evidence, "dependency": dependency,
                            "search_disposition": "uncertain" if any(value["kind"] == "unknown" for value in values) else "searched"})
                    else:
                        _, captured = read_author_inherited_temporal_slot(world_id, account_id, needed.ref["id"], needed.field,
                            source_edit=frame["source_edit"], qualifier_id=needed.qualifier["id"] if needed.qualifier else None,
                            tick=needed.query.get("tick"), occurrence_id=needed.query.get("id"), member_value=needed.member_value)
                        snapshot["reads"].append({"key": needed.key, "type": list(kind), "snapshot": captured,
                            **({"lookup_search": True} if fixed_registry and needed.link else {})})
                    if cache is not None:
                        cache.capture_inventory(snapshot)
            requirements = {(row["code"], row["event_id"]) for position in snapshot["positions"]
                            for row in outstanding_exact_dates(position["events"])}
            requirements.update((row["code"], row["event_id"]) for read in snapshot["reads"]
                                for row in read["snapshot"]["outstanding_requirements"])
            snapshot["outstanding_requirements"] = [{"code": code, "event_id": identity} for code, identity in sorted(requirements)]
            retain_output(snapshot)
            if WikiWorld.objects.get(pk=world_id).edit_counter != frame["source_edit"]:
                raise CgsError(409, "STALE_WIKI", "The temporal expression source changed while it was read.")
            snapshot["frame"]["source_edit"] = visible
            projected = _project(snapshot, resolution, applicability, diagnostics, revisions)
            if cache is not None:
                cache.store("capture", projected[1][0])
            return projected


def _project(snapshot, resolution, applicability, diagnostics, revisions):
    snapshot["regions"] = [{"conditions": [_term(term) for term in leaf.conditions], "state": leaf.value.state,
        "value": json.loads(leaf.value.value_json) if leaf.value.value_json is not None else None,
        "evidence": list(leaf.value.evidence)} for leaf in resolution.alternatives]
    snapshot["diagnostics"] = diagnostics
    value = json.loads(resolution.value_json) if resolution.state == "value" else {
        "kind": "unknown", "reason": "Conflicting temporal evidence." if resolution.state == "conflict" else "Required temporal evidence is unresolved."}
    identity = str(uuid5(NAMESPACE_URL, json.dumps(snapshot, sort_keys=True, separators=(",", ":"))))
    evidence = [{"id": identity, "kind": "temporal_snapshot"}]
    code = ("PROGRESSION_OUTSIDE" if snapshot["definition"]["purpose"] == "progression" and applicability == "outside" else
            "TEMPORAL_INPUT_CONFLICT" if resolution.state == "conflict" else
            "TEMPORAL_CONDITIONAL_CONFLICT" if any(leaf.value.state == "conflict" for leaf in resolution.alternatives) else
            "TEMPORAL_VALUE_PROVEN" if resolution.state == "value" else "TEMPORAL_VALUE_UNDETERMINED")
    clause = snapshot["definition"]["expression"].get("clause")
    reasons = [{"id": str(uuid5(NAMESPACE_URL, identity + code)), "clause": clause, "code": code,
                "actual": value, "expected": None, "evidence": evidence, "parents": []}]
    result = {"kind": "result", "version": 1, "frame": snapshot["frame"], "revisions": list(revisions),
        "applicability": applicability, "computation": "complete",
        "outcome": {"type": operational_domain(snapshot["definition"]["purpose"]), "value": value} if applicability != "outside" else None,
        "reasons": reasons, "effects": [], "coverage": "complete",
        "outstanding": [f"{row['code']}: {row['event_id']}" for row in snapshot["outstanding_requirements"]],
        "visible_dependencies": evidence}
    dependencies = list({json.dumps(row, sort_keys=True): row for diagnostic in diagnostics for row in diagnostic["dependencies"]}.values())
    return result, [{"id": identity, **snapshot}], dependencies
