"""Source-pinned, pure, complete working proposals over shared histories.

Capture grows only when an actually consumed read or immutable definition is
missing. Every regional execution starts a fresh working frame; its ordered
writes and checks remain correlated. A partial case prefix is never a result.
"""
from copy import deepcopy
from decimal import DecimalException, Inexact, localcontext
import json
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import connection, transaction

from cgs.api import CgsError
from .drafts import _scoped_read
from .models import WikiLearnedAbility, WikiRuleRevision, WikiWorld
from .wiki import entry_for, reject, typed_value, wiki_access
from .wiki_action_composition import WorkingFrame, run_action_frame
from .wiki_expressions import InvalidExpression
from .wiki_fixed_temporal import capture_numeric_read, slot_has_history
from .wiki_mechanisms import MechanismCompiler, MechanismRuntime, bind_inputs, collection
from .wiki_preview_profiles import AUTHOR_FRAME_PROFILE
from .wiki_schema import FIELDS
from .wiki_temporal import SharedPlacement, TemporalProfileExceeded, UpperBound
from .wiki_temporal_expressions import _QueryFrame, _atom, _point, _uses_authored_units
from .wiki_temporal_grants import capture_grant_question, prepare_grant_question
from .wiki_temporal_inventory import prepare_captured_temporal_slot, read_author_inherited_temporal_slot
from .wiki_temporal_ordered import alias_question
from .wiki_temporal_reads import QUERY, _term
from .wiki_temporal_regions import RegionalValue, evaluate_regions
from .wiki_temporal_work import bounded_temporal_profile, temporal_continuation
from .wiki_work_budget import charge_nodes, retain_output


UNKNOWN = {"kind": "unknown", "reason": "The captured histories give different or unresolved values."}


class _NeedInput(Exception):
    def __init__(self, kind, identity):
        self.kind, self.identity = kind, identity


def _key(subject, field, qualifier):
    return json.dumps([subject, field, qualifier], sort_keys=True, separators=(",", ":"))


def _evidence_refs(snapshot, identities):
    kinds = {}
    for cap in snapshot["captures"]:
        for key, kind in (("declarations", "assertion"), ("events", "occurrence"), ("orders", "event_order"),
                ("boundaries", "history_boundary"), ("coverages", "history_coverage"), ("applied_ends", "applied_transition_end")):
            for row in cap.get(key, []):
                kinds[row["id"]] = kind
                if row.get("source_id"):
                    kinds[row["source_id"]] = "source"
        for row in cap.get("anchors", []):
            kinds[row["source_id"]] = "source"
    kinds.update((row["id"], row["kind"]) for row in snapshot["entries"])
    return [{"id": identity, "kind": kinds.get(identity, "canonical_evidence")} for identity in identities]


def _prepare_collection(snapshot):
    """Check every captured member and separately prove the unlisted remainder.

    The fresh logical member cannot match a declaration or a member-scoped
    certificate. Its absence therefore requires collection coverage throughout
    the applicable inheritance path; enumerating database rows proves nothing.
    """
    if snapshot.get("collection_inventory") is not True:
        raise ValueError("Retain the explicit inherited collection inventory.")
    slot = snapshot["slot"]
    values = {json.dumps(row["value"], sort_keys=True) for cap in snapshot["captures"]
        for row in cap.get("declarations", []) if row["field"] == slot["field"] and row["qualifier_id"] == slot["qualifier_id"]}
    reserved = values | {json.dumps(row.get("member_value"), sort_keys=True) for cap in snapshot["captures"] for row in cap.get("coverages", [])}
    sentinel = "@unlisted-member"
    while json.dumps(sentinel) in reserved:
        sentinel += ":fresh"
    readers = []
    for value in [*(json.loads(item) for item in sorted(values)), sentinel]:
        member = {**snapshot, "slot": {**slot, "member_value": value}}
        graph, reader = prepare_captured_temporal_slot(member)
        readers.append(reader)

    def evaluate(frame):
        members, evidence, unresolved = [], set(), False
        for index, reader in enumerate(readers):
            current = reader(frame)
            evidence.update(current.evidence)
            if current.state == "value" and index < len(readers) - 1:
                members.append(json.loads(current.value_json))
            elif current.state != "absent":
                unresolved = True
        return RegionalValue.known({"members": members, "unresolved": unresolved}, sorted(evidence))
    return graph, evaluate


class CapturedCompiler(MechanismCompiler):
    def __init__(self, wiki, source, entries, library):
        super().__init__(wiki, source, entry_resolver=entries)
        self.library = library

    def load(self, identity):
        if identity in self.active:
            raise InvalidExpression("Recursive mechanism references need a registered bounded solver.")
        if identity not in self.cache:
            if identity not in self.library:
                raise _NeedInput("revision", identity)
            self.active.add(identity)
            try:
                self.cache[identity] = self.definition(self.library[identity])
            finally:
                self.active.remove(identity)
        self.pins.add(identity)
        return self.cache[identity]


AUTHORED_UNIT_FRAME = "cgs.authored-unit-working-frame.v1"


class CapturedFrame(WorkingFrame):
    def capture_unit_conversion(self, source, target, context):
        if self.snapshot["profile"] != AUTHORED_UNIT_FRAME:
            return {"state": "missing"}
        from_unit, to_unit = source["unit_version"], target["unit_version"]
        scope = sorted(ref["id"] for ref in context)
        key = json.dumps([from_unit, to_unit, scope], separators=(",", ":"))
        captures = self.snapshot["unit_conversions"]
        if key not in captures:
            raise _NeedInput("conversion", (key, from_unit, to_unit, scope))
        return captures[key]

    def traversal(self, subject, connection):
        key = f"{subject}/{connection}"
        routes = self.snapshot.get("traversals", {})
        if key not in routes:
            raise _NeedInput("traversal", (key, subject, connection))
        return routes[key]

    def __init__(self, snapshot, region, readers):
        wiki = SimpleNamespace(pk=UUID(snapshot["world"]), edit_counter=snapshot["source_edit"])
        super().__init__(wiki, snapshot["bindings"], snapshot["tick"])
        self.snapshot, self.region, self.readers = snapshot, region, readers

    def entry_for(self, identity, kind=None):
        row = self.snapshot["entries"].get(str(identity))
        if row is None:
            raise _NeedInput("entry", str(identity))
        if kind is not None and row["kind"] != kind:
            reject("INVALID_ENTRY", "Choose an entry of the required type in this world.")
        return SimpleNamespace(pk=UUID(row["id"]), kind=row["kind"], wiki=self.wiki)

    def validate_raw(self, entry, field, raw, qualifier):
        descriptor = FIELDS[field]
        if qualifier is not None:
            if descriptor.qualifier_kind is None:
                reject("INVALID_QUALIFIER", "This field has no qualifier.")
            self.entry_for(qualifier["id"], descriptor.qualifier_kind)
        elif descriptor.qualifier_required:
            reject("INVALID_QUALIFIER", "Choose the field's qualifier.")
        if descriptor.target_kinds:
            target = self.entry_for(raw)
            if entry.kind not in descriptor.kinds or target.kind not in descriptor.target_kinds or (
                    field == "inherits_from" and target.kind != entry.kind) or target.pk == entry.pk:
                reject("INVALID_REFERENCE", "Choose a valid different linked entry.")
        else:
            typed_value(entry, field, raw)

    def read(self, subject, field, qualifier):
        key = self.key(subject, field, qualifier)
        if key not in self.cache:
            identity = _key(subject, field, qualifier)
            row = self.snapshot["reads"].get(identity)
            if row is None:
                raise _NeedInput("read", (identity, subject, field, qualifier))
            if row["kind"] == "numeric":
                atoms, evidence, dependency = deepcopy(row["value"])
                evidence = [{"id": item["id"], "kind": item["kind"]} for item in evidence]
            else:
                reader = self.readers[identity]
                value = reader(_QueryFrame(self.region, row["snapshot"]["query"]))
                evidence = _evidence_refs(row["snapshot"], value.evidence)
                if row["kind"] == "collection":
                    packet = json.loads(value.value_json)
                    atoms = [_atom(item, row["type"]) for item in packet["members"]]
                    if packet["unresolved"]:
                        atoms.append(UNKNOWN)
                else:
                    atoms = ([_atom(json.loads(value.value_json), row["type"])] if value.state == "value"
                        else [] if value.state == "absent" else [UNKNOWN])
            self.cache[key] = atoms, evidence
        atoms, evidence = self.cache[key]
        if self.read_hook is not None:
            self.read_hook(key, atoms)
        return list(atoms), evidence, {"subject": subject, "field": field, "qualifier": qualifier,
            "tick": self.tick, "evidence": [row["id"] for row in evidence], "evidence_refs": evidence, "absent": not atoms}


def _prepare(snapshot):
    if snapshot.get("kind") != "canonical_working_frame_question" or (
        snapshot.get("version"), snapshot.get("profile")) not in ((1, AUTHOR_FRAME_PROFILE), (2, AUTHORED_UNIT_FRAME)):
        raise ValueError("Retain the compatible captured working-frame reader.")
    points, constraints, readers, gates = set(), {}, {}, []

    def merge(graph, query):
        def alias(point):
            return alias_question(_point(query), point)
        points.update(alias(point) for point in graph.points)
        for term in graph.constraints:
            constraints.setdefault((alias(term.left), alias(term.right), term.upper), set()).update(term.evidence)

    for identity, row in snapshot["reads"].items():
        if row["kind"] == "numeric":
            continue
        cap = row["snapshot"]
        if cap["world"] != snapshot["world"] or cap["source_edit"] != snapshot["source_edit"]:
            raise ValueError("One working frame requires one captured canonical source.")
        graph, reader = _prepare_collection(cap) if row["kind"] == "collection" else prepare_captured_temporal_slot(cap)
        merge(graph, cap["query"])
        readers[identity] = reader
    for cap in snapshot["gates"]:
        if cap["world"] != snapshot["world"] or cap["source_edit"] != snapshot["source_edit"]:
            raise ValueError("Keep grant and proposal evidence at the same source.")
        graph, gate = prepare_grant_question(cap)
        merge(graph, cap["query"])
        gates.append((cap, gate))
    return SharedPlacement(points, [UpperBound(*key, tuple(sorted(refs))) for key, refs in sorted(constraints.items())]), readers, gates


def _case(snapshot, region, readers, gates):
    frame = CapturedFrame(snapshot, region, readers)
    definition = snapshot["definition"]
    compiler = CapturedCompiler(frame.wiki, snapshot["source_edit"], frame.entry_for, snapshot["library"])
    typed, compiled = None, None
    if definition.get("format_version") == 2:
        plan = compiler.definition(definition)
        typed = bind_inputs(frame.wiki, definition, snapshot["bindings"], snapshot["inputs"], entry_resolver=frame.entry_for)
        compiled = compiler, plan
    if definition["purpose"] == "use":
        status, gate_code = True, snapshot["grant_code"]
        if gate_code:
            status = False
        assessments = []
        for cap, gate in gates:
            purpose, query = cap["purpose"], cap["query"]
            value = gate(_QueryFrame(region, query))
            packet = json.loads(value.value_json) if value.state == "value" else {"status": "unresolved", "rules": []}
            answer = packet["status"]
            assessments.append({"purpose": purpose, "tick": query["tick"], "assessment": packet})
            refs = {}
            for read in cap["reads"]:
                for row in _evidence_refs(read["snapshot"], value.evidence):
                    if row["kind"] != "canonical_evidence" or row["id"] not in refs:
                        refs[row["id"]] = row
            for award in cap["awards"]:
                refs[award["id"]] = {"id": award["id"], "kind": "quest_award"}
            frame.dependencies.append({"grant": cap["grant"]["id"], "phase": purpose, "tick": query["tick"],
                "evidence": list(value.evidence), "evidence_refs": [refs.get(identity, {"id": identity, "kind": "canonical_evidence"}) for identity in value.evidence]})
            if answer == "failed":
                status, gate_code = False, "GRANT_REQUIRED" if purpose == "acquisition" else "RETENTION_REQUIREMENT_FAILED"
            elif answer not in ("passed", "outside") and status is not False:
                status, gate_code = None, "GRANT_UNRESOLVED" if purpose == "acquisition" else "RETENTION_UNRESOLVED"
        result = run_action_frame(frame, definition, compiled, typed,
            code=gate_code if status is False else None, classify_calculation=True)
        allowed, code, clause, effects, reasons, dependencies = result
        if status is None and allowed is not False:
            allowed, code, effects = None, gate_code, []
            reasons[0] = {**reasons[0], "code": code, "id": str(uuid5(NAMESPACE_URL, clause + code))}
        named = next((row["actual"]["members"] for row in reasons if row["code"] == "NAMED_OUTPUTS"), [])
        outputs = {named[index]["value"]: named[index + 1] for index in range(0, len(named), 2)}
        return RegionalValue.known({"allowed": allowed, "code": code, "clause": clause, "effects": effects,
            "outputs": outputs, "gates": assessments, "provisional": frame.effects, "reasons": reasons, "dependencies": dependencies})
    from .wiki_action_composition import IncompleteProposal
    try:
        with localcontext() as context:
            context.prec, context.traps[Inexact] = 50, True
            outputs = MechanismRuntime(frame, compiler).execute(plan, typed, definition["family"])
        unresolved = any(value["kind"] == "unknown" for value in outputs.values())
        code = "MECHANISM_OUTPUT_UNRESOLVED" if unresolved else "MECHANISM_READY"
        effects = [] if unresolved else frame.effects
    except IncompleteProposal as error:
        outputs, code, effects = {}, error.code, []
    except (InvalidExpression, DecimalException):
        outputs, code, effects = {}, "INVALID_MECHANISM", []
    frame.dependencies.extend({"definition_revision": identity} for identity in sorted(compiler.pins))
    return RegionalValue.known({"outputs": outputs, "code": code, "effects": effects,
        "provisional": frame.effects, "reasons": frame.reasons, "dependencies": frame.dependencies})


def _common_effects(cases):
    effects = [row["effects"] for row in cases]
    if len({len(row) for row in effects}) != 1:
        return [], True
    merged = deepcopy(effects[0])
    for index, effect in enumerate(merged):
        rows = [row[index] for row in effects]
        if any({key: value for key, value in row.items() if key != "arguments"} !=
                {key: value for key, value in effect.items() if key != "arguments"} for row in rows):
            return [], True
        diagnostics = {"before", "after"} if effect["operator"] in ("O17", "O18") else {"origin"} if effect["operator"] == "O21" else set()
        if any(row["arguments"].keys() != effect["arguments"].keys() for row in rows):
            return [], True
        for name, value in list(effect["arguments"].items()):
            if any(row["arguments"][name] != value for row in rows):
                if name not in diagnostics:
                    return [], True
                effect["arguments"][name] = deepcopy(UNKNOWN)
    return merged, False


def replay_working_frame(snapshot, *, progress=None):
    graph, readers, gates = _prepare(snapshot)
    resolution = evaluate_regions(graph, lambda region: _case(snapshot, region, readers, gates), progress=progress)
    cases = [json.loads(row.value.value_json) for row in resolution.alternatives if row.value.state == "value"]
    captured = {key: value for key, value in snapshot.items() if key not in ("id", "graph", "regions")}
    captured.update(graph=graph.snapshot(), regions=[{"conditions": [_term(term) for term in row.conditions],
        "state": row.value.state, "value_json": row.value.value_json, "evidence": list(row.value.evidence)} for row in resolution.alternatives])
    captured["id"] = str(uuid5(NAMESPACE_URL, json.dumps(captured, sort_keys=True, separators=(",", ":"))))
    if not cases:
        cases = [{"allowed": None, "code": "CANONICAL_HISTORY_CONFLICT", "effects": [], "reasons": [], "dependencies": [], "outputs": {}}]
    effects, conditional = _common_effects(cases)
    stage = snapshot["definition"]["expression"].get("clause", snapshot["definition"]["family"])
    codes = {row["code"] for row in cases}
    allowed = {row.get("allowed") for row in cases}
    allowed = next(iter(allowed)) if len(allowed) == 1 else None
    code = next(iter(codes)) if len(codes) == 1 else (
        "ACTIVATION_READY" if allowed is True else "ACTIVATION_NOT_READY" if allowed is False else "SHARED_HISTORY_PROPOSAL_UNRESOLVED")
    if snapshot["definition"]["purpose"] == "use" and allowed is not True:
        effects = []
    reasons = [{"id": str(uuid5(NAMESPACE_URL, captured["id"] + code)), "code": code, "clause": stage,
        "actual": None, "expected": None, "evidence": [], "parents": []},
        {"id": str(uuid5(NAMESPACE_URL, captured["id"] + "capture")), "code": "CAPTURED_WORKING_HISTORIES", "clause": stage,
        "actual": {"kind": "text", "value": captured["id"]}, "expected": None, "evidence": [], "parents": []}]
    if conditional:
        reasons.append({**reasons[1], "id": str(uuid5(NAMESPACE_URL, captured["id"] + "conditional")),
            "code": "CONDITIONAL_PROPOSAL_BUNDLES", "actual": deepcopy(UNKNOWN)})
    # Only an identical complete diagnostic is unconditional. The capture
    # retains every varying trace and provisional operation with its own case.
    for reason in cases[0]["reasons"]:
        if reason["code"] != code and all(reason in row["reasons"] for row in cases[1:]):
            reasons.append(reason)
    unsupported_codes = {"INVALID_MECHANISM", "OPERATION_CALCULATION_UNSUPPORTED", "STAGE_PREDICATE_UNSUPPORTED", "STAGE_CALCULATION_UNSUPPORTED"}
    if any(row["code"] in unsupported_codes or any(reason["code"] in unsupported_codes for reason in row["reasons"]) for row in cases):
        effects = []
        reasons.append({**reasons[1], "id": str(uuid5(NAMESPACE_URL, captured["id"] + "unsupported")),
            "code": "UNSUPPORTED_WORKING_HISTORY", "actual": deepcopy(UNKNOWN)})
    dependencies = {json.dumps(row, sort_keys=True): row for case in cases for row in case["dependencies"]}
    names = set().union(*(row.get("outputs", {}) for row in cases))
    outputs = {name: deepcopy(cases[0].get("outputs", {}).get(name, UNKNOWN)) if all(
        row.get("outputs", {}).get(name, UNKNOWN) == cases[0].get("outputs", {}).get(name, UNKNOWN) for row in cases) else deepcopy(UNKNOWN) for name in sorted(names)}
    if outputs and snapshot["definition"]["purpose"] == "use":
        reasons = [row for row in reasons if row["code"] != "NAMED_OUTPUTS"]
        reasons.append({**reasons[1], "id": str(uuid5(NAMESPACE_URL, captured["id"] + "outputs")),
            "code": "NAMED_OUTPUTS", "actual": collection(outputs)})
    return {"allowed": allowed, "code": code, "clause": stage, "effects": effects, "outputs": outputs,
        "reasons": reasons, "dependencies": list(dependencies.values())}, captured


@bounded_temporal_profile
def compute_working_frame(world_id, account_id, definition, bindings, tick, source_edit, inputs):
    from .wiki_operational_rules import field_type
    from .wiki_action_composition import validate_action
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        if wiki.edit_counter != source_edit:
            raise CgsError(409, "STALE_WIKI", "Reopen the current working proposal.")
        if definition["purpose"] == "use":
            validate_action(wiki, definition)
        else:
            MechanismCompiler(wiki).definition(definition)
        cache = temporal_continuation()
        descriptor = {"kind": "canonical_working_frame_question", "version": 1, "profile": AUTHOR_FRAME_PROFILE,
            "world": str(world_id), "principal": str(account_id), "source_edit": source_edit,
            "definition": definition, "bindings": bindings, "tick": tick, "inputs": inputs}
        from .wiki_mechanisms import roots
        if any(_uses_authored_units(root) for root in roots(definition)):
            descriptor.update(version=2, profile=AUTHORED_UNIT_FRAME)
        if cache is not None:
            cache.bind(descriptor)
        snapshot = cache.inventory() if cache is not None else None
        if snapshot is None:
            snapshot = {**descriptor, "entries": {}, "library": {}, "reads": {}, "gates": [], "grant_code": None}
            if descriptor["profile"] == AUTHORED_UNIT_FRAME:
                snapshot["unit_conversions"] = {}
            if cache is not None:
                cache.capture_inventory(snapshot)
        if definition["purpose"] == "use" and len(snapshot["gates"]) < 2:
            grant = WikiLearnedAbility.objects.select_related("character").filter(character_id=bindings["holder"]["id"],
                ability_id=definition["entry"], learned_at__lte=tick).first()
            if grant is None or (grant.ended_at is not None and tick >= grant.ended_at):
                snapshot["grant_code"] = "GRANT_REQUIRED" if grant is None else "ACCESS_ENDED"
            else:
                for purpose in ("acquisition", "retention")[len(snapshot["gates"]):]:
                    snapshot["gates"].append(capture_grant_question(grant, purpose, account_id, source_edit,
                        tick=grant.learned_at if purpose == "acquisition" else tick, _cache=cache))
                    if cache is not None:
                        cache.capture_inventory(snapshot)
        while True:
            charge_nodes()
            try:
                result, capture = replay_working_frame(snapshot, progress=cache.progress() if cache is not None else None)
                retain_output(capture)
                if cache is not None:
                    cache.store("capture", capture)
                if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
                    raise CgsError(409, "STALE_WIKI", "The proposal source changed while it was read.")
                return result, capture
            except _NeedInput as need:
                if sum(len(snapshot.get(key, {})) for key in ("entries", "library", "reads", "traversals", "unit_conversions")) >= 512:
                    raise TemporalProfileExceeded("working-frame captured inputs")
                if need.kind == "entry":
                    entry = entry_for(wiki, need.identity)
                    snapshot["entries"][need.identity] = {"id": str(entry.pk), "kind": entry.kind}
                elif need.kind == "traversal":
                    from .wiki_layouts import traversal_snapshot
                    key, subject, connection_id = need.identity
                    snapshot.setdefault("traversals", {})[key] = traversal_snapshot(wiki, subject, connection_id, tick)
                elif need.kind == "conversion":
                    from .wiki_unit_conversions import capture_conversion
                    key, from_unit, to_unit, scope = need.identity
                    snapshot["unit_conversions"][key] = capture_conversion(wiki, source_edit, from_unit, to_unit,
                        scope, {"kind": "tick", "tick": tick})
                elif need.kind == "revision":
                    revision = WikiRuleRevision.objects.filter(pk=need.identity, family__entry__wiki=wiki, source_edit__lte=source_edit).first()
                    if revision is None or revision.definition["purpose"] != "mechanism":
                        raise InvalidExpression("Choose a captured mechanism revision in this Wiki.")
                    snapshot["library"][need.identity] = revision.definition
                else:
                    from .wiki_unit_declarations import authored_unit_field
                    identity, subject, field, qualifier = need.identity
                    entry = entry_for(wiki, subject["id"])
                    if authored_unit_field(field) and snapshot["profile"] != AUTHORED_UNIT_FRAME:
                        snapshot.update(version=2, profile=AUTHORED_UNIT_FRAME, unit_conversions={})
                    if slot_has_history(wiki, entry, field, qualifier["id"] if qualifier else None, tick=tick):
                        many = FIELDS[field].many
                        _, cap = read_author_inherited_temporal_slot(world_id, account_id, subject["id"], field,
                            source_edit=source_edit, qualifier_id=qualifier["id"] if qualifier else None, tick=tick, _whole_collection=many)
                        kind = (("quantity", qualifier["id"]) if authored_unit_field(field) else
                            field_type(subject["kind"], field, ("ref", qualifier["kind"]) if qualifier else None,
                                       many or len(FIELDS[field].target_kinds) > 1))
                        snapshot["reads"][identity] = {"kind": "collection" if many else "temporal", "snapshot": cap, "type": kind}
                    else:
                        snapshot["reads"][identity] = {"kind": "numeric", "value": capture_numeric_read(entry, subject, field, qualifier, tick)}
                if cache is not None:
                    cache.capture_inventory(snapshot)


def evaluate_joint_action(world_id, account_id, definition, bindings, tick, source_edit, inputs):
    result, capture = compute_working_frame(world_id, account_id, definition, bindings, tick, source_edit, inputs)
    return tuple(result[key] for key in ("allowed", "code", "clause", "effects", "reasons", "dependencies"))


def read_working_frame_evidence(world_id, account_id, identity, *, historical=False, offset=0, limit=5):
    """Author-only lazy read of an owned completed artifact; never execute work."""
    from cgs.api import resource_unavailable
    from django.db.models import F, Func, IntegerField
    from .wiki_temporal_evidence import RegionPage, CapturedEvents
    from .models import WikiRuleWork
    if type(offset) is not int or type(limit) is not int or not 0 <= offset <= 256 or not 1 <= limit <= 10:
        raise ValueError("Read a bounded page of captured proposal cases.")

    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        work = WikiRuleWork.objects.filter(wiki_id=world_id, principal_id=account_id, kind="preview_rule", state="complete",
            payload__provider_profile=AUTHOR_FRAME_PROFILE, cursor__temporal__capture__id=str(identity)).exclude(payload__has_key="actor_scope").annotate(
                case_page=RegionPage(F("cursor__temporal__capture__regions"), offset=offset, end=offset + limit),
                case_count=Func(F("cursor__temporal__capture__regions"), function="jsonb_array_length", output_field=IntegerField()),
                captured_events=CapturedEvents(F("cursor__temporal__capture"))).values("source_edit", "wiki__edit_counter",
                    "cursor__temporal__capture__tick", "case_page", "case_count", "captured_events").order_by("pk").first()
        if work is None:
            raise resource_unavailable()
        if not historical and work["source_edit"] != work["wiki__edit_counter"]:
            raise CgsError(409, "STALE_WIKI", "Reopen the proposal or explicitly read its captured history.")
        return {"kind": "canonical_working_history_evidence", "version": 1, "profile": AUTHOR_FRAME_PROFILE,
            "id": str(identity), "source_edit": work["source_edit"], "tick": work["cursor__temporal__capture__tick"],
            "events": sorted(work["captured_events"], key=lambda row: row["id"]), "total_cases": work["case_count"],
            "next_offset": offset + limit if offset + limit < work["case_count"] else None,
            "cases": [{"conditions": row["conditions"],
                "state": row["state"], "result": json.loads(row["value_json"]) if row["value_json"] else None}
                for row in work["case_page"]]}
