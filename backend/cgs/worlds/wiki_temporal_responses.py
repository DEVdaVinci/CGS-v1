"""Whole authored exposure questions over one captured canonical history.

An emission's explicit coverage declaration closes its authored exposure scope.
It never supplies a missing position or turns a target into an actual contact.
The complete contact/interception/response pipeline runs separately per case.
"""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import UUID, NAMESPACE_URL, uuid5

from django.db import connection, transaction

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiRuleRevision, WikiWorld
from .wiki import at_tick, entry_for, wiki_access
from .wiki_response_steps import compiled_profile
from .wiki_responses import (heads, metadata, reference, selected, validate_library_definition,
    property_read, preview_shared_response_numeric)
from .wiki_rule_revisions import matches_rule_time
from .wiki_temporal import SharedPlacement, TemporalProfileExceeded, UpperBound
from .wiki_temporal_frames import _evidence_refs
from .wiki_temporal_inventory import read_author_inherited_temporal_slot, prepare_captured_temporal_slot
from .wiki_temporal_reads import _term
from .wiki_temporal_regions import RegionalValue, evaluate_regions
from .wiki_temporal_source import temporal_visible_source
from .wiki_temporal_work import TemporalContinuation, bounded_temporal_profile, temporal_continuation
from .wiki_work_budget import CandidateInputsPending, charge_nodes, retain_output
from .wiki_preview_profiles import AUTHOR_RESPONSE_PROFILE, PROPERTY_RESPONSE_PROFILE


RESPONSE_HISTORY_PROFILE = AUTHOR_RESPONSE_PROFILE
PROPERTY_RESPONSE_HISTORY_PROFILE = PROPERTY_RESPONSE_PROFILE
MAX_INPUTS = 512


class CapturedResponseResource(dict):
    """Keep the private persistence input out of every JSON projection."""
    def __init__(self, resource, capture):
        super().__init__(resource)
        self.temporal_capture = capture


class _NeedResponseInput(CandidateInputsPending):
    def __init__(self, kind, identity):
        self.kind, self.identity = kind, identity


def zone_needs_shared_history(world_id, emission, tick):
    from django.db.models import Q
    facts = WikiAssertion.objects.filter(entry__wiki_id=world_id, field="located_in")
    if facts.filter(Q(from_tick__isnull=True) | Q(event_boundaries__isnull=False) | Q(applied_end__isnull=False)).exists():
        return True
    zone = reference(emission.definition, "zone", "place")
    subjects = set(facts.filter(value=zone).values_list("entry_id", flat=True))
    stimulus = reference(emission.definition, "stimulus", "stimulus")
    subjects.update(UUID(reference(row.definition, "receiver")) for row in heads(world_id, "interception", tick)
        if reference(row.definition, "emitter", "ability") == str(emission.family.entry_id)
        and reference(row.definition, "stimulus", "stimulus") == stimulus)
    positions = {}
    for identity, value in at_tick(facts.filter(entry_id__in=subjects), tick).values_list("entry_id", "value"):
        positions.setdefault(identity, set()).add(value)
    return any(len(positions.get(identity, ())) != 1 for identity in subjects)


class _RegionalPieces:
    """Completed pure pieces belong to one source graph and one full leaf."""
    def __init__(self, continuation, graph):
        self.continuation = continuation
        self.basis = sha256(json.dumps(graph.snapshot(), sort_keys=True).encode()).hexdigest()
        self.state = deepcopy(continuation.state.get("response_pieces", {})) if continuation is not None else {}
        if self.state and self.state.get("graph") != self.basis:
            raise ValueError("A response piece cannot cross captured position graphs.")
        self.state.setdefault("graph", self.basis)
        self.state.setdefault("leaves", {})

    def for_region(self, region):
        leaf = sha256(json.dumps([_term(term) for term in region.conditions], sort_keys=True).encode()).hexdigest()
        def cached(kind, key, producer):
            pieces = self.state["leaves"].get(leaf, {}).get(kind, {})
            if key in pieces:
                return deepcopy(pieces[key])
            value = producer()
            proposed = deepcopy(self.state)
            proposed["leaves"].setdefault(leaf, {}).setdefault(kind, {})[key] = value
            if self.continuation is not None:
                self.continuation.store("response_pieces", proposed)
            self.state = proposed
            return deepcopy(value)
        return cached


def _revision(row):
    return {"id": str(row.pk), "revision": row.revision, "definition": row.definition,
        "entry": {"id": str(row.family.entry_id), "kind": row.family.entry.kind, "name": row.family.entry.name}}


def _loaded(row):
    entry = SimpleNamespace(pk=UUID(row["entry"]["id"]), kind=row["entry"]["kind"], name=row["entry"]["name"])
    return SimpleNamespace(pk=UUID(row["id"]), revision=row["revision"], definition=row["definition"],
        family=SimpleNamespace(entry=entry, entry_id=entry.pk))


def _property_key(identity, property_id):
    return identity + ":" + property_id


def _capture_base(wiki, account_id, emission_id, targets, tick, source_edit):
    emission = WikiRuleRevision.objects.select_related("family__entry").filter(pk=emission_id,
        family__entry__wiki=wiki, source_edit__lte=source_edit, definition__purpose="emission").first()
    if emission is None:
        raise resource_unavailable()
    for identity in targets:
        entry_for(wiki, identity)
    validate_library_definition(wiki, emission.definition)
    stimulus_id = reference(emission.definition, "stimulus", "stimulus")
    stimulus = selected(wiki.pk, stimulus_id, "stimulus", tick)
    routes = [row for row in heads(wiki.pk, "interception", tick)
        if reference(row.definition, "emitter", "ability") == str(emission.family.entry_id)
        and reference(row.definition, "stimulus", "stimulus") == stimulus_id]
    responses = [row for row in heads(wiki.pk, "response", tick)
        if reference(row.definition, "stimulus", "stimulus") == stimulus_id]
    if len(routes) > 256 or len(responses) > 256:
        raise TemporalProfileExceeded("captured response library")
    profiles = {str(row.pk): compiled_profile(wiki, row, tick) for row in responses}
    distribution = metadata(emission.definition, "distribution", "text")["value"]
    subjects = set()
    if distribution == "zone" and matches_rule_time(emission.definition["effective"]["terms"], tick):
        zone = reference(emission.definition, "zone", "place")
        subjects.update(str(identity) for identity in WikiAssertion.objects.filter(entry__wiki=wiki,
            field="located_in", value=zone).values_list("entry_id", flat=True).distinct())
        # A declared route independently identifies an exposure-path participant;
        # its missing direct-zone membership must remain a visible input gap.
        subjects.update(reference(row.definition, "receiver") for row in routes)
    if len(subjects) > 128:
        raise TemporalProfileExceeded("authored exposure subject scope")
    entries = {str(row.pk): {"id": str(row.pk), "kind": row.kind, "name": row.name}
        for row in WikiEntry.objects.filter(wiki=wiki, pk__in=subjects)}
    if set(entries) != subjects:
        raise resource_unavailable()
    return {"emission": _revision(emission), "stimulus": _revision(stimulus),
        "routes": [_revision(row) for row in routes], "responses": [_revision(row) for row in responses],
        "profiles": profiles, "subjects": sorted(subjects), "positions": [], "properties": {}, "entries": entries}


class _CapturedResponse:
    def __init__(self, snapshot, region, readers, *, positions=True, property_readers=None):
        self.snapshot = snapshot
        self.region = region
        self.property_readers = property_readers or {}
        self.wiki = SimpleNamespace(pk=UUID(snapshot["world"]), edit_counter=snapshot["source_edit"])
        self.emission, self.stimulus = _loaded(snapshot["emission"]), _loaded(snapshot["stimulus"])
        self.interceptions = [_loaded(row) for row in snapshot["routes"]]
        self.responses = [_loaded(row) for row in snapshot["responses"]]
        self.profiles = snapshot["profiles"]
        self.direct, self.location_evidence, self.positions, self.position_refs = [], {}, [], {}
        if not positions:
            return
        if metadata(self.emission.definition, "distribution", "text")["value"] == "contacts":
            self.direct = [row["ref"]["id"] for row in metadata(self.emission.definition, "contacts", "collection")["members"]]
            return
        zone = reference(self.emission.definition, "zone", "place")
        for row, reader in zip(snapshot["positions"], readers):
            value = reader(region)
            state = ("present" if json.loads(value.value_json)["value"] == zone else "absent") if value.state == "value" else value.state
            self.positions.append({"subject": row["subject"], "state": state,
                "position": json.loads(value.value_json) if value.state == "value" else None, "evidence": list(value.evidence)})
            self.position_refs.update((item["id"], item) for item in _evidence_refs(row["snapshot"], value.evidence))
            if state == "present":
                self.direct.append(row["subject"])
                self.location_evidence[row["subject"]] = list(value.evidence)

    def entry_for(self, identity):
        row = self.snapshot["entries"].get(str(identity))
        if row is None:
            raise _NeedResponseInput("entry", str(identity))
        return SimpleNamespace(pk=UUID(row["id"]), name=row["name"], kind=row["kind"])

    def property_read(self, world, subject, property_id, tick):
        key = _property_key(str(subject.pk), str(property_id))
        if key in self.property_readers:
            return self.property_readers[key](self.region)
        if key not in self.snapshot["properties"]:
            raise _NeedResponseInput("property", (key, str(subject.pk), str(property_id)))
        return deepcopy(self.snapshot["properties"][key])


def _prepare(snapshot):
    if snapshot.get("kind") != "canonical_response_question" or (
            snapshot.get("version"), snapshot.get("profile")) not in (
            (1, RESPONSE_HISTORY_PROFILE), (2, PROPERTY_RESPONSE_HISTORY_PROFILE)):
        raise ValueError("Retain the compatible captured exposure reader.")
    if [row["subject"] for row in snapshot["positions"]] != snapshot["subjects"]:
        raise ValueError("The captured exposure position prefix is not complete.")
    points, constraints, readers = set(), {}, []

    def join(graph):
        points.update(graph.points)
        for term in graph.constraints:
            constraints.setdefault((term.left, term.right, term.upper), set()).update(term.evidence)

    for row in snapshot["positions"]:
        cap = row["snapshot"]
        if (cap["world"], cap["source_edit"], cap["query"]) != (snapshot["world"], snapshot["source_edit"], {"kind": "tick", "tick": snapshot["tick"]}):
            raise ValueError("A complete exposure question requires one canonical source and position.")
        graph, reader = prepare_captured_temporal_slot(cap)
        join(graph)
        readers.append(reader)
    property_readers = {}
    if snapshot["version"] == 2:
        from .wiki_property_policy_capture import prepare_property_sources
        for key, packet in snapshot["property_policies"].items():
            if key != _property_key(packet["subject"], packet["property"]):
                raise ValueError("Capture each policy under its exact property address.")
            graphs, property_readers[key] = prepare_property_sources(packet, world=snapshot["world"],
                source_edit=snapshot["source_edit"], tick=snapshot["tick"])
            for graph in graphs:
                join(graph)
    return SharedPlacement(points, [UpperBound(*key, tuple(sorted(refs))) for key, refs in sorted(constraints.items())]), readers, property_readers


def _case(snapshot, region, readers, pieces=None, *, property_readers=None):
    captured = _CapturedResponse(snapshot, region, readers, property_readers=property_readers)
    if pieces is not None:
        captured.cached = pieces.for_region(region)
    resource = preview_shared_response_numeric(snapshot["world"], None, snapshot["emission"]["id"], snapshot["targets"],
        snapshot["tick"], snapshot["source_edit"], snapshot["invocation_id"], _captured=captured)
    missing = [row for row in captured.positions if row["state"] not in ("present", "absent")]
    if missing:
        resource["result"].update(coverage="partial", effects=[], outcome={"type": "response_preview", "value": {
            "kind": "unknown", "reason": "An in-scope position is unresolved."}})
        resource["result"]["outstanding"].extend("Zone membership needs evidence for " + captured.entry_for(row["subject"]).name + "." for row in missing)
    resource["result"]["visible_dependencies"] = list({row["id"]: row for row in [
        *resource["result"]["visible_dependencies"], *captured.position_refs.values()]}.values())
    if snapshot["version"] == 2:
        for row in resource["inputs"]:
            captured.position_refs.update((ref["id"], ref) for ref in row.get("relationship_evidence", []))
        resource["result"]["visible_dependencies"] = list({row["id"]: row for row in [
            *resource["result"]["visible_dependencies"], *captured.position_refs.values()]}.values())[:512]
    resource["position_states"] = captured.positions
    # The source belongs to the question. Per-case packets retain domain facts,
    # permitting unchanged evidence to be recognized across later source edits.
    resource["result"].pop("frame")
    return RegionalValue.known(resource)


def _domain(value):
    if isinstance(value, dict):
        return {key: _domain(item) for key, item in value.items()
            if key not in ("evidence", "visible_dependencies", "position_states", "reasons")}
    return [_domain(item) for item in value] if isinstance(value, list) else value


def replay_response_question(snapshot, *, progress=None, continuation=None):
    graph, readers, property_readers = _prepare(snapshot)
    pieces = _RegionalPieces(continuation, graph)
    resolution = evaluate_regions(graph, lambda region: _case(snapshot, region, readers, pieces,
        property_readers=property_readers), progress=progress)
    packets = [json.loads(row.value.value_json) for row in resolution.alternatives if row.value.state == "value"]
    captured = {key: value for key, value in snapshot.items() if key not in ("id", "graph", "regions")}
    captured.update(graph=graph.snapshot(), regions=[{"conditions": [_term(term) for term in row.conditions],
        "state": row.value.state, "value_json": row.value.value_json, "evidence": list(row.value.evidence)} for row in resolution.alternatives])
    captured["id"] = str(uuid5(NAMESPACE_URL, json.dumps(captured, sort_keys=True, separators=(",", ":"))))
    if not packets:
        empty = _CapturedResponse(snapshot, None, (), positions=False)
        result = preview_shared_response_numeric(snapshot["world"], None, snapshot["emission"]["id"], snapshot["targets"],
            snapshot["tick"], snapshot["source_edit"], snapshot["invocation_id"], _captured=empty)
        result["result"].update(effects=[], coverage="partial", outcome={"type": "response_preview", "value": {
            "kind": "unknown", "reason": "The captured exposure constraints conflict."}})
        result["result"]["outstanding"].append("Resolve conflicting occurrence constraints before accepting an exposure bundle.")
    else:
        result = deepcopy(packets[0])
    invariant = all(_domain(row) == _domain(packets[0]) for row in packets)
    if not invariant:
        result["result"].update(effects=[], outcome={"type": "response_preview", "value": {
            "kind": "unknown", "reason": "Exposure or response differs across the captured histories."}})
        shared, possible = [], {}
        for contact in packets[0]["contacts"]:
            rows = [next((row for row in packet["contacts"] if row["id"] == contact["id"]), None) for packet in packets]
            if all(row is not None and _domain(row) == _domain(contact) for row in rows):
                common = deepcopy(contact)
                common["evidence"] = sorted({item for row in rows for item in row["evidence"]})
                shared.append(common)
        known = {row["id"] for row in shared}
        for index, packet in enumerate(packets):
            for contact in packet["contacts"]:
                if contact["id"] not in known:
                    possible.setdefault(contact["id"], {"contact": deepcopy(contact), "cases": []})["cases"].append(index)
        result["contacts"], result["possible_contacts"] = shared, [possible[key] for key in sorted(possible)]
        rows = {}
        for packet in packets:
            for row in packet["receivers"]:
                key = row["subject"]["id"], row.get("response_revision")
                rows.setdefault(key, []).append(row)
        result["receivers"] = []
        for key, alternatives in sorted(rows.items(), key=lambda item: str(item[0])):
            if len(alternatives) == len(packets) and all(_domain(row) == _domain(alternatives[0]) for row in alternatives):
                result["receivers"].append(deepcopy(alternatives[0]))
            else:
                row = deepcopy(alternatives[0])
                for field in ("before", "delta", "after", "proposal", "model"):
                    row.pop(field, None)
                if snapshot["version"] == 2:
                    row.pop("properties", None)
                row.update(state="conditional", reason="Exposure or proposal depends on the captured history.")
                result["receivers"].append(row)
        unit = reference(snapshot["emission"]["definition"], "stimulus", "stimulus")
        from decimal import Decimal
        from .wiki_responses import _quantity
        result["emitted_known"] = _quantity(sum((Decimal(row["incoming"]["decimal"]) for row in shared if row["kind"] == "direct"), Decimal(0)), unit)
        result["delivered_known"] = _quantity(sum((Decimal(row["delivered"]["decimal"]) for row in shared if row["delivered"]), Decimal(0)), unit)
        result["resolved_stages"] = [row for row in packets[0]["resolved_stages"] if all(row in packet["resolved_stages"] for packet in packets[1:])]
    if packets:
        result["result"]["coverage"] = "partial" if any(row["result"]["coverage"] == "partial" for row in packets) else "complete"
        result["result"]["outstanding"] = sorted({item for row in packets for item in row["result"]["outstanding"]})
        result["result"]["revisions"] = sorted({item for row in packets for item in row["result"]["revisions"]})
        refs = {item["id"]: item for row in packets for item in row["result"]["visible_dependencies"]}
        result["result"]["visible_dependencies"] = [refs[key] for key in sorted(refs)]
        inputs = {json.dumps(row, sort_keys=True): row for packet in packets for row in packet["inputs"]}
        result["inputs"] = [inputs[key] for key in sorted(inputs)]
    result.pop("position_states", None)
    assessments = []
    for identity in snapshot["subjects"]:
        rows = [next(row for row in packet["position_states"] if row["subject"] == identity) for packet in packets]
        states = {row["state"] for row in rows}
        state = next(iter(states)) if len(states) == 1 else "undetermined"
        positions = {json.dumps(row["position"], sort_keys=True) for row in rows}
        assessments.append({"subject": {"id": identity, "kind": snapshot["entries"][identity]["kind"]},
            "state": state if rows else "conflict", "position": json.loads(next(iter(positions))) if len(positions) == 1 else None,
            "evidence": sorted({item for row in rows for item in row["evidence"]})})
    result["position_assessments"] = assessments
    result["result"]["frame"] = {"world": snapshot["world"], "branch": snapshot["world"], "source_edit": snapshot["source_edit"],
        "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": snapshot["tick"]}]}, "perspective": {"kind": "canon"}}
    result["temporal_history"] = {"kind": "preview_temporal_capture", "id": captured["id"], "profile": snapshot["profile"],
        "world": snapshot["world"], "cases": len(packets), "conditional": not invariant, "state": resolution.state}
    return result, captured


@bounded_temporal_profile
def compute_response_question(world_id, account_id, emission_id, targets, tick, source_edit, invocation_id, *, property_policies=False):
    from .wiki_response_work import response_cache
    nested = connection.in_atomic_block
    active, cache = response_cache(), temporal_continuation()
    owned_cache = cache is None and active is not None
    if owned_cache:
        cache = TemporalContinuation(active.state.get("temporal"), active.budget)
    try:
        with transaction.atomic():
            if not nested:
                _scoped_read()
            wiki_access(world_id, account_id)
            wiki = WikiWorld.objects.get(pk=world_id)
            if wiki.edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "Reopen the current exposure question.")
            visible = temporal_visible_source(world_id, source_edit, nested=True)
            version, capture_profile = (2, PROPERTY_RESPONSE_HISTORY_PROFILE) if property_policies else (1, RESPONSE_HISTORY_PROFILE)
            descriptor = {"kind": "canonical_response_question", "version": version, "profile": capture_profile,
                "world": str(world_id), "source_edit": visible, "targets": sorted(set(targets)), "tick": tick, "invocation_id": str(invocation_id)}
            if cache is not None:
                cache.bind({"principal": str(account_id), "emission": str(emission_id), "question": descriptor})
            snapshot = cache.inventory() if cache is not None else None
            if snapshot is None:
                snapshot = {**descriptor, **_capture_base(wiki, account_id, emission_id, targets, tick, visible)}
                if property_policies:
                    snapshot["property_policies"] = {}
                if cache is not None:
                    cache.capture_inventory(snapshot)
            prefix = [row["subject"] for row in snapshot["positions"]]
            if prefix != snapshot["subjects"][:len(prefix)]:
                raise ValueError("Preserve the exact captured exposure input prefix.")
            for identity in snapshot["subjects"][len(prefix):]:
                _, cap = read_author_inherited_temporal_slot(world_id, account_id, identity, "located_in", source_edit=source_edit, tick=tick)
                snapshot["positions"].append({"subject": identity, "snapshot": cap})
                if cache is not None:
                    cache.capture_inventory(snapshot)
            while True:
                charge_nodes()
                try:
                    result, captured = replay_response_question(snapshot, progress=cache.progress() if cache is not None else None, continuation=cache)
                    retain_output(captured)
                    if cache is not None:
                        cache.store("capture", captured)
                    if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
                        raise CgsError(409, "STALE_WIKI", "The exposure source changed while it was read.")
                    return result, captured
                except _NeedResponseInput as need:
                    if len(snapshot["entries"]) + len(snapshot["properties"]) + len(snapshot.get("property_policies", {})) >= MAX_INPUTS:
                        raise TemporalProfileExceeded("captured response inputs")
                    changed_graph = False
                    if need.kind == "entry":
                        entry = entry_for(wiki, need.identity)
                        snapshot["entries"][need.identity] = {"id": str(entry.pk), "kind": entry.kind, "name": entry.name}
                    else:
                        key, identity, property_id = need.identity
                        entry = entry_for(wiki, identity)
                        if property_policies:
                            from .wiki_responses import property_definition
                            declaration = property_definition(world_id, property_id, tick)
                            if declaration.definition.get("format_version") == 5:
                                from .wiki_property_policy_capture import capture_property_sources
                                snapshot["property_policies"][key] = capture_property_sources(wiki, account_id, entry, declaration, tick, visible)
                                changed_graph = True
                        if not changed_graph:
                            snapshot["properties"][key] = property_read(world_id, entry, property_id, tick)
                    if cache is not None:
                        cache.capture_inventory(snapshot, reset_response_pieces=changed_graph)
    finally:
        if owned_cache:
            active.state["temporal"] = cache.state


def same_response_question(first, second):
    def stable(value):
        if isinstance(value, dict):
            return {key: stable(item) for key, item in value.items() if key not in ("source_edit", "source_mode")}
        return [stable(item) for item in value] if isinstance(value, list) else value
    return stable({key: value for key, value in first.items() if key != "id"}) == stable({key: value for key, value in second.items() if key != "id"})


def attach_response_proof(wiki, evaluation, resource):
    from .models import WikiResponseTemporalProof
    capture = getattr(resource, "temporal_capture", None)
    if capture is None:
        return None
    if capture["source_edit"] != evaluation.source_edit or capture["world"] != str(wiki.pk):
        raise ValueError("Persist response history only with its exact canonical evaluation source.")
    proof, created = WikiResponseTemporalProof.objects.get_or_create(evaluation=evaluation,
        defaults={"source_edit": evaluation.source_edit, "profile": capture["profile"], "snapshot": capture})
    if not created and proof.snapshot != capture:
        raise ValueError("One response evaluation cannot acquire incompatible captured histories.")
    resource["temporal_history"] = {**resource["temporal_history"], "kind": "response_temporal_proof", "id": str(proof.pk)}
    evaluation.result = resource
    evaluation.save(update_fields=["result"])
    return proof


def require_current_response_generation(work):
    """An old staged zone answer may be replayed, never relabeled as current."""
    from .models import WikiResponseEvaluation
    from django.db.models import Q
    if WikiResponseEvaluation.all_objects.filter(publication=work,
            result__contact_basis="dated zone membership").filter(Q(result__provider_profile__isnull=True) |
                ~Q(result__provider_profile__in=(RESPONSE_HISTORY_PROFILE, PROPERTY_RESPONSE_HISTORY_PROFILE))).exists():
        raise CgsError(409, "RESPONSE_VALIDATOR_UPDATE_REQUIRED",
            "This staged response retains an earlier validator. Its cursor and artifacts are preserved. Retain the compatible validator or start a fresh save before publication.")


def read_response_history_evidence(world_id, account_id, identity, *, published=False, historical=False, offset=0, limit=5):
    from django.db.models import F, Func, IntegerField
    from .models import WikiResponseTemporalProof, WikiRuleWork
    from .wiki_temporal_evidence import RegionPage, CapturedEvents
    if type(offset) is not int or type(limit) is not int or not 0 <= offset <= 256 or not 1 <= limit <= 10:
        raise ValueError("Read a bounded response history page.")
    with transaction.atomic():
        _scoped_read()
        from .wiki_rule_history import scoped_history_world
        head = scoped_history_world(world_id, account_id).edit_counter
        if published:
            query = WikiResponseTemporalProof.objects.filter(pk=identity, evaluation__emission__family__entry__wiki_id=world_id,
                source_edit__lte=head, profile__in=(RESPONSE_HISTORY_PROFILE, PROPERTY_RESPONSE_HISTORY_PROFILE))
            path = "snapshot"
        else:
            query = WikiRuleWork.objects.filter(wiki_id=world_id, principal_id=account_id, kind="preview_response", state="complete",
                payload__provider_profile__in=(RESPONSE_HISTORY_PROFILE, PROPERTY_RESPONSE_HISTORY_PROFILE),
                cursor__temporal__capture__id=str(identity))
            path = "cursor__temporal__capture"
        row = query.annotate(case_page=RegionPage(F(path + "__regions"), offset=offset, end=offset + limit),
            case_count=Func(F(path + "__regions"), function="jsonb_array_length", output_field=IntegerField()),
            captured_events=CapturedEvents(F(path)), captured_tick=F(path + "__tick")).values(
            "source_edit", "case_page", "case_count", "captured_events", "captured_tick", "profile" if published else "payload__provider_profile").order_by("pk").first()
        if row is None:
            raise resource_unavailable()
        if not published and not historical and row["source_edit"] != head:
            raise CgsError(409, "STALE_WIKI", "Reopen the current response or explicitly read its captured history.")
        frame = {"world": str(world_id), "branch": str(world_id), "source_edit": row["source_edit"], "perspective": {"kind": "canon"},
            "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": row["captured_tick"]}]}}
        cases = []
        for case in row["case_page"]:
            resource = json.loads(case["value_json"]) if case["value_json"] else None
            if resource is not None:
                resource["result"]["frame"] = frame
            cases.append({"conditions": case["conditions"], "state": case["state"], "resource": resource})
        return {"kind": "canonical_response_history_evidence", "version": 1,
            "profile": row["profile" if published else "payload__provider_profile"],
            "id": str(identity), "source_edit": row["source_edit"], "tick": row["captured_tick"], "historical": row["source_edit"] != head,
            "events": sorted(row["captured_events"], key=lambda item: item["id"]), "total_cases": row["case_count"],
            "next_offset": offset + limit if offset + limit < row["case_count"] else None, "cases": cases}
