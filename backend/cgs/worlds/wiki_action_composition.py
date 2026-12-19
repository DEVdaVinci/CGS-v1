"""Typed ordered proposals over a private working frame; never a Wiki writer."""

from decimal import Decimal, DecimalException, Inexact, localcontext
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import connection, transaction

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiLearnedAbility, WikiWorld
from .wiki import at_tick, entry_for, typed_assertion, wiki_access
from .wiki_expressions import UNITS, InvalidExpression, UnsupportedCalculation, compatible, evaluate_expression, signature, validate_expression
from .wiki_operational_rules import entry_kinds, field_type
from .wiki_records import effective_values
from .wiki_schema import ENTITY_KINDS, FIELDS, MAX_CLOCK, PHYSICAL
from .wiki_work_budget import charge_nodes


def literal(kind, **values):
    return {"kind": "const", "value": {"kind": kind, **values}}


def quantity(amount, unit, unit_version=None, unit_label=None):
    return {"kind": "quantity", "decimal": format(Decimal(amount), "f"), "unit": unit,
        **({"unit_version": unit_version} if unit_version else {}), **({"unit_label": unit_label} if unit_label else {})}


def ref_value(ref):
    return {"kind": "ref", "ref": ref}


def text_operand(node):
    if node.get("kind") != "const" or node["value"].get("kind") != "text":
        raise InvalidExpression("Choose a literal field key.")
    return node["value"]["value"]


def slot_type(node, subject_kind, qualifier, link=False):
    key = text_operand(node["bindings"]["field"])
    if key in ("resource_amount", "movement_amount"):
        if (link or not set(entry_kinds(subject_kind)) <= set(FIELDS[key].kinds)
                or qualifier != ("ref", "resource")):
            raise InvalidExpression("Choose a resource amount slot and its resource qualifier.")
        source = node["bindings"].get("qualifier", {})
        if source.get("kind") != "const" or source["value"].get("kind") != "ref":
            raise InvalidExpression("Resource slots require a pinned resource identity for their unit.")
        return "quantity", source["value"]["ref"]["id"]
    return field_type(subject_kind, key, qualifier, link)


def operands(node):
    """Expand only the legacy implicit holder operands, without rewriting storage."""
    bindings = dict(node["bindings"])
    op = node["operator"]
    if op == "O16":
        bindings.setdefault("payer", {"kind": "role", "name": "holder"})
    elif op in ("O21", "O22"):
        bindings.setdefault("subject", {"kind": "role", "name": "holder"})
    return bindings


def compile_action(definition, *, input_types=None, special_type=None, effect_call=None):
    roles = definition["roles"] if input_types is None else input_types
    if ((input_types is None and (roles.get("holder") != "character" or any(kind not in (*ENTITY_KINDS, "character") for kind in roles.values())))
            or definition.get("result_domain") != "proposed_effects" or (definition.get("stages") and input_types is None)):
        raise InvalidExpression("Declare typed roles, a character holder and proposed effects.")

    def pure(node):
        return validate_expression(node, field_type, roles, typed_read=slot_type, special_type=special_type,
            authored_conversions=True)

    def subject(node):
        kind = pure(node)
        if kind[0] != "ref":
            raise InvalidExpression("Choose a typed subject reference.")
        return kind[1]

    def visit(node):
        if node.get("kind") != "call":
            raise InvalidExpression("An effect group must contain operations.")
        op, args, bindings = node["operator"], node["args"], operands(node)
        if op == "O24" and effect_call is not None:
            effect_call(node, pure)
            return
        if op == "O23" and not bindings:
            for child in args:
                visit(child)
            return
        if op == "O15" and len(args) == 3 and not bindings:
            if pure(args[0]) != ("boolean", None):
                raise InvalidExpression("An effect choice requires a Boolean condition.")
            visit(args[1])
            visit(args[2])
            return
        if args:
            raise InvalidExpression("Use named typed operands for each operation.")
        if op == "O16" and set(bindings) == {"payer", "resource", "amount"}:
            payer = subject(bindings["payer"])
            resource = bindings["resource"]
            if resource.get("kind") != "const" or pure(resource) != ("ref", "resource"):
                raise InvalidExpression("Choose a pinned resource for its quantity unit.")
            if not set(entry_kinds(payer)) <= set(FIELDS["resource_amount"].kinds):
                raise InvalidExpression("The payer has no supported resource balance slot.")
            if pure(bindings["amount"]) != ("quantity", resource["value"]["ref"]["id"]):
                raise InvalidExpression("Cost amount must use the selected resource's unit.")
            if bindings["amount"]["kind"] == "const" and Decimal(bindings["amount"]["value"]["decimal"]) < 0:
                raise InvalidExpression("Cost cannot be negative.")
            return
        if op in ("O17", "O18") and {"subject", "field", "value" if op == "O17" else "delta"} <= bindings.keys() and not bindings.keys() - {"subject", "field", "value", "delta", "qualifier"}:
            if ("delta" in bindings) != (op == "O18") or ("value" in bindings) != (op == "O17"):
                raise InvalidExpression("Choose a value for set or a signed delta for adjust.")
            kind = subject(bindings["subject"])
            key = text_operand(bindings["field"])
            field = FIELDS.get(key)
            if field is None or field.initial_only or field.value_kind == "reference":
                raise InvalidExpression("Choose a mutable value field; use a link operation for relationships.")
            if op == "O17" and field.section != PHYSICAL:
                raise InvalidExpression("Set value requires a physical field, not an observation or editorial record.")
            qualifier = pure(bindings["qualifier"]) if "qualifier" in bindings else None
            target = slot_type({"bindings": bindings}, kind, qualifier)
            value_type = pure(bindings["value" if op == "O17" else "delta"])
            if not compatible(target, value_type) or (op == "O18" and target[0] != "quantity"):
                raise InvalidExpression("Value and field must have compatible types and units.")
            return
        if op in ("O19", "O20") and {"source", "relation", "target"} <= bindings.keys() and not bindings.keys() - {"source", "relation", "target", "qualifier", "coverage"}:
            source, target = subject(bindings["source"]), subject(bindings["target"])
            field = FIELDS.get(text_operand(bindings["relation"]))
            if (field is None or not field.target_kinds or field.initial_only
                    or not set(entry_kinds(source)) <= set(field.kinds)
                    or not set(entry_kinds(target)) <= set(field.target_kinds)):
                raise InvalidExpression("Choose a relationship with compatible source and target types.")
            qualifier = pure(bindings["qualifier"]) if "qualifier" in bindings else None
            if (qualifier and qualifier != ("ref", field.qualifier_kind)) or (field.qualifier_required and not qualifier):
                raise InvalidExpression("Choose the relationship's required typed qualifier.")
            if "coverage" in bindings and pure(bindings["coverage"]) != ("boolean", None):
                raise InvalidExpression("History coverage must be Boolean.")
            return
        if op == "O21" and set(bindings) in ({"subject", "destination"}, {"subject", "destination", "connection", "reverse"}):
            field_type(subject(bindings["subject"]), "located_in", None)
            if pure(bindings["destination"]) != ("ref", "place"):
                raise InvalidExpression("Movement requires a place destination.")
            if "connection" in bindings:
                identity = text_operand(bindings["connection"])
                try:
                    if str(UUID(identity)) != identity:
                        raise ValueError
                except (ValueError, TypeError, AttributeError):
                    raise InvalidExpression("Choose a measured connection.") from None
                if bindings["reverse"]["kind"] != "const" or pure(bindings["reverse"]) != ("boolean", None):
                    raise InvalidExpression("Choose a traversal direction.")
            return
        if op == "O22" and bindings.keys() - {"contributor", "combination"} in (
                {"subject", "status", "duration"}, {"subject", "status", "start", "end"}):
            subject(bindings["subject"])
            if "contributor" in bindings or "combination" in bindings:
                if (not {"combination", "contributor"} <= bindings.keys()
                        or text_operand(bindings["combination"]) != "any_active"
                        or pure(bindings["contributor"]) != ("ref", "item")):
                    raise InvalidExpression("Choose a supplying item and the any-active status policy together.")
            if pure(bindings["status"]) != ("ref", "status_def") or any(
                    pure(bindings[key]) != ("quantity", "tick") for key in ("start", "end", "duration") if key in bindings):
                raise InvalidExpression("A bounded status requires a status reference and tick quantities.")
            if "duration" in bindings and bindings["duration"]["kind"] == "const":
                amount = Decimal(bindings["duration"]["value"]["decimal"])
                if not 1 <= amount <= MAX_CLOCK or amount != amount.to_integral_value():
                    raise InvalidExpression("Status duration must be a positive whole number of ticks.")
            return
        raise InvalidExpression("Unsupported effect operator or operands.")

    # One bound covers effects and all embedded expressions together.
    pending, count, clauses = [(definition["expression"], 0)], 0, set()
    while pending:
        node, depth = pending.pop()
        charge_nodes()
        count += 1
        if count > 512 or depth > 32:
            raise InvalidExpression("Composition exceeds 512 nodes or depth 32.")
        if node["kind"] == "call":
            if node["clause"] in clauses:
                raise InvalidExpression("Each expression occurrence requires its own stable clause identity.")
            clauses.add(node["clause"])
            pending.extend((child, depth + 1) for child in (*node["args"], *node["bindings"].values()))
    try:
        visit(definition["expression"])
    except (KeyError, TypeError) as error:
        raise InvalidExpression("Provide every typed operation operand.") from error
    return definition["expression"]["clause"]


def validate_action(wiki, definition):
    from .wiki_unit_conversions import authorize_unit_operand

    if definition.get("format_version") == 2:
        from .wiki_mechanisms import MechanismCompiler, nodes, roots
        for root in roots(definition):
            for node in nodes(root):
                authorize_unit_operand(wiki, node)
        compiler = MechanismCompiler(wiki)
        return compiler, compiler.definition(definition)
    compile_action(definition)
    entry_for(wiki, definition["entry"], "ability")
    pending = [definition["expression"]]
    while pending:
        node = pending.pop()
        authorize_unit_operand(wiki, node)
        if node["kind"] == "const" and node["value"]["kind"] == "ref":
            ref = node["value"]["ref"]
            if entry_for(wiki, ref["id"]).kind not in entry_kinds(ref["kind"]):
                raise InvalidExpression("Choose a reference of its declared type in this Wiki.")
        if node["kind"] == "call":
            pending.extend((*node["args"], *node["bindings"].values()))


def add_status_interval(existing, interval, clause):
    start, end, policy = interval
    for old_start, old_end, old_policy in existing:
        if start < old_end and old_start < end and not (policy == old_policy == "any_active"):
            raise IncompleteProposal("STATUS_STACKING_POLICY_REQUIRED", clause, True)
    existing.append(interval)


class IncompleteProposal(Exception):
    def __init__(self, code, clause, unresolved=False):
        self.code, self.clause, self.unresolved = code, clause, unresolved


class WorkingFrame:
    def __init__(self, wiki, bindings, tick, *, describe_conditional_values=False):
        self.wiki, self.bindings, self.tick = wiki, bindings, tick
        self.cache, self.writes, self.effects, self.reasons, self.dependencies = {}, {}, [], [], []
        self.current_clause = None
        self.actual, self.expected, self.evidence = None, None, []
        self.status_intervals = {}
        self.special_value, self.invoke = None, None
        self.authorized_payer_id = bindings.get("holder", {}).get("id")
        self.write_log = []
        self.read_hook = None
        self.lookup_hook = None
        self.temporal_guard = False
        self.describe_conditional_values = describe_conditional_values
        self.conditional_literal = None

    def entry_for(self, identity, kind=None):
        return entry_for(self.wiki, identity, kind)

    @staticmethod
    def key(subject, field, qualifier):
        return subject["id"], field, qualifier["id"] if qualifier else None

    def read(self, subject, field, qualifier):
        key = self.key(subject, field, qualifier)
        if key not in self.cache:
            entry = self.entry_for(subject["id"])
            if self.temporal_guard:
                from .wiki_fixed_temporal import NeedsJointFrameRead, slot_has_history
                if slot_has_history(self.wiki, entry, field, qualifier["id"] if qualifier else None, tick=self.tick):
                    raise NeedsJointFrameRead()
            from .wiki_unit_declarations import authored_unit_field
            if authored_unit_field(field):
                from .wiki_fixed_temporal import capture_numeric_read
                atoms, captured, _ = capture_numeric_read(entry, subject, field, qualifier, self.tick)
                self.cache[key] = atoms, [{"id": item["id"], "kind": "assertion"} for item in captured]
            else:
                facts = at_tick(WikiAssertion.objects.filter(entry=entry), self.tick)
                rows = [row for row in effective_values(entry, facts, self.tick, evidence_field=field)
                        if row["field"] == field and row.get("qualifier_id") == key[2]]
                ids = sorted({identity for row in rows for identity in row.get("assertion_ids", [])})
                evidence = [{"id": identity, "kind": "assertion"} for identity in ids]
                atoms = []
                descriptor = FIELDS[field]
                for row in rows:
                    if row["state"] != "value":
                        continue
                    if descriptor.value_kind == "reference":
                        target = self.entry_for(row["value"])
                        atom = ref_value({"id": str(target.pk), "kind": descriptor.target_kind or target.kind})
                    elif descriptor.value_kind in ("integer", "decimal"):
                        unit = qualifier["id"] if field in ("resource_amount", "movement_amount") else field_type(subject["kind"], field,
                            ("ref", qualifier["kind"]) if qualifier else None)[1]
                        atom = quantity(row["value"], unit)
                    else:
                        atom = {"kind": "text", "value": row["value"]}
                    if atom not in atoms:
                        atoms.append(atom)
                # Unknown/conflict rows must not disappear beside a known candidate.
                if any(row["state"] == "conflict" or (row["state"] != "value" and row.get("assertion_ids")) for row in rows):
                    atoms.append({"kind": "unknown", "reason": "The field contains unresolved evidence."})
                self.cache[key] = atoms, evidence
        atoms, evidence = self.cache[key]
        if self.read_hook is not None:
            self.read_hook(key, atoms)
        dependency = {"subject": subject, "field": field, "qualifier": qualifier, "tick": self.tick,
                      "evidence": [item["id"] for item in evidence], "absent": not atoms}
        return list(atoms), evidence, dependency

    def expression_read(self, subject, field, qualifier):
        atoms, evidence, dependency = self.read(subject, field, qualifier)
        if field == "assigned_status" and dependency:
            for (owner, status), intervals in self.status_intervals.items():
                if owner == subject["id"] and any(start <= self.tick < end for start, end, _ in intervals):
                    atom = ref_value({"id": status, "kind": "status_def"})
                    if atom not in atoms:
                        atoms.append(atom)
        return atoms, evidence, dependency

    def capture_unit_conversion(self, source, target, context):
        from .wiki_temporal_source import temporal_visible_source
        from .wiki_unit_conversions import capture_conversion

        visible = temporal_visible_source(self.wiki.pk, self.wiki.edit_counter, nested=connection.in_atomic_block)
        return capture_conversion(self.wiki, visible, source["unit_version"], target["unit_version"],
            [ref["id"] for ref in context], {"kind": "tick", "tick": self.tick})

    def value(self, node, *, output=None, unresolved_output_units=False):
        value, reasons, dependencies = evaluate_expression(node, self.bindings, self.expression_read,
            special_value=self.special_value, lookup_audit=self.lookup_hook, capture_conversion=self.capture_unit_conversion,
            describe_conditional_values=self.describe_conditional_values,
            conditional_literal=self.conditional_literal, unresolved_output_units=unresolved_output_units)
        if output is not None:
            for reason in reasons:
                if reason["code"] == "CONDITIONAL_VALUE_ALTERNATIVES" and not any(
                        atom == {"kind": "text", "value": "output"} for atom in reason["actual"]["members"][::2]):
                    reason["actual"]["members"].extend((
                        {"kind": "text", "value": "output"}, {"kind": "text", "value": output},
                    ))
        self.reasons.extend(reasons)
        self.dependencies.extend(dependencies)
        return value

    def one(self, subject, field, qualifier, clause, code="INPUT_UNRESOLVED"):
        atoms, evidence, dependency = self.read(subject, field, qualifier)
        self.dependencies.append(dependency)
        if len(atoms) != 1 or atoms[0]["kind"] == "unknown":
            raise IncompleteProposal(code, clause, True)
        return atoms[0], evidence

    def traversal(self, subject, connection):
        from .wiki_layouts import traversal_snapshot
        return traversal_snapshot(self.wiki, subject, connection, self.tick)

    def traverse(self, subject, origin, destination, arguments, clause):
        route = self.traversal(subject["id"], arguments["connection"]["value"])
        if route is None:
            raise IncompleteProposal("POSITION_UNRESOLVED", clause, True)
        if route.get("inactive"):
            raise IncompleteProposal("CONNECTION_INACTIVE", clause)
        reverse = arguments["reverse"]["value"]
        if reverse and not route["bidirectional"]:
            raise IncompleteProposal("CONNECTION_ONE_WAY", clause)
        start, end = (route["to"], route["from"]) if reverse else (route["from"], route["to"])
        if not start or not end:
            raise IncompleteProposal("ENDPOINT_UNRESOLVED", clause, True)
        if start["place_id"] != origin["id"] or end["place_id"] != destination["id"]:
            raise IncompleteProposal("CONNECTION_MISMATCH", clause)
        previous = next((e["arguments"] for e in reversed(self.effects) if e["operator"] == "O21"
            and e["arguments"]["subject"]["ref"]["id"] == subject["id"]), None)
        if previous is not None:
            if "arrival_point" not in previous:
                raise IncompleteProposal("POSITION_UNRESOLVED", clause, True)
            if previous["arrival_point"]["ref"]["id"] != start["id"]:
                raise IncompleteProposal("POSITION_MISMATCH", clause)
            arguments["position"] = previous["position"]
        else:
            if route.get("position_occurrence_changed"):
                raise IncompleteProposal("POSITION_OCCURRENCE_CHANGED", clause, True)
            observed = route["position"]
            if not observed or observed["location"] != self.evidence:
                raise IncompleteProposal("POSITION_UNRESOLVED", clause, True)
            if observed["point"]["id"] != start["id"] or observed["point"]["layout_id"] != start["layout_id"]:
                raise IncompleteProposal("POSITION_MISMATCH", clause)
            if any(observed["point"][key] != start[key] for key in ("x_cm", "y_cm")):
                raise IncompleteProposal("POSITION_UNRESOLVED", clause, True)
            arguments["position"] = ref_value({"kind": "position", "id": observed["id"]})
            arguments["position_source"] = ref_value({"kind": "source", "id": observed["source"]})
            if observed["occurrence"]:
                arguments["occurrence"] = ref_value({"kind": "event", "id": observed["occurrence"]})
        self.evidence = [*self.evidence, arguments["position"]["ref"]]
        arguments["bidirectional"] = {"kind": "boolean", "value": route["bidirectional"]}
        arguments["connection_name"] = {"kind": "text", "value": route["name"]}
        for key in ("from_tick", "until_tick", "length_cm"):
            if route[key] is not None:
                arguments[key] = quantity(route[key], "cm" if key == "length_cm" else "tick")
        for prefix, point in (("departure_", start), ("arrival_", end)):
            arguments[prefix + "point"] = ref_value({"kind": "waypoint", "id": point["id"]})
            arguments[prefix + "layout"] = ref_value({"kind": "layout", "id": point["layout_id"]})
            arguments[prefix + "name"] = {"kind": "text", "value": point["name"]}
            arguments[prefix + "frame"] = quantity(point["from_tick"], "tick")
            for key in ("x", "y", "left", "top", "width", "height"):
                arguments[prefix + key] = quantity(point[key + "_cm"], "cm")

    def write(self, subject, field, qualifier, atoms, mode, clause):
        key = self.key(subject, field, qualifier)
        previous = self.writes.get(key)
        if previous and (mode == "set" or previous == "set"):
            raise IncompleteProposal("AMBIGUOUS_WORKING_WRITE", clause)
        self.writes[key] = mode
        self.write_log.append(key)
        _, evidence, _ = self.read(subject, field, qualifier)
        self.cache[key] = atoms, evidence

    def validate_value(self, subject, field, qualifier, value):
        entry = self.entry_for(subject["id"])
        descriptor = FIELDS[field]
        if value["kind"] == "quantity":
            amount = Decimal(value["decimal"])
            unit = qualifier["id"] if field in ("resource_amount", "movement_amount") else field_type(subject["kind"], field,
                    ("ref", qualifier["kind"]) if qualifier else None)[1]
            if value["unit"] != unit:
                amount = amount * UNITS[value["unit"]][1] / UNITS[unit][1]
            if descriptor.value_kind == "integer":
                if amount != amount.to_integral_value():
                    raise InvalidExpression("Integer slots cannot contain fractional quantities.")
                raw = int(amount)
            else:
                raw = format(amount, "f")
            atom = quantity(amount, unit, value.get("unit_version"), value.get("unit_label"))
        elif value["kind"] == "ref":
            raw, atom = value["ref"]["id"], value
        else:
            raw, atom = value["value"], value
        self.validate_raw(entry, field, raw, qualifier)
        return atom

    def validate_raw(self, entry, field, raw, qualifier):
        typed_assertion(entry, field, raw, qualifier["id"] if qualifier else None, tick=self.tick)

    def cycle(self, subject, field, qualifier, target):
        if not (FIELDS[field].acyclic or field == "located_in"):
            return False
        pending, seen = [target], set()
        while pending:
            charge_nodes()
            current = pending.pop()
            if current["id"] == subject["id"]:
                return True
            if current["id"] in seen:
                continue
            seen.add(current["id"])
            related_fields = ("parent_goal", "shared_parent_goal") if field in ("parent_goal", "shared_parent_goal") else (field,)
            atoms = []
            for related_field in related_fields:
                related_atoms, _, dependency = self.read(current, related_field, qualifier)
                self.dependencies.append(dependency)
                atoms.extend(related_atoms)
            if any(atom["kind"] == "unknown" for atom in atoms):
                raise IncompleteProposal("RELATIONSHIP_HISTORY_UNRESOLVED", None, True)
            pending.extend(atom["ref"] for atom in atoms if atom["kind"] == "ref")
        return False

    def run(self, node, stage):
        charge_nodes()
        op, clause, bindings = node["operator"], node["clause"], operands(node)
        self.current_clause = clause
        self.actual, self.expected, self.evidence = None, None, []
        if op == "O24" and self.invoke is not None:
            self.invoke(node, stage)
            return
        if op == "O23":
            for child in node["args"]:
                self.run(child, stage)
            return
        if op == "O15":
            condition = self.value(node["args"][0])
            if condition["kind"] == "unknown":
                self.reasons.extend({"id": str(uuid5(NAMESPACE_URL, branch["clause"] + "possible")),
                    "code": "POSSIBLE_BRANCH", "clause": branch["clause"], "actual": None,
                    "expected": None, "evidence": [], "parents": []} for branch in node["args"][1:])
                raise IncompleteProposal("CONDITIONAL_BRANCHES_UNRESOLVED", clause, True)
            self.run(node["args"][1 if condition["value"] else 2], stage)
            return
        values = {key: self.value(value) for key, value in bindings.items()}
        if any(value["kind"] == "unknown" for value in values.values()):
            raise IncompleteProposal("OPERATION_INPUT_UNRESOLVED", clause, True)
        refs = lambda key: values[key]["ref"]
        qualifier = refs("qualifier") if "qualifier" in values else None
        arguments = dict(values)
        output_operator = op
        if op == "O16":
            payer, resource = refs("payer"), refs("resource")
            if payer["id"] != self.authorized_payer_id:
                raise IncompleteProposal("PAYMENT_AUTHORITY_REQUIRED", clause, True)
            before, evidence = self.one(payer, "resource_amount", resource, clause, "BALANCE_UNRESOLVED")
            self.actual, self.expected, self.evidence = before, values["amount"], evidence
            from .wiki_expressions import aligned_quantity
            cost = aligned_quantity(values["amount"], before)
            if cost is None:
                raise IncompleteProposal("UNIT_CONVERSION_UNRESOLVED", clause, True)
            if cost < 0:
                raise IncompleteProposal("NEGATIVE_COST", clause)
            if Decimal(before["decimal"]) < cost:
                raise IncompleteProposal("INSUFFICIENT_RESOURCE", clause)
            after = self.validate_value(payer, "resource_amount", resource,
                quantity(Decimal(before["decimal"]) - cost, resource["id"], before.get("unit_version"), before.get("unit_label")))
            self.write(payer, "resource_amount", resource, [after], "adjust", clause)
            output_operator = "O18"
            arguments = {"holder": ref_value(payer), "resource": ref_value(resource), "before": before,
                         "delta": quantity(-cost, resource["id"], before.get("unit_version"), before.get("unit_label")), "after": after}
        elif op in ("O17", "O18"):
            subject, field = refs("subject"), values["field"]["value"]
            before, evidence = self.one(subject, field, qualifier, clause)
            self.actual, self.expected, self.evidence = before, values.get("value", values.get("delta")), evidence
            operand = values["value"] if op == "O17" else values["delta"]
            if before.get("unit_version") or operand.get("unit_version"):
                if before.get("unit_version") != operand.get("unit_version") or before["unit"] != operand["unit"]:
                    raise IncompleteProposal("UNIT_CONVERSION_UNRESOLVED", clause, True)
            after = operand
            if op == "O18":
                from .wiki_expressions import aligned_quantity
                delta = aligned_quantity(operand, before)
                if delta is None:
                    raise IncompleteProposal("UNIT_CONVERSION_UNRESOLVED", clause, True)
                after = quantity(Decimal(before["decimal"]) + delta, before["unit"],
                    before.get("unit_version"), before.get("unit_label"))
            after = self.validate_value(subject, field, qualifier, after)
            if field == "resource_amount" and Decimal(after["decimal"]) < 0:
                raise IncompleteProposal("RESOURCE_BALANCE_POLICY_REQUIRED", clause, True)
            self.write(subject, field, qualifier, [after], "set" if op == "O17" else "adjust", clause)
            arguments.update(before=before, after=after)
        elif op in ("O19", "O20"):
            subject, target, field = refs("source"), refs("target"), values["relation"]["value"]
            atoms, evidence, dependency = self.read(subject, field, qualifier)
            self.actual, self.expected, self.evidence = {"kind": "collection", "members": atoms}, ref_value(target), evidence
            self.dependencies.append(dependency)
            if any(atom["kind"] == "unknown" for atom in atoms):
                raise IncompleteProposal("RELATIONSHIP_HISTORY_UNRESOLVED", clause, True)
            exists = any(atom["ref"]["id"] == target["id"] for atom in atoms)
            if op == "O19":
                if exists:
                    raise IncompleteProposal("DUPLICATE_ACTIVE_LINK", clause)
                if atoms and not FIELDS[field].many:
                    raise IncompleteProposal("ACTIVE_LINK_CONFLICT", clause)
                if self.cycle(subject, field, qualifier, target):
                    raise IncompleteProposal("RELATIONSHIP_CYCLE", clause)
                self.validate_value(subject, field, qualifier, ref_value(target))
                atoms.append(ref_value(target))
            else:
                if not exists:
                    closed = values.get("coverage") == {"kind": "boolean", "value": True}
                    raise IncompleteProposal("ABSENT_LINK" if closed else "RELATIONSHIP_HISTORY_UNRESOLVED", clause, not closed)
                atoms = [atom for atom in atoms if atom["ref"]["id"] != target["id"]]
            self.write(subject, field, qualifier, atoms, "link", clause)
        elif op == "O21":
            subject, destination = refs("subject"), refs("destination")
            before, evidence = self.one(subject, "located_in", None, clause, "ORIGIN_UNRESOLVED")
            self.actual, self.expected, self.evidence = before, ref_value(destination), evidence
            if "connection" in values:
                self.traverse(subject, before["ref"], destination, arguments, clause)
            if self.cycle(subject, "located_in", None, destination):
                raise IncompleteProposal("RELATIONSHIP_CYCLE", clause)
            after = self.validate_value(subject, "located_in", None, ref_value(destination))
            self.write(subject, "located_in", None, [after], "move" if "connection" in values else "set", clause)
            arguments.update(origin=before)
        elif op == "O22":
            start = Decimal(values["start"]["decimal"]) if "start" in values else Decimal(self.tick)
            end = Decimal(values["end"]["decimal"]) if "end" in values else start + Decimal(values["duration"]["decimal"])
            if any(value != value.to_integral_value() for value in (start, end)) or not 0 <= start < end <= MAX_CLOCK:
                raise IncompleteProposal("STATUS_END_OUT_OF_RANGE", clause)
            status_key = (refs("subject")["id"], refs("status")["id"])
            policy = values.get("combination", {}).get("value")
            add_status_interval(self.status_intervals.setdefault(status_key, []), (start, end, policy), clause)
            arguments = {"subject": values["subject"], "status": values["status"],
                         "start": quantity(start, "tick"), "end": quantity(end, "tick")}
            if policy:
                arguments.update(contributor=values["contributor"], combination=values["combination"])
        self.effects.append({"operator": output_operator, "source_clause": clause, "stage": stage, "arguments": arguments})
        self.reasons.append({"id": str(uuid5(NAMESPACE_URL, clause + "proposed")), "code": "OPERATION_PROPOSED",
            "clause": clause, "actual": self.actual, "expected": self.expected, "evidence": self.evidence, "parents": []})


def evaluate_action_numeric(world_id, account_id, definition, bindings, tick, expected_edit, inputs=None, *,
                            temporal_guard=False, describe_conditional_values=False):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        if wiki.edit_counter != expected_edit:
            raise CgsError(409, "STALE_WIKI", "This Wiki changed before you previewed.", conflict_revision=wiki.edit_counter)
        compiled = validate_action(wiki, definition)
        typed_bindings = None
        if definition.get("format_version") == 2:
            from .wiki_mechanisms import bind_inputs
            typed_bindings = bind_inputs(wiki, definition, bindings, inputs or {})
        elif inputs or set(bindings) != set(definition["roles"]) or any(
                bindings[role]["kind"] != kind for role, kind in definition["roles"].items()):
            raise InvalidExpression("Bind every declared role with its exact type.")
        for ref in bindings.values():
            if entry_for(wiki, ref["id"]).kind not in entry_kinds(ref["kind"]):
                raise resource_unavailable()
        grant = WikiLearnedAbility.objects.filter(character_id=bindings["holder"]["id"],
                ability_id=definition["entry"], learned_at__lte=tick).first()
        code, allowed = None, False
        if grant and grant.ended_at is not None and tick >= grant.ended_at:
            code = "ACCESS_ENDED"
        elif grant is None:
            code = "GRANT_REQUIRED"
        else:
            from .wiki_grant_evidence import current_grant_phase
            acquisition = current_grant_phase(wiki, grant, "acquisition", grant.learned_at)
            if acquisition.status == "failed":
                code = "GRANT_REQUIRED"
            elif acquisition.status == "unresolved":
                code, allowed = "GRANT_UNRESOLVED", None
            else:
                retention = current_grant_phase(wiki, grant, "retention", tick)
                if retention.status in ("failed", "unresolved"):
                    code = "RETENTION_REQUIREMENT_FAILED" if retention.status == "failed" else "RETENTION_UNRESOLVED"
                    allowed = False if retention.status == "failed" else None
        from .wiki_fixed_temporal import world_has_history
        history_guard = temporal_guard and world_has_history(wiki)
        if history_guard and grant:
            from .wiki_temporal_grants import grant_needs_history
            from .wiki_fixed_temporal import NeedsJointFrameRead
            if grant_needs_history(grant, "acquisition", grant.learned_at) or grant_needs_history(grant, "retention", tick):
                raise NeedsJointFrameRead()
        frame = WorkingFrame(wiki, bindings, tick, describe_conditional_values=describe_conditional_values)
        frame.temporal_guard = history_guard
        return run_action_frame(frame, definition, compiled, typed_bindings, code=code, allowed=allowed,
            classify_calculation=temporal_guard)


def run_action_frame(frame, definition, compiled=None, typed_bindings=None, *, code=None, allowed=False, classify_calculation=False):
    """Run one complete ordered proposal against one supplied state provider."""
    stage = definition["expression"].get("clause", definition.get("family"))
    clause = stage
    if code is None:
        try:
            with localcontext() as context:
                context.prec = 50
                context.traps[Inexact] = True
                if typed_bindings is not None:
                    from .wiki_mechanisms import MechanismRuntime
                    compiler, plan = compiled
                    try:
                        outputs = MechanismRuntime(frame, compiler).execute(plan, typed_bindings, stage)
                        if outputs:
                            from .wiki_mechanisms import collection
                            frame.reasons.append({"id": str(uuid5(NAMESPACE_URL, stage + "outputs")), "code": "NAMED_OUTPUTS",
                                "clause": stage, "actual": collection(outputs), "expected": None, "evidence": [], "parents": []})
                    finally:
                        frame.dependencies.extend({"definition_revision": identity} for identity in sorted(compiler.pins))
                else:
                    frame.run(definition["expression"], stage)
            allowed, code = True, "ACTIVATION_READY"
        except IncompleteProposal as error:
            allowed, code, clause = None if error.unresolved else False, error.code, error.clause or stage
        except (CgsError, InvalidExpression, DecimalException) as error:
            if isinstance(error, CgsError) and error.status_code != 422:
                raise
            unsupported = classify_calculation and isinstance(error, (DecimalException, UnsupportedCalculation))
            allowed, code, clause = (None if unsupported else False), (
                "OPERATION_CALCULATION_UNSUPPORTED" if unsupported else "INVALID_OPERATION_VALUE"), frame.current_clause or stage
    reason = {"id": str(uuid5(NAMESPACE_URL, clause + code)), "code": code, "clause": clause,
              "actual": frame.actual if allowed is not True else None,
              "expected": frame.expected if allowed is not True else None,
              "evidence": frame.evidence if allowed is not True else [], "parents": []}
    reasons = [reason, *frame.reasons]
    if allowed is not True:
        # Provisional trace is evidence, never an executable effects bundle.
        reasons.extend({"id": str(uuid5(NAMESPACE_URL, effect["source_clause"] + "provisional")),
            "code": "PROVISIONAL_STEP", "clause": effect["source_clause"],
            "actual": {"kind": "collection", "members": [atom for key, value in effect["arguments"].items()
                for atom in ({"kind": "text", "value": key}, value)]},
            "expected": None, "evidence": [], "parents": [reason["id"]]} for effect in frame.effects)
    return allowed, code, clause, frame.effects if allowed is True else [], reasons, frame.dependencies


def evaluate_action(world_id, account_id, definition, bindings, tick, expected_edit, inputs=None, *, provider_profile=None):
    from .wiki_preview_profiles import LEGACY_AUTHOR_FRAME_PROFILE
    from .wiki_fixed_temporal import NeedsJointFrameRead
    current_provider = provider_profile != LEGACY_AUTHOR_FRAME_PROFILE
    try:
        return evaluate_action_numeric(world_id, account_id, definition, bindings, tick, expected_edit, inputs,
            temporal_guard=current_provider, describe_conditional_values=current_provider)
    except NeedsJointFrameRead:
        from .wiki_temporal_frames import evaluate_joint_action
        return evaluate_joint_action(world_id, account_id, definition, bindings, tick, expected_edit, inputs or {})
