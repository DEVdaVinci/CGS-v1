"""Version 2 knowledge-scoped pure previews. Canonical values never fill missing evidence."""
from copy import deepcopy
from decimal import Decimal
import json
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from django.db import transaction
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Exists, F, Func, OuterRef, Q
from django.db.models.functions import JSONObject
from django.contrib.postgres.aggregates import ArrayAgg
from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiEntry, WikiProposition
from .services import digest_json
from .wiki import wiki_access
from .wiki_actor_evidence import eligible_observations, known_entries_for, known_entry_query
from .wiki_artifact_knowledge import VisibleArtifactReferences, eligible_artifacts, public_artifact, public_references
from .wiki_expressions import InvalidExpression, evaluate_expression, validate_expression
from .wiki_operational_rules import entry_kinds, field_type
from .wiki_rule_eligibility import RATING_REGISTRY_V1, compile_rating_requirements
from .wiki_rule_revisions import matches_rule_time
from .wiki_rule_wire import actor_validator, within_rule_shape_limits
from .wiki_schema import ACTORS, FIELDS
from .wiki_work_budget import charge_nodes
from .wiki_work_control import JsonbFingerprint


UNKNOWN = {"kind": "unknown", "reason": "Required permitted evidence is unresolved."}
ACTOR_PROFILE = "actor-pure-v2.1"


def actor_scope(world_id, account_id, request, *, full=False):
    wiki_access(world_id, account_id)
    actor = WikiEntry.objects.filter(pk=request["actor"], wiki_id=world_id, author_only=False, kind__in=ACTORS).first()
    if actor is None:
        raise resource_unavailable()
    lessons = eligible_artifacts(actor, request["learned_by"], captured_at=request.get("_captured_at"))
    selection = lessons.filter(pk=request["definition_observation"], definition_revision__isnull=False)
    selected = (selection if full else selection.only("id", "public_refs")).first()
    if selected is None:
        raise resource_unavailable()
    return actor, lessons, selected


def validate_request(request):
    if not within_rule_shape_limits(request) or not actor_validator("ActorRequest").is_valid(request):
        raise CgsError(422, "VALIDATION_FAILED", "Provide a valid version 2 actor preview.")


def authorize_result(world_id, account_id, request, authorization):
    """Small current-visibility projection, without loading canonical values or lesson bodies."""
    actor, lessons, _ = actor_scope(world_id, account_id, request)
    entries = authorization.get("entries", [])
    if public_references(world_id, entries) != set(entries):
        raise resource_unavailable()
    if known_entries_for(actor, request["learned_by"], entries, captured_at=request.get("_captured_at")) != set(entries):
        raise resource_unavailable()
    ids = authorization.get("artifacts", [])
    if lessons.filter(pk__in=ids).count() != len(ids):
        raise resource_unavailable()
    ids = authorization.get("observations", [])
    if eligible_observations(actor, request["learned_by"]).filter(pk__in=ids).count() != len(ids):
        raise resource_unavailable()
    ids = authorization.get("beliefs", [])
    if permitted_beliefs(actor, request).filter(pk__in=ids).count() != len(ids):
        raise resource_unavailable()
    if authorization.get("fingerprint_version") == 3:
        from .wiki_actor_authority_temporal import eligible_date_reports
        ids = authorization.get("reports", [])
        if eligible_date_reports(actor, request).filter(pk__in=ids).count() != len(ids):
            raise resource_unavailable()
    if authorization.get("fingerprint") != evidence_fingerprint(actor, authorization):
        raise CgsError(409, "ACTOR_EVIDENCE_CHANGED", "Captured permitted evidence changed. Start a new knowledge check.")


def evidence_fingerprint(actor, authorization):
    from .models import WikiArtifactObservation, WikiObservation, WikiEventReport
    version = authorization.get("fingerprint_version", 1)
    if version not in (1, 2, 3, 4, 5):
        raise CgsError(422, "COMPATIBLE_READER_REQUIRED", "This evidence capture requires a compatible reader.")
    # Small SQL hashes preserve complete snapshots without transferring their bodies
    # through result/status control callers. This fence is private audit metadata.
    artifact_fields = ["id", "snapshot_hash", "format_version", "learned_at", "author_only", "public_refs"]
    if version == 5:
        artifact_fields.append("unit_conversion_revision_id")
    artifacts = WikiArtifactObservation.objects.filter(observer=actor, pk__in=authorization["artifacts"]).annotate(
        snapshot_hash=JsonbFingerprint("snapshot")).order_by("pk").values(*artifact_fields)
    observation_fields = ["id", "value", "recorded_unit", "about_tick", "learned_at", "author_only", "assertion_id", "claim_id"]
    belief_fields = ["id", "subject_id", "field", "qualifier_id", "value", "recorded_unit", "about_tick", "from_tick", "evidence_id", "author_only"]
    if version in (4, 5):
        observation_fields.extend(("unit_version_id", "unit_is_intrinsic"))
        belief_fields.extend(("unit_version_id", "unit_is_intrinsic"))
    observations = WikiObservation.objects.filter(observer=actor, pk__in=authorization["observations"]).order_by(
        "pk").values(*observation_fields)
    if version == 1:
        belief_fields.append("until_tick")
    beliefs = WikiProposition.objects.filter(holder=actor, pk__in=authorization["beliefs"]).order_by("pk").values(*belief_fields)
    support = WikiProposition.additional_evidence.through.objects.filter(wikiproposition_id__in=authorization["beliefs"]).order_by(
        "wikiproposition_id", "wikiobservation_id").values("wikiproposition_id", "wikiobservation_id")
    content = {"artifacts": list(artifacts), "observations": list(observations), "beliefs": list(beliefs), "support": list(support)}
    if authorization.get("fingerprint_version") == 3:
        content["reports"] = list(WikiEventReport.objects.filter(observer=actor, pk__in=authorization["reports"]).order_by("pk").values(
            "id", "event_id", "reported_tick", "earliest_tick", "latest_tick", "learned_at", "author_only"))
    return digest_json(json.loads(json.dumps(content, cls=DjangoJSONEncoder)))


class ActorReader:
    @property
    def fingerprint_version(self):
        return 5 if self.rate_capture else 4 if self.unit_capture else 2

    def __init__(self, actor, request, known):
        self.actor, self.request, self.known = actor, request, known
        self.evidence, self.observations, self.beliefs, self.entries = {}, set(), set(), {str(actor.pk)}
        self.unit_capture = False
        self.rate_capture = False

    def value_type(self, ref, key, qualifier):
        return field_type(ref["kind"], key, ("ref", qualifier["kind"]) if qualifier else None,
                          FIELDS[key].many or len(FIELDS[key].target_kinds) > 1)

    def read(self, ref, key, qualifier, *, member=None):
        identities = {ref["id"], *([qualifier["id"]] if qualifier else [])}
        if not identities <= self.known:
            raise resource_unavailable()
        self.entries.update(identities)
        kind, unit = self.value_type(ref, key, qualifier)
        values, evidence = [], []
        observations = eligible_observations(self.actor, self.request["learned_by"], captured_at=self.request.get("_captured_at"))
        observations = observations.filter(about_tick=self.request["tick"], assertion__entry_id=ref["id"],
            assertion__field=key, assertion__qualifier_id=qualifier["id"] if qualifier else None)
        # A heard claim is not automatically an accepted belief. Observed assertions
        # retain their captured value; explicit propositions represent the actor's stance.
        from .wiki_unit_declarations import authored_unit_field, measurement_atom

        authored = authored_unit_field(key)
        fields = ["id", "value", "recorded_unit", "about_tick", "learned_at"]
        if authored:
            self.unit_capture = True
            fields.extend(("unit_version_id", "unit_is_intrinsic"))
        observations = observations.only(*fields)
        beliefs = permitted_beliefs(self.actor, self.request).filter(subject_id=ref["id"], field=key,
            qualifier_id=qualifier["id"] if qualifier else None).prefetch_related("additional_evidence").order_by("id")
        if member is not None:
            observations = observations.filter(value=member)
            beliefs = beliefs.filter(value=member)
        rows = []
        for row in observations[:513]:
            charge_nodes()
            rows.append((row, "observation"))
        for row in beliefs[:513]:
            charge_nodes()
            rows.append((row, "belief"))
            self.observations.update(str(item.pk) for item in row.additional_evidence.all())
            if row.evidence_id:
                self.observations.add(str(row.evidence_id))
        if len(rows) > 512:
            raise InvalidExpression("The permitted field evidence exceeds this reader profile.")
        for row, source_kind in rows:
            if kind == "ref" and row.value not in self.known:
                self.known.update(known_entries_for(self.actor, self.request["learned_by"], [row.value], captured_at=self.request.get("_captured_at")))
                if row.value not in self.known:
                    continue
            if row.value is None:
                atom = UNKNOWN
            elif kind == "quantity":
                decimal = format(Decimal(row.value), "f")
                if authored:
                    # Actor knowledge uses only this permitted observation's
                    # immutable pin. A later unit declaration cannot bind it.
                    pinned = str(row.unit_version_id) if row.unit_version_id and not row.unit_version.author_only else None
                    atom = measurement_atom(decimal, unit, [
                        {"unit_version": pinned, "unit_is_intrinsic": row.unit_is_intrinsic, "unit_label": row.recorded_unit}])
                else:
                    atom = {"kind": kind, "decimal": decimal, "unit": unit}
            elif kind == "ref":
                atom = {"kind": kind, "ref": {"id": row.value, "kind": unit}}
                self.entries.add(row.value)
            else:
                atom = {"kind": kind, "value": row.value}
            if atom not in values:
                values.append(atom)
            identity = str(row.pk)
            public = {"id": identity, "kind": source_kind}
            evidence.append(public)
            self.evidence[identity] = {**public, "value": atom, "about_tick": row.about_tick,
                "learned_at": row.learned_at if source_kind == "observation" else row.from_tick}
            (self.observations if source_kind == "observation" else self.beliefs).add(identity)
        return values, evidence, {"entry": ref["id"], "field": key, "evidence": [item["id"] for item in evidence]}


def permitted_beliefs(actor, request):
    beliefs = WikiProposition.objects.filter(holder=actor, author_only=False, from_tick__lte=request["learned_by"]).filter(
        Q(until_tick__isnull=True) | Q(until_tick__gt=request["learned_by"]))
    beliefs = beliefs.filter(Q(about_tick=request["tick"]) | Q(about_tick__isnull=True, from_tick=request["tick"]))
    if request.get("_captured_at"):
        beliefs = beliefs.filter(created_at__lte=request["_captured_at"])
    permitted = eligible_observations(actor, request["learned_by"], captured_at=request.get("_captured_at"))
    private_support = actor.wiki_knowledge.filter(supported_beliefs=OuterRef("pk")).exclude(pk__in=permitted.values("pk"))
    beliefs = beliefs.filter(Q(evidence__isnull=True) | Q(evidence_id__in=permitted.values("pk"))).filter(~Exists(private_support))
    known = known_entry_query(actor, request["learned_by"], captured_at=request.get("_captured_at"))
    return beliefs.filter(subject_id__in=known.values("pk")).filter(
        Q(qualifier__isnull=True) | Q(qualifier_id__in=known.values("pk"))).filter(
        ~Q(field__in=[key for key, field in FIELDS.items() if field.target_kinds]) | Q(value__in=known.annotate(
            json_id=Func(F("pk"), function="to_jsonb")).values("json_id")))


def belief_capture_signature(actor, request):
    """Stream small SQL hashes under the caller's budget; never transfer belief bodies."""
    fields = ["subject_id", "field", "qualifier_id", "value", "recorded_unit", "about_tick", "from_tick", "evidence_id", "confidence", "source"]
    if request.get("_belief_capture_version", 1) == 1:
        fields.append("until_tick")
    elif request["_belief_capture_version"] != 2:
        raise CgsError(422, "COMPATIBLE_READER_REQUIRED", "This belief capture requires a compatible reader.")
    # Membership above decides whether the belief is active at learned_by.
    # A later closing boundary cannot change the earlier question's value.
    content = JSONObject(**{key: F(key) for key in fields},
        support=ArrayAgg("additional_evidence__id", order_by="additional_evidence__id"))
    rows = permitted_beliefs(actor, request).values("pk").annotate(signature=JsonbFingerprint(content)).order_by("pk")
    digest = sha256()
    for identity, signature in rows.values_list("pk", "signature").iterator(chunk_size=64):
        charge_nodes()
        digest.update(f"{identity}:{signature}\n".encode())
    return digest.hexdigest()


def partition_actor_reasons(result):
    """Page only the permitted projection, leaving the captured answer intact."""
    # Sibling clauses can cite the same observation. Each reason retains its
    # own ordered references, including the combined reason at the parent.
    for reason in result["reasons"]:
        evidence = reason["evidence"]
        if len(evidence) > 1:
            reason["evidence"] = list({(ref["kind"], ref["id"]): ref for ref in evidence}.values())
    extra_pages = []
    if len(result["reasons"]) > 100:
        reasons = result["reasons"]
        result["reasons"] = reasons[:100]
        result["outstanding"].append("More permitted reasons are available.")
        for start in range(100, len(reasons), 100):
            page = reasons[start:start + 100]
            actor_validator("ActorResult").validate({**result, "reasons": page})
            extra_pages.append(page)
    actor_validator("ActorResult").validate(result)
    return extra_pages


def evaluate_actor(world_id, account_id, request):
    from .wiki_authority_knowledge import ACTOR_AUTHORITY_PROFILES
    if request.get("_actor_profile") in ACTOR_AUTHORITY_PROFILES:
        from .wiki_actor_authority import evaluate_actor_authority
        return evaluate_actor_authority(world_id, account_id, request)
    from .wiki_temporal_knowledge import ACTOR_TEMPORAL_PROFILE
    if request.get("_actor_profile") == ACTOR_TEMPORAL_PROFILE:
        from .wiki_actor_temporal import evaluate_actor_temporal
        return evaluate_actor_temporal(world_id, account_id, request)
    from .wiki_actor_responses import EFFECTIVE_PROPERTY_RESPONSE_PROFILE, MODEL_RESPONSE_PROFILE, RESPONSE_PROFILE, evaluate_actor_response
    if request.get("_actor_profile") in (RESPONSE_PROFILE, EFFECTIVE_PROPERTY_RESPONSE_PROFILE, MODEL_RESPONSE_PROFILE):
        return evaluate_actor_response(world_id, account_id, request)
    from .wiki_actor_mechanisms import MECHANISM_PROFILE, evaluate_actor_mechanism
    from .wiki_grant_knowledge import USE_PROFILE
    if request.get("_actor_profile") in (MECHANISM_PROFILE, USE_PROFILE):
        return evaluate_actor_mechanism(world_id, account_id, request)
    with transaction.atomic():
        _scoped_read()
        actor, lessons, selected = actor_scope(world_id, account_id, request, full=True)
        if request.get("_actor_profile", ACTOR_PROFILE) != ACTOR_PROFILE:
            raise CgsError(422, "COMPATIBLE_READER_REQUIRED", "This captured actor profile requires a compatible reader.")
        if belief_capture_signature(actor, request) != request.get("_belief_capture", sha256().hexdigest()):
            raise CgsError(409, "ACTOR_EVIDENCE_CHANGED", "Permitted beliefs changed after capture. Start a new knowledge check.")
        core = selected.snapshot.get("definition", {}) if selected.format_version == 1 and isinstance(selected.snapshot, dict) else {}
        candidate_refs = {str(actor.pk), *selected.public_refs, *(ref["id"] for ref in request["bindings"].values()),
            *(ref["id"] for ref in core.get("source", []))}
        known = known_entries_for(actor, request["learned_by"], candidate_refs, captured_at=request.get("_captured_at"))
        definition = public_artifact(selected, known).get("definition")
        selected_public = public_artifact(selected, known)
        artifacts = {str(selected.pk)}
        reader = ActorReader(actor, request, known)
        reader.entries.update(selected.public_refs)
        bindings = request["bindings"]
        if any(ref["id"] not in known for ref in bindings.values()):
            raise resource_unavailable()
        for ref in bindings.values():
            if not WikiEntry.objects.filter(pk=ref["id"], wiki_id=world_id, author_only=False, kind__in=entry_kinds(ref["kind"])).exists():
                raise resource_unavailable()
            reader.entries.add(ref["id"])
        result = {"kind": "actor_result", "version": 2, "context": {"world": str(world_id), "actor": str(actor.pk),
            "learned_by": request["learned_by"], "tick": request["tick"], "evidence_version": ""},
            "revisions": [], "applicability": "undetermined", "computation": "unsupported", "outcome": None,
            "reasons": [], "effects": [], "coverage": "complete", "outstanding": [], "visible_dependencies": []}
        captured = [selected_public]
        try:
            if definition is None or definition.get("format_version", 1) not in (1, 2) or definition["registry"] != RATING_REGISTRY_V1:
                raise InvalidExpression("This captured definition format or registry needs a compatible reader.")
            result["revisions"] = [selected.snapshot["revision"]]
            if (set(bindings) != set(definition["roles"]) or any(bindings[name]["kind"] != kind for name, kind in definition["roles"].items())
                    or definition.get("stages") or request.get("inputs")):
                raise InvalidExpression("This captured interface needs its registered actor composition profile.")
            terms = definition["effective"].get("terms", [])
            if definition["effective"]["kind"] != "constraints" or any(term["kind"] not in ("exact", "lower", "upper") for term in terms):
                raise InvalidExpression("This time constraint needs its registered actor time profile.")
            result["applicability"] = "applies" if matches_rule_time(terms, request["tick"]) else "outside"
            result["computation"] = "complete"
            if result["applicability"] == "applies":
                expression = deepcopy(definition["expression"])
                quest = None
                if definition["purpose"] in ("acquisition", "retention"):
                    requirements = compile_rating_requirements(expression)
                    if requirements.quest_issuer:
                        issuer = requirements.quest_issuer[0]
                        matching = lessons.filter(quest_award__isnull=False, snapshot__holder=bindings["holder"]["id"],
                            snapshot__ability=definition["entry"], snapshot__issuer=issuer)
                        disclosed = []
                        for lesson in matching[:513]:
                            public = public_artifact(lesson, known)
                            effective = public.get("effective", {})
                            if lesson.format_version == 1 and effective["from_tick"] <= request["tick"] and (
                                    effective["until_tick"] is None or request["tick"] < effective["until_tick"]):
                                disclosed.append(lesson)
                        if len(disclosed) > 512:
                            raise InvalidExpression("The permitted award evidence exceeds this reader profile.")
                        quest = {"kind": "boolean", "value": True} if disclosed else UNKNOWN
                        for lesson in disclosed:
                            artifacts.add(str(lesson.pk)); reader.entries.update(lesson.public_refs)
                            captured.append(public_artifact(lesson, known))
                        result["reasons"].append({"id": str(uuid5(NAMESPACE_URL, expression["clause"] + "actor-award")),
                            "code": "DISCLOSED_AWARD_MET" if disclosed else "AWARD_KNOWLEDGE_UNRESOLVED", "clause": expression["clause"],
                            "actual": quest, "expected": None, "evidence": [{"id": str(row.pk), "kind": "artifact_observation"} for row in disclosed], "parents": []})
                        expression = expression["args"][0]
                else:
                    from .wiki_operational_rules import FIXED_OPERATIONAL_PURPOSES
                    if definition["purpose"] not in (*FIXED_OPERATIONAL_PURPOSES, "mechanism"):
                        raise InvalidExpression("This purpose needs its registered actor execution profile.")
                validate_expression(expression, field_type, definition["roles"])
                # Positive observed links can be established. Absence needs independent
                # complete coverage, which ordinary observations do not supply.
                pending = [expression]
                while pending:
                    node = pending.pop(); charge_nodes()
                    if node["kind"] == "call":
                        pending.extend(node["args"]); pending.extend(node["bindings"].values())
                        if node["operator"] == "O07":
                            node["bindings"]["coverage"] = {"kind": "const", "value": UNKNOWN}
                from .wiki_unit_knowledge import CapturedUnitRates
                unit_rates = CapturedUnitRates(lessons, reader, captured, artifacts)
                def capture_unit_rate(source, target, context):
                    return unit_rates.at(request["tick"], source, target, context)

                value, reasons, _ = evaluate_expression(expression, bindings, reader.read, capture_conversion=capture_unit_rate)
                if quest is not None:
                    value = {"kind": "boolean", "value": True} if quest.get("value") is True or value.get("value") is True else UNKNOWN
                result["outcome"] = {"type": definition.get("result_domain", "eligibility"), "value": value}
                result["reasons"].extend(reasons)
        except (InvalidExpression, ValueError) as error:
            result.update(computation="unsupported", outcome=None, effects=[], outstanding=[str(error)])
        result["visible_dependencies"] = [{"id": identity, "kind": "artifact_observation"} for identity in sorted(artifacts)] + [
            {"id": identity, "kind": row["kind"]} for identity, row in sorted(reader.evidence.items())]
        if len(result["visible_dependencies"]) > 512:
            result.update(computation="exhausted", outcome=None, reasons=[], coverage="partial",
                visible_dependencies=result["visible_dependencies"][:512], outstanding=["The permitted evidence projection limit was reached."])
        public_request = {key: value for key, value in request.items() if not key.startswith("_")}
        result["context"]["evidence_version"] = digest_json({"profile": ACTOR_PROFILE, "request": public_request,
            "artifacts": captured, "values": sorted(reader.evidence.values(), key=lambda item: item["id"])})
        extra_pages = partition_actor_reasons(result)
        authorization = {"fingerprint_version": reader.fingerprint_version,
            "entries": sorted(reader.entries), "artifacts": sorted(artifacts),
            "observations": sorted(reader.observations), "beliefs": sorted(reader.beliefs)}
        authorization["fingerprint"] = evidence_fingerprint(actor, authorization)
        return {"public": result, "authorization": authorization, "reason_pages": extra_pages,
            "capture": {"profile": ACTOR_PROFILE, "artifacts": captured, "values": sorted(reader.evidence.values(), key=lambda item: item["id"])}}
