"""Versioned named mechanism ports and stage proposals over a private frame."""

from copy import deepcopy
from decimal import Decimal, DecimalException, Inexact, localcontext
from graphlib import CycleError, TopologicalSorter
from itertools import product
from uuid import NAMESPACE_URL, uuid5

from cgs.api import CgsError
from .models import WikiRuleRevision
from .services import digest_json
from .wiki import entry_for
from .wiki_action_composition import IncompleteProposal, add_status_interval, compile_action, slot_type
from .wiki_expressions import (CONDITIONAL_QUANTITY_CHOICE, InvalidExpression, compatible,
                               evaluate_expression, signature, validate_expression)
from .wiki_operational_rules import entry_kinds, field_type
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_schema import ENTITY_KINDS
from .wiki_work_budget import WorkBudgetExceeded, charge_nodes


def domain_type(domain):
    if domain.startswith("many:"):
        return "collection", domain_type(domain[5:])
    if domain.startswith("quantity:") and domain[9:]:
        return "quantity", domain[9:]
    if domain in ("boolean", "text"):
        return domain, None
    kind = domain[4:] if domain.startswith("ref:") else domain
    if kind in (*ENTITY_KINDS, "character"):
        return "ref", kind
    raise InvalidExpression("Declare a reference kind, Boolean, text, or quantity with its unit.")


def roots(definition):
    yield definition["expression"]
    yield from definition.get("outputs", {}).values()
    for stage in definition.get("stages", []):
        yield stage["entry"]
        yield stage["completion"]
        yield from stage["inputs"].values()
        yield from stage["support"]
        yield from stage["interrupt_effects"]


def nodes(root):
    pending = [(root, 0)]
    while pending:
        node, depth = pending.pop()
        charge_nodes()
        if depth > 32:
            raise InvalidExpression("Stage expressions exceed depth 32.")
        yield node
        if node["kind"] == "call":
            pending.extend((child, depth + 1) for child in (*node["args"], *node["bindings"].values()))


def literal_value(node, kind):
    if node.get("kind") != "const" or node["value"].get("kind") != kind:
        raise InvalidExpression("Choose a pinned literal reference or output name.")
    return node["value"]


def threshold_count(node):
    count = literal_value(node["bindings"].get("count", {}), "quantity")
    number = Decimal(count["decimal"])
    if count["unit"] != "scalar" or not number.is_finite() or number != number.to_integral_value() or not 1 <= number <= len(node["args"]):
        raise InvalidExpression("A threshold needs an integral K within its distinct branches.")
    return int(number)


def stage_phase(node):
    if node["kind"] == "stage_output":
        return node["stage"], "produce"
    milestone = node["milestone"]
    return node["stage"], "start" if milestone == "started" else "produce" if milestone == "qualified_output" else "complete"


def collection_bounds(node):
    if node["kind"] == "const" and node["value"]["kind"] == "collection":
        size = len(node["value"]["members"])
        return size, size
    if node.get("operator") == "O15":
        left, right = (collection_bounds(child) for child in node["args"][1:])
        return min(left[0], right[0]), max(left[1], right[1])
    return 0, 512


def bind_inputs(wiki, definition, bindings, inputs, *, entry_resolver=None):
    if bindings.keys() & inputs.keys():
        raise InvalidExpression("Bind each input once, as a reference or a typed value.")
    values = {name: {"kind": "ref", "ref": ref} for name, ref in bindings.items()} | inputs
    if values.keys() != definition["roles"].keys():
        raise InvalidExpression("Bind every required mechanism/composition input.")
    for name, value in values.items():
        if value["kind"] == "unknown":
            continue
        actual, expected = signature(value), domain_type(definition["roles"][name])
        if actual != expected and not (actual == ("collection", None) and expected[0] == "collection"):
            raise InvalidExpression(f"Input {name} has incompatible type, unit or cardinality.")
        pending = [value]
        while pending:
            current = pending.pop()
            if current["kind"] == "ref":
                ref = current["ref"]
                entry = entry_resolver(ref["id"]) if entry_resolver is not None else entry_for(wiki, ref["id"])
                if entry.kind not in entry_kinds(ref["kind"]):
                    raise InvalidExpression("A bound reference has the wrong type or world.")
            elif current["kind"] == "collection":
                pending.extend(current["members"])
    return values


class MechanismCompiler:
    def __init__(self, wiki, source_edit=None, *, entry_resolver=None):
        self.wiki = wiki
        self.entry_resolver = entry_resolver
        self.source_edit = wiki.edit_counter if source_edit is None else source_edit
        self.cache, self.active, self.pins = {}, set(), set()

    def entry_for(self, identity, kind=None):
        return self.entry_resolver(identity, kind) if self.entry_resolver is not None else entry_for(self.wiki, identity, kind)

    def load(self, identity):
        if identity in self.active:
            raise InvalidExpression("Recursive mechanism references need a registered bounded solver.")
        if identity not in self.cache:
            revision = WikiRuleRevision.objects.filter(pk=identity, family__entry__wiki=self.wiki,
                                                       source_edit__lte=self.source_edit).first()
            if revision is None or revision.definition["purpose"] != "mechanism":
                raise InvalidExpression("Choose a mechanism revision in this Wiki at the captured source.")
            self.active.add(identity)
            try:
                self.cache[identity] = self.definition(revision.definition)
            finally:
                self.active.remove(identity)
        self.pins.add(identity)
        return self.cache[identity]

    def invocation(self, node, pure, *, output=False):
        bindings = node["bindings"]
        if node["args"] or "definition" not in bindings:
            raise InvalidExpression("Bind a pinned mechanism definition and its named inputs.")
        ref = literal_value(bindings["definition"], "ref")["ref"]
        if ref["kind"] != "definition_revision":
            raise InvalidExpression("Pin an immutable definition revision.")
        plan = self.load(ref["id"])
        names = bindings.keys() - {"definition", "output"}
        if names != plan["roles"].keys() or ("output" in bindings) != output:
            raise InvalidExpression("Bind every required mechanism input and select an output only for a value call.")
        for name in names:
            if pure(bindings[name]) != plan["roles"][name]:
                raise InvalidExpression(f"Mechanism input {name} has incompatible type or units.")
        if output:
            name = literal_value(bindings["output"], "text")["value"]
            if name not in plan["outputs"]:
                raise InvalidExpression("The selected mechanism output does not exist.")
            # Pure calls may not smuggle an operation into an arithmetic tree.
            if plan["effectful"] or plan["stages"]:
                raise InvalidExpression("Invoke effects as a stage or ordered operation, not inside a value expression.")
            output_type = plan["outputs"][name]
            if output_type == CONDITIONAL_QUANTITY_CHOICE:
                raise InvalidExpression("Choose a common unit before using this named output in an expression.")
            return output_type
        return plan

    def definition(self, definition):
        if (definition.get("format_version") != 2 or definition["registry"] != RATING_REGISTRY_V1
                or definition["purpose"] not in ("mechanism", "use")
                or definition.get("result_domain") != "proposed_effects"):
            raise InvalidExpression("Use the registered version 2 mechanism/composition format.")
        if definition["purpose"] == "use" and definition["roles"].get("holder") != "character":
            raise InvalidExpression("An ability use declares its character holder separately from mechanism inputs.")
        roles = {name: domain_type(domain) for name, domain in definition["roles"].items()}
        if definition["purpose"] == "mechanism" and roles.keys() & {"definition", "output"}:
            raise InvalidExpression("Mechanism inputs reserve the names definition and output for invocation addressing.")
        self.entry_for(definition["entry"], "ability" if definition["purpose"] == "use" else None)
        for source in definition["source"]:
            if source["kind"] != "source":
                raise InvalidExpression("Choose Source records for provenance.")
            self.entry_for(source["id"], "source")
        effective = definition["effective"]
        from .wiki_rule_revisions import _rule_bounds
        if (effective["kind"] != "constraints" or any(term["kind"] not in ("exact", "lower", "upper")
                for term in effective["terms"]) or _rule_bounds(effective["terms"])[0] > _rule_bounds(effective["terms"])[1]):
            raise InvalidExpression("Choose a nonempty supported effective interval.")

        flattened = [node for root in roots(definition) for node in nodes(root)]
        clauses = [node["clause"] for node in flattened if node["kind"] == "call"]
        if len(flattened) > 512 or len(clauses) != len(set(clauses)):
            raise InvalidExpression("Use at most 512 nodes and distinct clause identities throughout this definition.")
        for node in flattened:
            values = [node["value"]] if node["kind"] == "const" else []
            while values:
                charge_nodes()
                value = values.pop()
                if value["kind"] == "collection":
                    values.extend(value["members"])
                elif value["kind"] == "ref":
                    ref = value["ref"]
                    if ref["kind"] == "definition_revision":
                        self.load(ref["id"])
                    elif self.entry_for(ref["id"]).kind not in entry_kinds(ref["kind"]):
                        raise InvalidExpression("A reference has the wrong type or world.")
        stages = {}
        for stage in definition.get("stages", []):
            if stage["id"] in stages:
                raise InvalidExpression("Each stage occurrence needs a distinct identity.")
            mechanism = self.load(stage["mechanism_revision"])
            ports = {}
            for port in stage["outputs"]:
                expected = domain_type(port["domain"])
                if port["multiplicity"] != "one":
                    expected = "collection", expected
                if port["name"] in ports or mechanism["outputs"].get(port["name"]) != expected:
                    raise InvalidExpression("Stage ports must match named mechanism outputs, units and cardinality.")
                if port["multiplicity"] == "optional" and collection_bounds(mechanism["source"]["outputs"][port["name"]])[1] > 1:
                    raise InvalidExpression("An optional port must guarantee at most one member on every output path.")
                ports[port["name"]] = expected
            stages[stage["id"]] = {"source": stage, "plan": mechanism, "ports": ports}

        def special(node, pure):
            if node["kind"] in ("stage_output", "stage_milestone"):
                stage = stages.get(node["stage"])
                if stage is None:
                    raise InvalidExpression("Connect a stage belonging to this definition.")
                if node["kind"] == "stage_milestone":
                    return "boolean", None
                if node["port"] not in stage["ports"]:
                    raise InvalidExpression("Connect an existing exposed stage output port.")
                return stage["ports"][node["port"]]
            if node.get("operator") == "O24":
                return self.invocation(node, pure, output=True)
            if node.get("operator") == "O01.available":
                if node["bindings"] or len(node["args"]) != 1 or node["args"][0]["kind"] != "stage_output":
                    raise InvalidExpression("Output availability names one stage output port.")
                pure(node["args"][0])
                return "boolean", None
            if node.get("operator") == "O01.first_resolved":
                addresses = [(child.get("stage"), child.get("port")) for child in node["args"]]
                types = [pure(child) for child in node["args"]]
                if (node["bindings"] or not types or any(child["kind"] != "stage_output" for child in node["args"])
                        or len(addresses) != len(set(addresses)) or types[0][0] == "collection"
                        or any(kind != types[0] for kind in types)):
                    raise InvalidExpression("Choose distinct scalar stage outputs with identical types/units in an explicit preference order.")
                return types[0]
            if node.get("operator") == "O04.at_least":
                threshold_count(node)
                identities = [child.get("stage") for child in node["args"]]
                if (set(node["bindings"]) != {"count"}
                        or None in identities or len(identities) != len(set(identities))
                        or any(pure(child) != ("boolean", None) for child in node["args"])):
                    raise InvalidExpression("A threshold needs K distinct named stage branches and Boolean milestones.")
                return "boolean", None
            return None

        def pure(node, *, named_value_alternatives=False):
            return validate_expression(node, field_type, roles, typed_read=slot_type, special_type=special,
                named_value_alternatives=named_value_alternatives)

        outputs = {name: pure(node, named_value_alternatives=True) for name, node in definition.get("outputs", {}).items()}
        if any(value == ("collection", None) for value in outputs.values()):
            raise InvalidExpression("An empty output collection needs a typed conditional arm to declare its element domain.")
        for stage in stages.values():
            source, mechanism = stage["source"], stage["plan"]
            if source["inputs"].keys() != mechanism["roles"].keys():
                raise InvalidExpression("Bind every required named stage input.")
            for name, expression in source["inputs"].items():
                actual, expected = pure(expression), mechanism["roles"][name]
                if actual != expected and not (actual == ("collection", None) and expected[0] == "collection"):
                    raise InvalidExpression(f"Stage input {name} has incompatible type, unit or cardinality.")
            for predicate in [source["entry"], source["completion"], *source["support"]]:
                if pure(predicate) != ("boolean", None):
                    raise InvalidExpression("Stage entry, completion and support require predicates.")
            for effect in source["interrupt_effects"]:
                compile_action({**definition, "expression": effect, "stages": []}, input_types=roles,
                    special_type=special, effect_call=lambda node, visit: self.invocation(node, visit))

        graph, phase_graph = {}, {}
        for identity, stage in stages.items():
            source = stage["source"]
            upstream = {node["stage"] for root in [source["entry"], *source["inputs"].values(), *source["support"]]
                        for node in nodes(root) if node["kind"] in ("stage_output", "stage_milestone")}
            graph[identity] = upstream
            references = lambda expressions: {stage_phase(node) for root in expressions for node in nodes(root)
                if node["kind"] in ("stage_output", "stage_milestone")}
            phase_graph[identity, "start"] = references([source["entry"]])
            phase_graph[identity, "produce"] = {(identity, "start")} | references([
                *source["inputs"].values(), *source["support"], *source["interrupt_effects"]])
            phase_graph[identity, "complete"] = {(identity, "produce")} | references([source["completion"]])
            for expression in source["inputs"].values():
                prove_input_paths(source["entry"], expression, stages)
        try:
            phase_order = list(TopologicalSorter(phase_graph).static_order())
        except CycleError as error:
            raise InvalidExpression("Unseeded stage cycles require an explicit continuation and registered solver.") from error
        try:
            is_predicate = pure(definition["expression"]) == ("boolean", None)
        except InvalidExpression:
            is_predicate = False
        if not is_predicate:
            compile_action(definition, input_types=roles, special_type=special,
                           effect_call=lambda node, visit: self.invocation(node, visit))
        return {"source": definition, "roles": roles, "outputs": outputs, "stages": stages,
                "order": list(stages), "phase_order": phase_order, "graph": graph, "predicate": is_predicate, "effectful": not is_predicate,
                "join_diagnostics": {key: join_diagnostic(key, stages, roles) for key in stages}}


def formula(node, opaque=None):
    if node["kind"] == "const" and node["value"]["kind"] == "boolean":
        return "const", node["value"]["value"]
    if node["kind"] == "stage_milestone":
        return "atom", (node["stage"], node["milestone"])
    op = node.get("operator")
    if op == "O01.available":
        return "atom", (node["args"][0]["stage"], "port:" + node["args"][0]["port"])
    if op in ("O04", "O05", "O06"):
        return op, [formula(child, opaque) for child in node["args"]]
    if op == "O04.at_least":
        return op, (threshold_count(node), [formula(child, opaque) for child in node["args"]])
    if opaque is not None:
        return "atom", opaque(node)
    def normalized(item):
        if isinstance(item, dict):
            return {key: normalized(value) for key, value in item.items() if key != "clause"}
        if isinstance(item, list):
            return [normalized(value) for value in item]
        return item
    return "atom", digest_json(normalized(node))


def atoms(expression):
    op, value = expression
    if op == "atom":
        return {value}
    if op == "const":
        return set()
    children = value[1] if op == "O04.at_least" else value
    return set().union(*(atoms(child) for child in children))


def truth(expression, assignment):
    op, value = expression
    if op == "const":
        return value
    if op == "atom":
        return assignment[value]
    if op == "O04.at_least":
        return sum(truth(child, assignment) for child in value[1]) >= value[0]
    values = [truth(child, assignment) for child in value]
    return all(values) if op == "O04" else any(values) if op == "O05" else not values[0]


def join_diagnostic(stage_id, stages, roles):
    """Use necessary branch conditions to test whether a stage join can ever start."""
    def gate(node, scope):
        def opaque(leaf):
            name = leaf.get("name")
            if leaf["kind"] == "role" and roles.get(name) == ("boolean", None):
                return "input:" + name
            # Reads and other predicates can have different working inputs
            # at different stages. Give each such condition an independent atom.
            return scope + ":" + digest_json(leaf)
        return formula(node, opaque)

    entry = stages[stage_id]["source"]["entry"]
    target = gate(entry, stage_id + ":entry")
    variables = atoms(target)
    if len({key[0] for key in variables if isinstance(key, tuple)}) < 2:
        return None
    remaining = set(variables)
    necessities = {}
    while remaining:
        if len(variables) > 12:
            return "STAGE_JOIN_ANALYSIS_LIMIT"
        atom = remaining.pop()
        if not isinstance(atom, tuple) or atom in necessities:
            continue
        identity, milestone = atom
        if milestone in ("skipped", "failed"):
            continue
        source = stages[identity]["source"]
        requirements = [gate(source["entry"], identity + ":entry")]
        if milestone == "completed":
            requirements.append(gate(source["completion"], identity + ":completion"))
        necessities[atom] = requirements
        expanded = set().union(*(atoms(requirement) for requirement in requirements))
        remaining.update(expanded - variables)
        variables.update(expanded)
    ordered = sorted(variables, key=str)
    for values in product((False, True), repeat=len(ordered)):
        charge_nodes()
        assignment = dict(zip(ordered, values))
        if truth(target, assignment) and all(
            not assignment[atom] or all(truth(requirement, assignment) for requirement in requirements)
            for atom, requirements in necessities.items()
        ):
            return entry_coverage(entry, stages, gate)
    return "STAGE_JOIN_IMPOSSIBLE"


def entry_coverage(entry, stages, gate):
    """Check entry predicates without making any claim about completion or effects."""
    if entry.get("operator") != "O04.at_least" or not all(
            child["kind"] == "stage_milestone" and child["milestone"] == "completed" for child in entry["args"]):
        return None
    guards = [gate(stages[child["stage"]]["source"]["entry"], child["stage"] + ":entry") for child in entry["args"]]
    variables = sorted(set().union(*(atoms(guard) for guard in guards)), key=str)
    if not variables or len(variables) > 12 or not all(
            isinstance(variable, str) and variable.startswith("input:") for variable in variables):
        return None
    minimum = threshold_count(entry)
    exact = minimum == 1
    for values in product((False, True), repeat=len(variables)):
        charge_nodes()
        assignment = dict(zip(variables, values))
        eligible = sum(truth(guard, assignment) for guard in guards)
        if eligible < minimum:
            return None
        exact = exact and eligible == 1
    return "STAGE_JOIN_ONE_ENTRY_IN_EVERY_BINDING" if exact else "STAGE_JOIN_ENTRY_GUARANTEED"


def prove_input_paths(entry, expression, stages):
    """Prove a required producer exists on every selected Boolean input path."""
    obligations = []
    def visit(node, guard):
        if node["kind"] == "stage_output":
            obligations.append((guard, ("atom", (node["stage"], "port:" + node["port"]))))
        elif node["kind"] == "call":
            if node["operator"] == "O01.available":
                return
            if node["operator"] == "O01.first_resolved":
                obligations.append((guard, ("O05", [("atom", (child["stage"], "port:" + child["port"])) for child in node["args"]])))
                return
            if node["operator"] == "O15":
                condition = formula(node["args"][0])
                visit(node["args"][0], guard)
                visit(node["args"][1], ("O04", [guard, condition]))
                visit(node["args"][2], ("O04", [guard, ("O06", [condition])]))
            else:
                for child in (*node["args"], *node["bindings"].values()):
                    visit(child, guard)
    visit(expression, formula(entry))
    for guard, required in obligations:
        variables = atoms(guard) | atoms(required)
        # Completion of a producer with required scalar outputs implies qualified outputs.
        for variable in list(variables):
            if isinstance(variable, tuple):
                variables.update(((variable[0], "completed"), (variable[0], "qualified_output")))
                variables.update((variable[0], "port:" + name) for name in stages[variable[0]]["ports"])
        if len(variables) > 16:
            raise WorkBudgetExceeded("stage path proof")
        ordered = sorted(variables, key=str)
        for values in product((False, True), repeat=len(ordered)):
            charge_nodes()
            assignment = dict(zip(ordered, values))
            impossible = False
            for identity, stage in stages.items():
                if (identity, "completed") not in assignment:
                    continue
                resolved = [assignment[identity, "port:" + name] for name in stage["ports"]]
                scalar = [assignment[identity, "port:" + name] for name, kind in stage["ports"].items() if kind[0] != "collection"]
                qualified = assignment[identity, "qualified_output"]
                impossible |= assignment[identity, "completed"] and not all(resolved)
                impossible |= any(scalar) and not qualified
                if len(stage["ports"]) == len(scalar):
                    impossible |= qualified and not any(scalar)
            if not impossible and truth(guard, assignment) and not truth(required, assignment):
                raise InvalidExpression("A required stage output is missing on an allowed entry/input path. Add a gate or typed fallback.")


UNKNOWN = {"kind": "unknown", "reason": "The required stage input or milestone is unresolved."}


def collection(values):
    return {"kind": "collection", "members": [atom for name, value in values.items()
            for atom in ({"kind": "text", "value": name}, value)]}


class MechanismRuntime:
    def __init__(self, frame, compiler):
        self.frame, self.compiler = frame, compiler
        self.scoped_reasons = set()

    def reason(self, code, identity, *, actual=None, expected=None):
        self.frame.reasons.append({"id": str(uuid5(NAMESPACE_URL, identity + code)), "code": code,
            "clause": identity, "actual": actual, "expected": expected, "evidence": [], "parents": []})

    def checkpoint(self):
        frame = self.frame
        # Cached typed atoms are immutable; stages replace slots rather than
        # mutating atoms. Only interval lists need a deep speculative copy.
        return (dict(frame.cache), dict(frame.writes), deepcopy(frame.status_intervals)), len(frame.effects), len(frame.write_log)

    def restore(self, checkpoint):
        state, effects, writes = checkpoint
        self.frame.cache, self.frame.writes, self.frame.status_intervals = state
        del self.frame.effects[effects:]
        del self.frame.write_log[writes:]

    def scoped(self, start, identity):
        reasons = self.frame.reasons[start:]
        mapping = {reason["id"]: str(uuid5(NAMESPACE_URL, identity + "/" + reason["id"]))
                   for reason in reasons if reason["id"] not in self.scoped_reasons}
        for reason in reasons:
            reason["id"] = mapping.get(reason["id"], reason["id"])
            reason["parents"] = [mapping.get(parent, parent) for parent in reason["parents"]]
            self.scoped_reasons.add(reason["id"])

    def invoke(self, node, parent, visit=None):
        bindings = node["bindings"]
        revision = bindings["definition"]["value"]["ref"]["id"]
        plan = self.compiler.load(revision)
        identity = str(uuid5(NAMESPACE_URL, parent + "/" + node["clause"] + "/" + revision))
        evaluate = visit or self.frame.value
        values = {name: evaluate(bindings[name]) for name in plan["roles"]}
        if any(value["kind"] == "unknown" for value in values.values()):
            if "output" in bindings:
                return UNKNOWN
            raise IncompleteProposal("MECHANISM_INPUT_UNRESOLVED", node["clause"], True)
        outputs = self.execute(plan, values, identity)
        self.reason("MECHANISM_PROPOSED", identity, actual=collection(outputs),
                    expected={"kind": "ref", "ref": {"id": revision, "kind": "definition_revision"}})
        return outputs[bindings["output"]["value"]["value"]] if "output" in bindings else None

    def execute(self, plan, bindings, identity):
        from .wiki_rule_revisions import matches_rule_time
        if not matches_rule_time(plan["source"]["effective"]["terms"], self.frame.tick):
            raise IncompleteProposal("MECHANISM_OUTSIDE_TIME", identity)
        frame = self.frame
        previous = frame.bindings, frame.special_value, frame.invoke, frame.read_hook, frame.lookup_hook
        reason_start = len(frame.reasons)
        states = {key: {"state": "waiting", "started": False, "qualified": False, "outputs": {}, "reads": {}}
                  for key in plan["stages"]}
        observed, ancestors, owners, prepared = {}, {}, {}, {}
        status_writers, status_reads = {}, {key: set() for key in states}
        phase = None
        tracking, future, excluded = True, False, None

        def special(node, visit):
            if node["kind"] in ("stage_output", "stage_milestone"):
                dependency = stage_phase(node)
                if tracking and phase is not None:
                    observed.setdefault(phase, set()).add(dependency)
                if dependency == excluded:
                    return UNKNOWN
                state = states[node["stage"]]
                if node["kind"] == "stage_output":
                    return state["outputs"].get(node["port"], UNKNOWN)
                milestone = node["milestone"]
                if milestone == "started" and state["started"]:
                    return {"kind": "boolean", "value": True}
                if milestone == "qualified_output" and state["qualified"]:
                    return {"kind": "boolean", "value": True}
                if state["state"] == "unresolved":
                    return UNKNOWN
                value = {"started": state["started"], "qualified_output": state["qualified"],
                    "completed": state["state"] == "completed",
                    "failed": state["state"] in ("failed", "interrupted"),
                    "skipped": state["state"] == "skipped"}[milestone]
                if future and not value and state["state"] in ("waiting", "pending", "started"):
                    return UNKNOWN
                return {"kind": "boolean", "value": value}
            if node.get("operator") == "O24":
                return self.invoke(node, identity, visit)
            if node.get("operator") == "O01.available":
                target = node["args"][0]
                value = visit(target)
                if value["kind"] != "unknown":
                    return {"kind": "boolean", "value": True}
                state = states[target["stage"]]["state"]
                return {"kind": "boolean", "value": False} if state in ("failed", "skipped", "interrupted") else UNKNOWN
            if node.get("operator") == "O01.first_resolved":
                for candidate in node["args"]:
                    result = visit(candidate)
                    if result["kind"] != "unknown":
                        self.reason("OUTPUT_PREFERENCE_SELECTED", node["clause"], actual=collection({
                            "stage": {"kind": "ref", "ref": {"id": candidate["stage"], "kind": "stage"}},
                            "port": {"kind": "text", "value": candidate["port"]}, "value": result}))
                        return result
                return UNKNOWN
            if node.get("operator") == "O04.at_least":
                values = [visit(child) for child in node["args"]]
                threshold = threshold_count(node)
                lower = sum(value == {"kind": "boolean", "value": True} for value in values)
                upper = lower + sum(value["kind"] == "unknown" for value in values)
                return {"kind": "boolean", "value": lower >= threshold} if lower >= threshold or upper < threshold else UNKNOWN
            return None

        def read_hook(key, values):
            if not tracking:
                return
            if previous[3] is not None:
                previous[3](key, values)
            if phase is not None and phase[1] in ("start", "produce"):
                states[phase[0]]["reads"].setdefault(key, digest_json(values))

        def lookup_hook(node, subject, qualifier, target, values, certificate):
            if not tracking:
                return
            if previous[4] is not None:
                previous[4](node, subject, qualifier, target, values, certificate)
            if (phase is not None and phase[1] in ("start", "produce") and target["kind"] == "ref"
                    and node["bindings"]["field"]["value"]["value"] == "assigned_status"):
                status_reads[phase[0]].add((subject["id"], target["ref"]["id"]))

        def probe(node, *, omit=None, read_key=None, waiting=False):
            nonlocal tracking, future, excluded
            saved = tracking, future, excluded
            tracking, future, excluded = False, waiting, omit
            start_reasons, start_dependencies = len(frame.reasons), len(frame.dependencies)
            saved_scope = set(self.scoped_reasons)
            original_read = frame.read
            def read(subject, field, qualifier):
                if read_key is not None and frame.key(subject, field, qualifier) == read_key:
                    return [UNKNOWN], [], {}
                return original_read(subject, field, qualifier)
            frame.read = read
            try:
                return evaluate_expression(node, frame.bindings, frame.expression_read, special_value=special)[0]
            except (IncompleteProposal, InvalidExpression, DecimalException):
                return UNKNOWN
            finally:
                del frame.reasons[start_reasons:]
                del frame.dependencies[start_dependencies:]
                self.scoped_reasons = saved_scope
                frame.read = original_read
                tracking, future, excluded = saved

        def value(node):
            reads = states[phase[0]]["reads"] if phase is not None else {}
            before_reads, before_dependencies = set(reads), set(observed.get(phase, set()))
            result = frame.value(node)
            if phase is not None:
                # Diagnostic reads do not silently grant causal ordering. Only
                # reads needed for this selected value become working preconditions.
                for dependency in set(observed.get(phase, set())) - before_dependencies:
                    if probe(node, omit=dependency) == result:
                        observed[phase].discard(dependency)
                for key in set(reads) - before_reads:
                    if probe(node, read_key=key) == result:
                        del reads[key]
            return result

        def causal_parents(current):
            parents = set(observed.get(current, set()))
            if current[1] == "produce":
                parents.add((current[0], "start"))
            elif current[1] == "complete":
                parents.add((current[0], "produce"))
            return parents

        def settle_ancestors(current):
            result = set(causal_parents(current))
            for parent in list(result):
                result.update(ancestors.get(parent, set()))
            ancestors[current] = result

        def check_parallel_reads(current):
            settle_ancestors(current)
            for status in status_reads[current[0]]:
                if ((status[0], "assigned_status", None) in states[current[0]]["reads"] and any(
                        writer[0] != current[0] and writer not in ancestors[current] for writer in status_writers.get(status, ()))):
                    raise IncompleteProposal("AMBIGUOUS_PARALLEL_READ", current[0], True)
            for key in states[current[0]]["reads"]:
                owner = owners.get(key)
                if owner is not None and owner[0] != current[0] and owner not in ancestors[current]:
                    raise IncompleteProposal("AMBIGUOUS_PARALLEL_READ", current[0], True)

        def merge(current, proposal):
            settle_ancestors(current)
            source = states[current[0]]
            for key in proposal["keys"]:
                owner = owners.get(key)
                if owner is not None and owner not in ancestors[current] and owner[0] != current[0]:
                    raise IncompleteProposal("AMBIGUOUS_PARALLEL_WRITE", current[0], True)
            for key, expected in source["reads"].items():
                ref = {"id": key[0], "kind": frame.entry_for(key[0]).kind}
                qualifier = None if key[2] is None else {"id": key[2], "kind": frame.entry_for(key[2]).kind}
                if digest_json(frame.read(ref, key[1], qualifier)[0]) != expected:
                    raise IncompleteProposal("STALE_WORKING_PROPOSAL", current[0], True)
            for key, intervals in proposal["statuses"].items():
                if any(start <= frame.tick < end for start, end, _ in intervals):
                    slot = (key[0], "assigned_status", None)
                    for sibling, state in states.items():
                        if (sibling != current[0] and key in status_reads[sibling] and slot in state["reads"]
                                and (sibling, "complete") not in ancestors[current]):
                            raise IncompleteProposal("AMBIGUOUS_PARALLEL_READ", current[0], True)
                    status_writers.setdefault(key, set()).add(current)
                existing = frame.status_intervals.setdefault(key, [])
                for interval in intervals:
                    add_status_interval(existing, interval, current[0])
            for key in proposal["keys"]:
                frame.cache[key] = proposal["cache"][key]
                frame.writes[key] = proposal["writes"][key]
                frame.write_log.append(key)
                owners[key] = current
            frame.effects.extend(proposal["effects"])

        frame.bindings, frame.special_value = bindings, special
        frame.invoke = lambda node, parent: self.invoke(node, parent)
        frame.read_hook = read_hook
        frame.lookup_hook = lookup_hook
        try:
            for current in plan["phase_order"]:
                charge_nodes()
                phase = current
                stage_id, boundary = current
                stage = plan["stages"][stage_id]
                source, state = stage["source"], states[stage_id]
                instance = str(uuid5(NAMESPACE_URL, identity + "/" + stage_id))
                if boundary == "start":
                    try:
                        gate = value(source["entry"])
                        check_parallel_reads(current)
                        if gate["kind"] == "unknown":
                            state["state"] = "unresolved"
                        elif gate["value"]:
                            state.update(state="started", started=True)
                        else:
                            possible = probe(source["entry"], waiting=True)
                            state["state"] = "skipped" if possible == {"kind": "boolean", "value": False} else "waiting"
                    except IncompleteProposal as error:
                        if error.code.startswith("AMBIGUOUS_PARALLEL"):
                            raise
                        state["state"] = "unresolved" if error.unresolved else "failed"
                        self.reason(error.code, instance)
                    except (InvalidExpression, DecimalException) as error:
                        state["state"] = "unresolved"
                        self.reason("STAGE_PREDICATE_UNSUPPORTED", instance)
                elif boundary == "produce":
                    if state["state"] != "started":
                        settle_ancestors(current)
                        continue
                    snapshot = self.checkpoint()
                    produced = False
                    try:
                        support = value({"kind": "call", "operator": "O04", "clause": stage_id,
                            "args": source["support"], "bindings": {}}) if source["support"] else {"kind": "boolean", "value": True}
                        if support == {"kind": "boolean", "value": False}:
                            for effect in source["interrupt_effects"]:
                                frame.run(effect, instance)
                            state["state"] = "interrupted"
                            produced = True
                        elif support["kind"] == "unknown":
                            state["state"] = "unresolved"
                        else:
                            inputs = {name: value(node) for name, node in source["inputs"].items()}
                            if any(item["kind"] == "unknown" for item in inputs.values()):
                                state["state"] = "unresolved"
                            else:
                                outputs = self.execute(stage["plan"], inputs, instance)
                                produced = True
                                state["outputs"] = {name: outputs[name] for name in stage["ports"]}
                                state["qualified"] = any(item["kind"] != "unknown" and bool(item.get("members", [item]))
                                                         for item in state["outputs"].values())
                                state["state"] = "unresolved" if any(item["kind"] == "unknown" for item in state["outputs"].values()) else "pending"
                                for port in source["outputs"]:
                                    item = state["outputs"][port["name"]]
                                    if item["kind"] == "unknown":
                                        continue
                                    actual = signature(item)
                                    if actual != stage["ports"][port["name"]] and not (actual == ("collection", None) and stage["ports"][port["name"]][0] == "collection"):
                                        raise IncompleteProposal("STAGE_OUTPUT_TYPE_CHANGED", stage_id)
                                    if port["multiplicity"] == "optional" and len(item["members"]) > 1:
                                        raise IncompleteProposal("STAGE_OUTPUT_CARDINALITY", stage_id)
                        check_parallel_reads(current)
                        keys = list(dict.fromkeys(frame.write_log[snapshot[2]:]))
                        old_statuses = snapshot[0][2]
                        statuses = {key: intervals[len(old_statuses.get(key, [])):] for key, intervals in frame.status_intervals.items()
                                    if len(intervals) > len(old_statuses.get(key, []))}
                        if produced:
                            prepared[stage_id] = {"keys": keys, "cache": {key: deepcopy(frame.cache[key]) for key in keys},
                                                  "writes": {key: frame.writes[key] for key in keys},
                                                  "statuses": deepcopy(statuses), "effects": deepcopy(frame.effects[snapshot[1]:])}
                    except IncompleteProposal as error:
                        if error.code.startswith("AMBIGUOUS_PARALLEL"):
                            raise
                        state.update(state="unresolved" if error.unresolved else "failed", outputs={}, qualified=False)
                        self.reason(error.code, instance)
                    except (InvalidExpression, DecimalException, CgsError) as error:
                        if isinstance(error, CgsError) and error.status_code != 422:
                            raise
                        unsupported = not isinstance(error, CgsError)
                        state.update(state="unresolved" if unsupported else "failed", outputs={}, qualified=False)
                        self.reason("STAGE_CALCULATION_UNSUPPORTED" if unsupported else "INVALID_STAGE_OPERATION", instance)
                    finally:
                        self.restore(snapshot)
                else:
                    proposal = prepared.get(stage_id)
                    if state["state"] == "interrupted" and proposal is not None:
                        merge(current, proposal)
                    elif state["state"] in ("pending", "unresolved") and state["started"] and proposal is not None:
                        try:
                            completion = value(source["completion"])
                            if any(item["kind"] == "unknown" for item in state["outputs"].values()) or completion["kind"] == "unknown":
                                state["state"] = "unresolved"
                            elif completion["value"]:
                                merge(current, proposal)
                                state["state"] = "completed"
                            else:
                                state["state"] = "pending"
                            if state["state"] != "completed":
                                for effect in proposal["effects"]:
                                    self.reason("PROVISIONAL_STAGE_OPERATION", str(uuid5(NAMESPACE_URL, instance + effect["source_clause"])),
                                                actual=collection(effect["arguments"]))
                        except IncompleteProposal as error:
                            if error.code.startswith(("AMBIGUOUS_PARALLEL", "STALE_WORKING", "STATUS_STACKING")):
                                raise
                            state["state"] = "unresolved" if error.unresolved else "failed"
                            self.reason(error.code, instance)
                        except (InvalidExpression, DecimalException) as error:
                            state["state"] = "unresolved"
                            self.reason("STAGE_PREDICATE_UNSUPPORTED", instance)
                settle_ancestors(current)
            phase = None
            for stage_id in plan["order"]:
                state, source = states[stage_id], plan["stages"][stage_id]["source"]
                instance = str(uuid5(NAMESPACE_URL, identity + "/" + stage_id))
                stage_result = collection({"stage_name": {"kind": "text", "value": source.get("name", stage_id)},
                    "definition_stage": {"kind": "ref", "ref": {"id": stage_id, "kind": "stage"}},
                    "outputs": collection(state["outputs"])})
                self.reason("STAGE_" + state["state"].upper(), instance, actual=stage_result,
                    expected={"kind": "ref", "ref": {"id": source["mechanism_revision"], "kind": "definition_revision"}})
                if diagnostic := plan["join_diagnostics"][stage_id]:
                    self.reason(diagnostic, instance, actual=stage_result)
            expression = plan["source"]["expression"]
            if plan["predicate"]:
                condition = frame.value(expression)
                if condition["kind"] == "unknown" or not condition["value"]:
                    raise IncompleteProposal("MECHANISM_CONDITION_UNRESOLVED" if condition["kind"] == "unknown" else "MECHANISM_CONDITION_FAILED",
                                             expression.get("clause", identity), condition["kind"] == "unknown")
            else:
                frame.run(expression, identity)
            return {name: frame.value(node, output=name,
                        unresolved_output_units=plan["outputs"][name] == CONDITIONAL_QUANTITY_CHOICE)
                    for name, node in plan["source"].get("outputs", {}).items()}
        finally:
            self.scoped(reason_start, identity)
            frame.bindings, frame.special_value, frame.invoke, frame.read_hook, frame.lookup_hook = previous


def mechanism_preview_numeric(world_id, account_id, definition, request, revisions, *,
                              temporal_guard=False, describe_conditional_values=False):
    from django.db import connection, transaction
    from .drafts import _scoped_read
    from .models import WikiWorld
    from .wiki import wiki_access
    from .wiki_action_composition import WorkingFrame
    from .wiki_rule_preview import _result, _reason, project_author_result
    from .wiki_rule_revisions import matches_rule_time
    frame = request["frame"]
    tick = frame["time"]["terms"][0]["tick"]
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        if wiki.edit_counter != frame["source_edit"]:
            raise CgsError(409, "STALE_WIKI", "This Wiki changed before previewing.", conflict_revision=wiki.edit_counter)
        compiler = MechanismCompiler(wiki)
        try:
            subject = request["subject"]
            if subject["id"] != definition["entry"] or entry_for(wiki, subject["id"]).kind not in entry_kinds(subject["kind"]):
                raise InvalidExpression("A mechanism preview names its owning article as subject; participants are typed inputs.")
            plan = compiler.definition(definition)
            bindings = bind_inputs(wiki, definition, request["bindings"], request.get("inputs", {}))
            if not matches_rule_time(definition["effective"]["terms"], tick):
                return _result(frame, applicability="outside", revisions=revisions)
            working = WorkingFrame(wiki, request["bindings"], tick,
                describe_conditional_values=describe_conditional_values)
            from .wiki_fixed_temporal import world_has_history
            working.temporal_guard = temporal_guard and world_has_history(wiki)
            code = "MECHANISM_READY"
            try:
                with localcontext() as context:
                    context.prec = 50
                    context.traps[Inexact] = True
                    outputs = MechanismRuntime(working, compiler).execute(plan, bindings, definition["family"])
                if any(value["kind"] == "unknown" for value in outputs.values()):
                    code = "MECHANISM_OUTPUT_UNRESOLVED"
                    working.effects = []
            except IncompleteProposal as error:
                outputs, code = {}, error.code
                working.effects = []
            reasons = [_reason(code), *working.reasons]
            unsupported = any(reason["code"] in ("STAGE_PREDICATE_UNSUPPORTED", "STAGE_CALCULATION_UNSUPPORTED") for reason in reasons)
            return project_author_result(frame, revisions=[*revisions, *sorted(compiler.pins)], reasons=reasons,
                computation="unsupported" if unsupported else "complete",
                outcome={"type": "mechanism_outputs", "value": collection(outputs)}, effects=[] if unsupported else working.effects,
                dependencies=working.dependencies, limit_code="MECHANISM_PROJECTION_LIMIT")
        except (InvalidExpression, DecimalException):
            return _result(frame, applicability="undetermined", computation="unsupported", reasons=[_reason("INVALID_MECHANISM")])


def mechanism_preview(world_id, account_id, definition, request, revisions, *, provider_profile=None):
    from .wiki_preview_profiles import LEGACY_AUTHOR_FRAME_PROFILE
    from .wiki_fixed_temporal import NeedsJointFrameRead
    current_provider = provider_profile != LEGACY_AUTHOR_FRAME_PROFILE
    try:
        return mechanism_preview_numeric(world_id, account_id, definition, request, revisions,
            temporal_guard=current_provider, describe_conditional_values=current_provider)
    except NeedsJointFrameRead:
        from .wiki_temporal_frames import compute_working_frame
        from .wiki_rule_preview import project_author_result
        frame = request["frame"]
        result, capture = compute_working_frame(world_id, account_id, definition, request["bindings"],
            frame["time"]["terms"][0]["tick"], frame["source_edit"], request.get("inputs", {}))
        unsupported = any(reason["code"] in ("INVALID_MECHANISM", "UNSUPPORTED_WORKING_HISTORY", "STAGE_PREDICATE_UNSUPPORTED", "STAGE_CALCULATION_UNSUPPORTED") for reason in result["reasons"])
        return project_author_result(frame, revisions=[*revisions, *(row["definition_revision"] for row in result["dependencies"] if "definition_revision" in row)],
            reasons=result["reasons"], effects=[] if unsupported else result["effects"], dependencies=result["dependencies"],
            outcome=None if unsupported else {"type": "mechanism_outputs", "value": collection(result["outputs"])},
            computation="unsupported" if unsupported else "complete", limit_code="MECHANISM_PROJECTION_LIMIT")
