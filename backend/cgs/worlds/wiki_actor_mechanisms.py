"""Ordered hypothetical mechanisms over independently captured bodies and values."""
from decimal import Decimal, DecimalException, Inexact, localcontext
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import transaction
from cgs.api import resource_unavailable
from .drafts import _scoped_read
from .models import WikiEntry, WikiWorld
from .services import digest_json
from .wiki import entry_for, typed_value
from .wiki_actor_evidence import known_entries_for
from .wiki_actor_preview import partition_actor_reasons, ActorReader, actor_scope, belief_capture_signature, evidence_fingerprint
from .wiki_artifact_knowledge import public_artifact
from .wiki_action_composition import IncompleteProposal, WorkingFrame, compile_action, quantity
from .wiki_grant_knowledge import USE_PROFILE, actor_grant_gate
from .wiki_expressions import UNITS, InvalidExpression
from .wiki_mechanisms import MechanismCompiler, MechanismRuntime, bind_inputs, collection
from .wiki_operational_rules import entry_kinds, field_type
from .wiki_rule_revisions import matches_rule_time
from .wiki_schema import ENTITY_KINDS, FIELDS
from .wiki_work_budget import charge_nodes
from .wiki_unit_knowledge import CapturedUnitRates


MECHANISM_PROFILE = "actor-mechanism-v2.2"
CONDITIONAL_VALUE_PROFILE = "actor-conditional-values-v1"
UNKNOWN = {"kind": "unknown", "reason": "Required permitted mechanism evidence is unresolved."}


def references(value):
    pending = [value]
    while pending:
        item = pending.pop(); charge_nodes()
        if item.get("kind") == "ref":
            yield item["ref"]
        elif item.get("kind") == "collection":
            pending.extend(item["members"])


class CompositionReader(ActorReader):
    def value_type(self, ref, key, qualifier):
        if key in ("resource_amount", "movement_amount"):
            if not qualifier or qualifier["kind"] != "resource" or not set(entry_kinds(ref["kind"])) <= set(FIELDS[key].kinds):
                raise InvalidExpression("Choose a typed resource balance and resource qualifier.")
            # This is the registered balance-slot unit, not a lookup of the
            # world's current display unit or any inherited canonical value.
            return "quantity", qualifier["id"]
        return super().value_type(ref, key, qualifier)


class ActorWorkingFrame(WorkingFrame):
    def traversal(self, subject, connection):
        # Place knowledge alone does not disclose a measured position or a route.
        return None

    def capture_unit_conversion(self, source, target, context):
        return self.unit_rates.at(self.tick, source, target, context)

    def __init__(self, wiki, bindings, tick, reader, unit_rates):
        super().__init__(wiki, bindings, tick)
        self.reader = reader
        self.unit_rates = unit_rates

    def read(self, subject, field, qualifier):
        key = self.key(subject, field, qualifier)
        if key not in self.cache:
            atoms, evidence, _ = self.reader.read(subject, field, qualifier)
            # Ordinary point observations do not certify absence or a complete
            # repeated graph. Keep those frontiers unresolved during proposals.
            if FIELDS[field].target_kinds and (FIELDS[field].many or not atoms):
                atoms = [*atoms, UNKNOWN]
            self.cache[key] = atoms, evidence
        atoms, evidence = self.cache[key]
        if self.read_hook is not None:
            self.read_hook(key, atoms)
        return list(atoms), evidence, {"subject": subject, "field": field, "qualifier": qualifier, "tick": self.tick,
            "evidence": [item["id"] for item in evidence], "absent": not atoms}

    def permitted_conditional_literal(self, value):
        # The reviewed lesson supplies the expression. A speculative arm does
        # not establish an independently learned value or denomination pin.
        pending = [value]
        while pending:
            atom = pending.pop()
            charge_nodes()
            if atom["kind"] == "collection":
                pending.extend(atom["members"])
            elif atom["kind"] == "ref":
                if atom["ref"]["kind"] not in (*ENTITY_KINDS, "character", "entity") or atom["ref"]["id"] not in self.reader.known:
                    return UNKNOWN
            elif atom["kind"] == "quantity":
                if atom.get("unit_version") or atom.get("unit_label"):
                    return UNKNOWN
                try:
                    unit_id = str(UUID(atom["unit"]))
                except ValueError:
                    continue
                if unit_id not in self.reader.known:
                    return UNKNOWN
        return value

    def validate_value(self, subject, field, qualifier, value):
        identities = {subject["id"], *([qualifier["id"]] if qualifier else []),
            *([value["ref"]["id"]] if value["kind"] == "ref" else [])}
        if not identities <= self.reader.known:
            raise resource_unavailable()
        self.reader.entries.update(identities)
        entry = entry_for(self.wiki, subject["id"])
        descriptor = FIELDS[field]
        if qualifier:
            entry_for(self.wiki, qualifier["id"], descriptor.qualifier_kind)
        elif descriptor.qualifier_required:
            raise InvalidExpression("Choose the field's required qualifier.")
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
            result = quantity(amount, unit, value.get("unit_version"), value.get("unit_label"))
        elif value["kind"] == "ref":
            raw, result = value["ref"]["id"], value
        else:
            raw, result = value["value"], value
        # Catalog constraints are shared with author writes. The author helper
        # typed_assertion also reads canonical unit facts; actor proposals must not.
        typed_value(entry, field, raw)
        return result


class MissingMechanismKnowledge(InvalidExpression):
    def __init__(self, identity):
        self.identity = identity
        super().__init__("A required mechanism body has not been disclosed in this captured knowledge.")


class CapturedCompiler(MechanismCompiler):
    def __init__(self, wiki, actor, request, lessons, reader, captured, artifacts):
        super().__init__(wiki)
        self.actor, self.request, self.lessons, self.reader = actor, request, lessons, reader
        self.captured, self.artifacts = captured, artifacts

    def load(self, identity):
        if identity in self.active:
            raise InvalidExpression("Recursive mechanism references need a registered bounded solver.")
        if identity not in self.cache:
            lesson = self.lessons.filter(definition_revision_id=identity).first()
            if lesson is None:
                raise MissingMechanismKnowledge(identity)
            if lesson.format_version != 1:
                raise InvalidExpression("This captured mechanism needs a compatible reader.")
            self.reader.known.update(lesson.public_refs)
            source_ids = [source["id"] for source in lesson.snapshot.get("definition", {}).get("source", [])]
            if lesson.learning_source_id:
                source_ids.append(str(lesson.learning_source_id))
            self.reader.known.update(known_entries_for(self.actor, self.request["learned_by"], source_ids,
                captured_at=self.request.get("_captured_at")))
            public = public_artifact(lesson, self.reader.known)
            definition = public.get("definition")
            if definition is None or definition["purpose"] != "mechanism":
                raise InvalidExpression("Choose a captured mechanism revision.")
            self.reader.entries.update(lesson.public_refs)
            self.artifacts.add(str(lesson.pk)); self.captured.append(public)
            self.active.add(identity)
            try:
                self.cache[identity] = self.definition(definition)
            finally:
                self.active.remove(identity)
        self.pins.add(identity)
        return self.cache[identity]


def reason(code, identity, *, actual=None, expected=None, evidence=()):
    return {"id": str(uuid5(NAMESPACE_URL, identity + "/" + code)), "code": code, "clause": None,
        "actual": actual, "expected": expected, "evidence": list(evidence), "parents": []}


def evaluate_actor_mechanism(world_id, account_id, request):
    from cgs.api import CgsError
    profile = request.get("_actor_profile", MECHANISM_PROFILE)
    activation = profile == USE_PROFILE
    purpose = "use" if activation else "mechanism"
    outcome_type = "activation_eligibility" if activation else "mechanism_outputs"
    with transaction.atomic():
        _scoped_read()
        actor, lessons, selected = actor_scope(world_id, account_id, request, full=True)
        if belief_capture_signature(actor, request) != request["_belief_capture"]:
            raise CgsError(409, "ACTOR_EVIDENCE_CHANGED", "Permitted beliefs changed after capture. Start a new knowledge check.")
        bound_refs = [*request["bindings"].values(), *(ref for value in request.get("inputs", {}).values() for ref in references(value))]
        definition = selected.snapshot.get("definition", {}) if selected.format_version == 1 else {}
        candidates = {*selected.public_refs, str(actor.pk), *(ref["id"] for ref in bound_refs),
            *(source["id"] for source in definition.get("source", []))}
        known = known_entries_for(actor, request["learned_by"], candidates, captured_at=request.get("_captured_at"))
        if any(ref["id"] not in known for ref in bound_refs):
            raise resource_unavailable()
        for ref in bound_refs:
            if not WikiEntry.objects.filter(pk=ref["id"], wiki_id=world_id, author_only=False, kind__in=entry_kinds(ref["kind"])).exists():
                raise resource_unavailable()
        reader = CompositionReader(actor, request, known)
        reader.entries.update(selected.public_refs); reader.entries.update(ref["id"] for ref in bound_refs)
        public = public_artifact(selected, known)
        captured, artifacts = [public], {str(selected.pk)}
        result = {"kind": "actor_result", "version": 2, "context": {"world": str(world_id), "actor": str(actor.pk),
            "learned_by": request["learned_by"], "tick": request["tick"], "evidence_version": ""},
            "revisions": [selected.snapshot["revision"]] if definition else [], "applicability": "undetermined",
            "computation": "complete", "outcome": None, "reasons": [], "effects": [], "coverage": "complete", "outstanding": [], "visible_dependencies": []}
        wiki = WikiWorld.objects.get(pk=world_id)
        compiler = CapturedCompiler(wiki, actor, request, lessons, reader, captured, artifacts)
        unit_rates = CapturedUnitRates(lessons, reader, captured, artifacts)
        frame = ActorWorkingFrame(wiki, request["bindings"], request["tick"], reader, unit_rates)
        frame.describe_conditional_values = request.get("_conditional_value_profile") == CONDITIONAL_VALUE_PROFILE
        frame.conditional_literal = frame.permitted_conditional_literal
        try:
            definition = public.get("definition")
            if (definition is None or definition.get("format_version", 1) not in ((1, 2) if activation else (2,))
                    or definition["purpose"] != purpose):
                raise InvalidExpression("Choose a captured definition supported by this actor profile.")
            terms = definition["effective"].get("terms", [])
            if definition["effective"]["kind"] != "constraints" or any(term["kind"] not in ("exact", "lower", "upper") for term in terms):
                raise InvalidExpression("This time constraint needs its registered actor time profile.")
            result["applicability"] = "applies" if matches_rule_time(terms, request["tick"]) else "outside"
            if result["applicability"] == "applies":
                legacy = definition.get("format_version", 1) == 1
                if legacy:
                    from .wiki_rule_eligibility import RATING_REGISTRY_V1
                    if (definition["registry"] != RATING_REGISTRY_V1 or request.get("inputs") or
                            set(request["bindings"]) != set(definition["roles"]) or any(
                                request["bindings"][name]["kind"] != kind for name, kind in definition["roles"].items())):
                        raise InvalidExpression("Bind every required legacy activation role with its declared type.")
                    compile_action(definition)
                else:
                    plan = compiler.definition(definition) if not activation else None
                    values = bind_inputs(wiki, definition, request["bindings"], request.get("inputs", {}))
                if activation:
                    holder = request["bindings"].get("holder") if legacy else values.get("holder", {}).get("ref")
                    gate, allowed, evidence = actor_grant_gate(lessons, request, definition, reader, captured, artifacts, holder)
                    if allowed is not True:
                        frame.evidence = evidence
                        raise IncompleteProposal(gate, definition["family"], allowed is None)
                    frame.authorized_payer_id = holder["id"]
                    frame.reasons.append(reason(gate, definition["family"], evidence=evidence))
                    if not legacy:
                        plan = compiler.definition(definition)
                with localcontext() as context:
                    context.prec = 50; context.traps[Inexact] = True
                    if legacy:
                        frame.run(definition["expression"], definition["family"])
                        outputs = {}
                    else:
                        outputs = MechanismRuntime(frame, compiler).execute(plan, values, definition["family"])
                code = "ACTIVATION_READY" if activation else "MECHANISM_READY"
                if any(value["kind"] == "unknown" for value in outputs.values()):
                    code = "MECHANISM_OUTPUT_UNRESOLVED"; frame.effects = []
                if activation and outputs:
                    frame.reasons.append(reason("NAMED_OUTPUTS", definition["family"], actual=collection(outputs)))
                outcome = (UNKNOWN if code == "MECHANISM_OUTPUT_UNRESOLVED" else {"kind": "boolean", "value": True}) if activation else collection(outputs)
                result.update(outcome={"type": outcome_type, "value": outcome}, effects=frame.effects,
                    reasons=[reason(code, definition["family"]), *frame.reasons])
        except MissingMechanismKnowledge as error:
            result.update(outcome={"type": outcome_type, "value": UNKNOWN},
                reasons=[reason("MECHANISM_KNOWLEDGE_REQUIRED", error.identity, expected={"kind": "ref", "ref": {"id": error.identity, "kind": "definition_revision"}})],
                outstanding=[str(error)])
        except IncompleteProposal as error:
            result.update(outcome={"type": outcome_type, "value": UNKNOWN if error.unresolved else {"kind": "boolean", "value": False}},
                reasons=[reason(error.code, definition["family"], actual=frame.actual, expected=frame.expected, evidence=frame.evidence),
                    *[{**item, "code": "PROVISIONAL_STEP"} if item["code"] == "OPERATION_PROPOSED" else item for item in frame.reasons]])
        except (InvalidExpression, DecimalException) as error:
            result.update(computation="unsupported", outcome=None, outstanding=[str(error)])
        if any(item["code"] in ("STAGE_PREDICATE_UNSUPPORTED", "STAGE_CALCULATION_UNSUPPORTED") for item in result["reasons"]):
            result.update(computation="unsupported", outcome=None, effects=[],
                reasons=[reason("MECHANISM_CALCULATION_UNSUPPORTED", definition["family"]),
                    *[{**item, "code": "PROVISIONAL_STEP"} if item["code"] == "OPERATION_PROPOSED" else item
                        for item in result["reasons"] if item["code"] not in ("MECHANISM_READY", "ACTIVATION_READY")]],
                outstanding=["A stage calculation could not complete under the captured exact calculation profile."])
        result["revisions"] = list(dict.fromkeys([*result["revisions"], *sorted(compiler.pins)]))
        result["visible_dependencies"] = [{"id": identity, "kind": "artifact_observation"} for identity in sorted(artifacts)] + [
            {"id": identity, "kind": row["kind"]} for identity, row in sorted(reader.evidence.items())]
        if len(result["effects"]) > 512 or len(result["revisions"]) > 512 or len(result["visible_dependencies"]) > 512:
            result.update(computation="exhausted", outcome=None, effects=[], reasons=[], revisions=result["revisions"][:512],
                visible_dependencies=result["visible_dependencies"][:512], coverage="partial", outstanding=["The permitted mechanism projection limit was reached."])
        public_request = {key: value for key, value in request.items() if not key.startswith("_")}
        evidence = sorted(reader.evidence.values(), key=lambda item: item["id"])
        result["context"]["evidence_version"] = digest_json({"profile": profile, "request": public_request, "artifacts": captured, "values": evidence})
        extra_pages = partition_actor_reasons(result)
        authorization = {"fingerprint_version": reader.fingerprint_version,
            "entries": sorted(reader.entries), "artifacts": sorted(artifacts),
            "observations": sorted(reader.observations), "beliefs": sorted(reader.beliefs)}
        authorization["fingerprint"] = evidence_fingerprint(actor, authorization)
        return {"public": result, "reason_pages": extra_pages, "authorization": authorization, "capture": {"profile": profile, "artifacts": captured, "values": evidence}}
