"""Conditional shared responses from taught laws and captured point readings."""
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, NAMESPACE_URL, uuid5
from django.db import transaction
from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .services import digest_json
from .wiki import entry_for
from .wiki_actor_evidence import known_entries_for
from .wiki_actor_preview import partition_actor_reasons, actor_scope, belief_capture_signature, evidence_fingerprint
from .wiki_artifact_knowledge import public_artifact
from .wiki_expressions import InvalidExpression, signature
from .wiki_response_steps import compiled_profile, response_piece
from .wiki_responses import kinds, metadata, reference, unit
from .wiki_schema import ENTITY_KINDS
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_revisions import matches_rule_time
from .wiki_work_budget import charge_nodes


RESPONSE_PROFILE = "actor-response-v2.4"
EFFECTIVE_PROPERTY_RESPONSE_PROFILE = "actor-response-v2.5"
MODEL_RESPONSE_PROFILE = "actor-response-v2.6"
UNKNOWN = {"kind": "unknown", "reason": "Required permitted property knowledge is unresolved."}


class MissingPropertyKnowledge(Exception):
    def __init__(self, code):
        self.code = code


class PropertyKnowledgeLimit(Exception):
    pass


def compatible_law(definition, purpose, *, effective_property=False, model=False):
    formats = (7,) if model else (1, 2, 5) if effective_property and purpose == "property" else (1, 2)
    if (definition.get("format_version", 1) not in formats
            or definition.get("registry") != RATING_REGISTRY_V1
            or definition.get("purpose") != purpose or definition.get("result_domain") != purpose
            or definition.get("stages") or definition.get("outputs")
            or definition["expression"].get("kind") != "call"
            or definition["effective"].get("kind") != "constraints"
            or any(term["kind"] not in ("exact", "lower", "upper") for term in definition["effective"]["terms"])):
        raise InvalidExpression("This taught law requires its compatible conditional reader.")


class PropertyKnowledge:
    def __init__(self, actor, request, lessons, known, captured, artifacts):
        self.actor, self.request, self.lessons, self.known = actor, request, lessons, known
        self.captured, self.artifacts = captured, artifacts
        self.entries, self.observations, self.beliefs = {str(actor.pk)}, set(), set()
        self.evidence, self.definitions, self.pins = {}, {}, set()
        self.effective_property = request["_actor_profile"] in (EFFECTIVE_PROPERTY_RESPONSE_PROFILE, MODEL_RESPONSE_PROFILE)

    def use(self, row):
        candidates = {*row.public_refs, *(source["id"] for source in row.snapshot.get("definition", {}).get("source", []))}
        self.known.update(known_entries_for(self.actor, self.request["learned_by"], candidates, captured_at=self.request.get("_captured_at")))
        if not set(row.public_refs) <= self.known:
            raise resource_unavailable()
        self.entries.update(row.public_refs)
        public = public_artifact(row, self.known)
        if str(row.pk) not in self.artifacts:
            self.captured.append(public)
            self.artifacts.add(str(row.pk))
        return public

    def definition(self, identity):
        if identity not in self.definitions:
            rows = list(self.lessons.filter(format_version=1, snapshot__kind="definition_revision",
                snapshot__definition__purpose="property", snapshot__definition__entry=identity)[:513])
            if len(rows) > 512:
                raise PropertyKnowledgeLimit()
            applicable = []
            for row in rows:
                charge_nodes()
                definition = row.snapshot["definition"]
                if matches_rule_time(definition["effective"]["terms"], self.request["tick"]):
                    applicable.append(row)
            for row in applicable:
                self.use(row)
                self.pins.add(row.snapshot["revision"])
            versions = {(row.snapshot["revision"], digest_json(row.snapshot["definition"])) for row in applicable}
            if len(versions) != 1:
                raise MissingPropertyKnowledge("PROPERTY_PROFILE_KNOWLEDGE_REQUIRED" if not versions else "PROPERTY_PROFILE_CONFLICT")
            definition = applicable[0].snapshot["definition"]
            compatible_law(definition, "property", effective_property=self.effective_property)
            expression = definition["expression"]
            if (expression["operator"] != "O01" or expression["args"] or definition["roles"]
                    or unit(definition) not in ("scalar", identity)
                    or not isinstance(metadata(definition, "unit_label", "text")["value"], str)):
                raise InvalidExpression("This taught property needs its compatible explicit-value reader.")
            if definition.get("format_version") == 5:
                from .wiki_property_policies import property_policy
                property_policy(definition)
            elif (set(expression["bindings"]) != {"kinds", "unit", "unit_label", "inheritance"}
                    or metadata(definition, "inheritance", "text")["value"] != "none"):
                raise InvalidExpression("This taught property needs its compatible explicit-value reader.")
            allowed = kinds(definition)
            if not allowed or len(set(allowed)) != len(allowed) or any(kind not in ENTITY_KINDS for kind in allowed):
                raise InvalidExpression("This taught property needs compatible subject types.")
            self.definitions[identity] = SimpleNamespace(pk=UUID(applicable[0].snapshot["revision"]), definition=definition)
        return self.definitions[identity]

    def read(self, _wiki_id, receiver, identity, tick):
        declared = self.definition(identity)
        if receiver.kind not in kinds(declared.definition):
            return {"state": "unsupported", "value": None, "evidence": [], "property_id": identity}
        readings = self.lessons.filter(snapshot__subject__id=str(receiver.pk), snapshot__property=identity, snapshot__about_tick=tick)
        effective = declared.definition.get("format_version") == 5
        if effective:
            from .wiki_effective_property import ASSESSMENT_PROFILE
            readings = readings.filter(format_version=6, definition_revision_id=declared.pk,
                snapshot__kind="effective_property_assessment", snapshot__profile=ASSESSMENT_PROFILE)
        else:
            readings = readings.filter(format_version=3, property_value__isnull=False, snapshot__kind="property_reading")
        rows = list(readings[:513])
        if len(rows) > 512:
            raise PropertyKnowledgeLimit()
        values, evidence, unresolved = [], [], False
        for row in rows:
            charge_nodes()
            public = self.use(row)
            value = public["value"]
            if effective and public["state"] != "value":
                unresolved = True
                evidence.append({"id": str(row.pk)})
                continue
            if signature(value) != ("quantity", unit(declared.definition)):
                raise MissingPropertyKnowledge("PROPERTY_READING_TYPE_UNRESOLVED")
            if value not in values:
                values.append(value)
            evidence.append({"id": str(row.pk)})
            self.evidence[str(row.pk)] = {"id": str(row.pk), "kind": "artifact_observation", "value": value,
                "about_tick": public["about_tick"], "learned_at": public["learned_at"]}
        state = "conflict" if len(values) > 1 else "value" if values and not unresolved else "unresolved"
        return {"state": state, "value": values[0] if state == "value" else None,
            "evidence": evidence, "property_id": identity}


def diagnostic(code, identity, *, actual=None, evidence=()):
    return {"id": str(uuid5(NAMESPACE_URL, identity + "/" + code)), "code": code, "clause": None,
        "actual": actual, "expected": None, "evidence": list(evidence), "parents": []}


def evaluate_actor_response(world_id, account_id, request):
    with transaction.atomic():
        _scoped_read()
        actor, lessons, selected = actor_scope(world_id, account_id, request, full=True)
        if belief_capture_signature(actor, request) != request["_belief_capture"]:
            raise CgsError(409, "ACTOR_EVIDENCE_CHANGED", "Permitted beliefs changed after capture. Start a new knowledge check.")
        definition = selected.snapshot.get("definition", {}) if selected.format_version == 1 else {}
        if set(request["bindings"]) != {"receiver"} or set(request.get("inputs", {})) != {"delivered"}:
            raise CgsError(422, "INVALID_RESPONSE_INPUTS", "Choose one known receiver and an explicit delivered amount.")
        ref, delivered = request["bindings"]["receiver"], request["inputs"]["delivered"]
        candidates = {str(actor.pk), *selected.public_refs, ref["id"], *(source["id"] for source in definition.get("source", []))}
        known = known_entries_for(actor, request["learned_by"], candidates, captured_at=request.get("_captured_at"))
        if ref["id"] not in known:
            raise resource_unavailable()
        receiver = entry_for(actor.wiki, ref["id"])
        if receiver.kind != ref["kind"]:
            raise CgsError(422, "INVALID_RESPONSE_INPUTS", "Bind the receiver with its known entry type.")
        captured, artifacts = [], set()
        reader = PropertyKnowledge(actor, request, lessons, known, captured, artifacts)
        reader.entries.add(ref["id"])
        reader.use(selected)
        result = {"kind": "actor_result", "version": 2, "context": {"world": str(world_id), "actor": str(actor.pk),
            "learned_by": request["learned_by"], "tick": request["tick"], "evidence_version": ""},
            "revisions": [], "applicability": "applies", "computation": "complete",
            "outcome": {"type": "conditional_response_delta", "value": UNKNOWN}, "reasons": [], "effects": [],
            "coverage": "complete", "outstanding": [], "visible_dependencies": []}
        question = str(uuid5(NAMESPACE_URL, digest_json({key: value for key, value in request.items() if not key.startswith("_")})))
        try:
            # An actor asks for this taught formula's conditional prediction.
            # No other model or canonical reconciliation is consulted.
            model = request["_actor_profile"] == MODEL_RESPONSE_PROFILE
            compatible_law(definition, "response", model=model)
            expected = {"stimulus", "output"}
            if model:
                from .wiki_response_models import POLICIES
                expected.update(("baseline", "reconciliation"))
                if (reference(definition, "baseline", "response") == definition["entry"]
                        or metadata(definition, "reconciliation", "text")["value"] not in POLICIES):
                    raise InvalidExpression("Retain the disclosed baseline and reconciliation policy.")
            if (definition.get("roles") != {"receiver": "entity", "delivered": "quantity"}
                    or definition["expression"].get("operator") != "O18" or len(definition["expression"]["args"]) != 1
                    or set(definition["expression"]["bindings"]) != expected):
                raise InvalidExpression("This taught response needs its compatible conditional reader.")
            stimulus = reference(definition, "stimulus", "stimulus")
            revision = UUID(selected.snapshot["revision"])
            result["revisions"] = [str(revision)]
            if delivered["kind"] != "unknown" and (signature(delivered) != ("quantity", stimulus) or Decimal(delivered["decimal"]) < 0):
                raise CgsError(422, "INVALID_RESPONSE_INPUTS", "Use a nonnegative delivered amount in this response's stimulus unit.")
            if not matches_rule_time(definition["effective"]["terms"], request["tick"]):
                result.update(applicability="outside", outcome=None)
            elif delivered["kind"] == "unknown":
                raise MissingPropertyKnowledge("DELIVERY_INPUT_UNRESOLVED")
            else:
                candidate = SimpleNamespace(pk=revision, definition=definition, revision=None,
                    family=SimpleNamespace(entry_id=definition["entry"], entry=SimpleNamespace(name="Taught response")))
                profile = compiled_profile(actor.wiki, candidate, request["tick"], property_resolver=reader.definition)
                if receiver.kind not in profile["allowed"]:
                    result.update(applicability="outside", outcome=None, reasons=[diagnostic("RECEIVER_OUTSIDE_PROFILE", question)])
                    piece = None
                else:
                    piece = response_piece(actor.wiki, candidate, profile, ref["id"], receiver.kind, Decimal(delivered["decimal"]), [], False,
                        [ref["id"]], stimulus, definition["expression"]["clause"], question, request["tick"],
                        property_reader=reader.read, evidence_kind="artifact_observation")
                row = piece["row"] if piece else {"state": "outside"}
                if row["state"] == "ready":
                    result.update(outcome={"type": "conditional_response_delta", "value": row["delta"]}, effects=[piece["operation"]],
                        reasons=[diagnostic("CONDITIONAL_RESPONSE_READY", question, actual=delivered)])
                elif row["state"] == "unsupported":
                    result.update(computation="unsupported", outcome=None, coverage="partial", outstanding=[row["reason"]])
                elif row["state"] != "outside":
                    result["reasons"] = [diagnostic("PROPERTY_READING_CONFLICT" if row["state"] == "conflict" else "PROPERTY_READING_REQUIRED", question)]
        except MissingPropertyKnowledge as error:
            result["reasons"] = [diagnostic(error.code, question)]
        except PropertyKnowledgeLimit:
            result.update(computation="exhausted", outcome=None, coverage="partial", outstanding=["The permitted property knowledge exceeds the bounded reader profile."])
        except InvalidExpression as error:
            result.update(computation="unsupported", outcome=None, coverage="partial", outstanding=[str(error)])
        except (KeyError, ValueError, TypeError):
            result.update(computation="unsupported", outcome=None, effects=[], coverage="partial", outstanding=["This captured response requires its compatible typed reader."])
        result["revisions"] = list(dict.fromkeys([*result["revisions"], *sorted(reader.pins)]))
        result["visible_dependencies"] = [{"id": identity, "kind": "artifact_observation"} for identity in sorted(artifacts)]
        if len(result["visible_dependencies"]) > 512 or len(result["revisions"]) > 512:
            result.update(computation="exhausted", outcome=None, effects=[], coverage="partial", revisions=result["revisions"][:512],
                visible_dependencies=result["visible_dependencies"][:512], outstanding=["The permitted response projection limit was reached."])
        public_request = {key: value for key, value in request.items() if not key.startswith("_")}
        values = sorted(reader.evidence.values(), key=lambda value: value["id"])
        active_profile = request["_actor_profile"]
        result["context"]["evidence_version"] = digest_json({"profile": active_profile, "request": public_request, "artifacts": captured, "values": values})
        extra_pages = partition_actor_reasons(result)
        authorization = {"fingerprint_version": 2, "entries": sorted(reader.entries), "artifacts": sorted(artifacts), "observations": [], "beliefs": []}
        authorization["fingerprint"] = evidence_fingerprint(actor, authorization)
        return {"public": result, "reason_pages": extra_pages, "authorization": authorization, "capture": {"profile": active_profile, "artifacts": captured, "values": values}}
