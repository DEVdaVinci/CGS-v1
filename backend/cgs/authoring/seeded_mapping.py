"""Deterministic, provisional seeds and scoped mapping receipts for fresh authoring.

Every source reading survives as an immutable seed. Batch decisions can propose
bounded edits, new drafts, or an explicit hold. Identity, cross-batch and graph
matters remain subject to independent global adjudication. This module has no
provider, project update, approval or publication path.
"""
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json

from .claim_shadow import claim_basis_digest
from .compact_output import compact_content_schema, compact_reading, expand_reading
from .contracts import (
    CONTENT, CONTEXT_REQUEST, EVIDENCE_QUOTE, FEEDBACK_V4, KINDS, SYNTH_RECORD, ContractError, canonical, content_from,
    array, obj, record_evidence_ids, string, validate, validate_feedback_actions,
)
from .graph_repair_queue import build_graph_repair_queue

VERSION = "cgs.seeded-mapping.v1"
MAPPING_INSTRUCTIONS = """Interpret each detailed grounded reading as a provisional world or story draft.
The global directory is source-derived and provisional, not an approved record inventory.
Each detailed reading must receive exactly one explicit decision. Use retain only when the complete
source meaning is appropriately represented by its seed. Use revise with changed typed content fields,
additional for independently meaningful grounded drafts, unresolved for an open author decision, or
merge_candidate to propose an identity for independent global adjudication. Retain uncertainty,
negation, qualifications, competing readings, holders, chronology and narrative/world distinctions.
Never invent a fact, identity, missing time or link. Only edit the seed owned by the detailed reading.
You may link or propose a merge to any exact S identifier in the global directory; cross-batch effects
remain provisional. Request relevant distant reading details with exact R handles and scoped origins.
Use additional drafts alongside any other decision when one reading contains a distinct grounded idea.
Return one object with scope_digest and decisions, a list of objects containing reading_id and action.
Other fields are reason (required except retain), changes (only on revise), additional (list of
local_id and ordinary typed content), and merge_target (only on merge_candidate). Use context_requests
for specific omitted evidence details: reading_ids, origin_reading_ids and reason. Omitted content
defaults mean only empty or unknown values. No approvals or saved-data changes are permitted here."""
_ACTIONS = ("retain", "revise", "additional", "unresolved", "merge_candidate")
_DECISION_FIELDS = {"reading_id", "action", "reason", "changes", "additional", "merge_target"}
_EVIDENCE_ROLES = EVIDENCE_QUOTE["properties"]["relation"]["enum"]
WIRE_SCHEMA = obj({"scope_digest": string(64), "decisions": array(obj({
    "reading_id": string(80), "action": {"enum": list(_ACTIONS)}, "reason": string(1200),
    "changes": {"$ref": "#/$defs/changes"}, "additional": array(obj({"local_id": string(80),
        "content": {"$ref": "#/$defs/content"}}), 20), "merge_target": string(80)},
    required=["reading_id", "action"]), 250),
    "context_requests": array(obj({"reading_ids": array(string(80), 40), "origin_reading_ids": array(string(80), 40),
        "reason": string(1200)}), 40), "feedback": array(FEEDBACK_V4, 300)},
    required=["scope_digest", "decisions"])
WIRE_SCHEMA["$defs"] = {"changes": obj(CONTENT, required=[]), "content": compact_content_schema(CONTENT)}


def _require(condition, code):
    if not condition:
        raise ContractError(code)


def _id(value):
    return type(value) is str and 0 < len(value) <= 80 and bool(value.strip())


def _id_list(values):
    return (type(values) is list and all(_id(value) for value in values)
            and len(set(values)) == len(values))


def _seed_id(reading_id):
    return "seed-" + sha256(reading_id.encode("utf-8")).hexdigest()


def _addition_id(reading_id, local_id):
    return "add-" + sha256(canonical([reading_id, local_id]).encode("utf-8")).hexdigest()


def _anchor_map(readings, sources):
    anchors, reading_map = {}, {}
    for reading in readings:
        _require(type(reading) is dict and _id(reading.get("key")) and reading["key"] not in reading_map,
                 "seed_mapping_invalid_reading_identity")
        _require(reading.get("kind") in KINDS, "seed_mapping_invalid_kind")
        content_from(reading)
        evidence = reading.get("evidence")
        _require(type(evidence) is list and bool(evidence), "seed_mapping_missing_grounding")
        identities = []
        for anchor in evidence:
            _require(type(anchor) is dict and _id(anchor.get("id")) and _id(anchor.get("source_id")) and anchor["source_id"] in sources
                     and type(anchor.get("start")) is int and type(anchor.get("end")) is int
                     and 0 <= anchor["start"] < anchor["end"] and type(anchor.get("quote")) is str
                     and len(anchor["quote"]) == anchor["end"] - anchor["start"]
                     and anchor.get("relation") in _EVIDENCE_ROLES,
                     "seed_mapping_invalid_grounding")
            identity = anchor["id"]
            _require(identity not in anchors or canonical(anchors[identity]) == canonical(anchor),
                     "seed_mapping_conflicting_evidence")
            anchors[identity] = anchor
            identities.append(identity)
        _require(len(identities) == len(set(identities)), "seed_mapping_duplicate_evidence")
        reading_map[reading["key"]] = set(identities)
    return reading_map


def _candidate(key, content, reading_id, reading_map):
    row = {**deepcopy(content), "key": key, "operation": "create", "target": "", "group": "", "requires": [],
           "canonical_ref": "", "reading_ids": [reading_id], "evidence_ids": []}
    row["evidence_ids"] = record_evidence_ids(row, reading_map, "seed_mapping_invalid_grounding")
    validate(SYNTH_RECORD, row)
    content_from(row)
    return row


@dataclass(frozen=True)
class SeedInventory:
    """Immutable canonical snapshot; accessors decode independent copies."""

    wire: str

    @property
    def digest(self):
        return sha256(self.wire.encode("utf-8")).hexdigest()

    def __post_init__(self):
        try:
            basis = self.snapshot()
            rebuilt = _seed_basis(basis["readings"], basis["batches"], source_ids=basis["source_ids"])
        except (ValueError, KeyError, TypeError) as error:
            if isinstance(error, ContractError):
                raise
            raise ContractError("seed_mapping_invalid_inventory") from error
        _require(canonical(rebuilt) == self.wire, "seed_mapping_stale_inventory")

    def snapshot(self):
        return json.loads(self.wire)


def _seed_basis(readings, batches, *, source_ids):
    """Create one lossless provisional draft per ordered grounded reading.

    `batches` is a complete, nonoverlapping partition of reading keys. The
    input has no saved project/Wiki context. Access and source authorization
    remain the caller's responsibility; selected identities are pinned here.
    """
    _require(type(readings) is list and _id_list(source_ids) and bool(source_ids),
             "seed_mapping_invalid_inventory")
    _require(type(batches) is list and all(_id_list(batch) and bool(batch) for batch in batches),
             "seed_mapping_invalid_batches")
    reading_map = _anchor_map(readings, set(source_ids))
    ordered_keys = [key for batch in batches for key in batch]
    _require(len(ordered_keys) == len(reading_map) and set(ordered_keys) == reading_map.keys(),
             "seed_mapping_incomplete_batch_partition")
    by_reading = {key: _seed_id(key) for key in reading_map}
    by_seed = {seed: key for key, seed in by_reading.items()}
    _require(len(by_seed) == len(by_reading), "seed_mapping_duplicate_seed")
    candidates = []
    for reading in readings:
        original = {"kind": reading["kind"], **content_from(reading)}
        links = []
        for link in original["links"]:
            target = link["target"]
            # A pre-existing nonlocal ID must never accidentally be interpreted
            # as a locally generated seed identity.
            _require(target in by_reading or target not in by_seed, "seed_mapping_external_identity_collision")
            links.append({**link, "target": by_reading.get(target, target)})
        original["links"] = links
        key = reading["key"]
        candidates.append(_candidate(by_reading[key], original, key, reading_map))
    basis = {"schema": VERSION, "source_ids": source_ids, "readings": readings, "batches": batches,
             "candidates": candidates, "by_reading": by_reading, "by_seed": by_seed}
    return basis

def seed_inventory(readings, batches, *, source_ids):
    """Construct a validated immutable fresh-context seed inventory."""
    return SeedInventory(canonical(_seed_basis(readings, batches, source_ids=source_ids)))


def _validated_basis(inventory):
    _require(isinstance(inventory, SeedInventory), "seed_mapping_invalid_inventory")
    return inventory.snapshot()


def _batch_scope(inventory, basis, batch_index):
    _require(type(batch_index) is int and 0 <= batch_index < len(basis["batches"]),
             "seed_mapping_invalid_batch")
    reading_ids = basis["batches"][batch_index]
    own = {basis["by_reading"][key] for key in reading_ids}
    by_seed = {candidate["key"]: candidate for candidate in basis["candidates"]}
    related = set()
    unresolved = []
    cross_links = []
    for candidate in basis["candidates"]:
        owner = candidate["key"]
        for index, link in enumerate(candidate["links"]):
            target = link["target"]
            if owner in own and target not in by_seed:
                unresolved.append({"owner": owner, "link_index": index, "link": deepcopy(link)})
            elif owner in own and target not in own:
                related.add(target)
                cross_links.append({"owner": owner, "link_index": index, "link": deepcopy(link)})
            elif owner not in own and target in own:
                related.add(owner)
                cross_links.append({"owner": owner, "link_index": index, "link": deepcopy(link)})
    summary = lambda row: {name: row[name] for name in ("key", "kind", "title", "commitment", "reading_ids")}
    references = [summary(candidate) for candidate in basis["candidates"] if candidate["key"] in related]
    details = [{"reading": reading, "seed_id": basis["by_reading"][reading["key"]]}
               for reading in basis["readings"] if reading["key"] in reading_ids]
    packet = {"schema": VERSION, "inventory_digest": inventory.digest, "batch_index": batch_index,
              "reading_ids": reading_ids, "details": details, "linked_references": references,
              "cross_batch_links": cross_links, "unresolved_links": unresolved}
    return {**packet, "scope_digest": claim_basis_digest(packet)}


def prepare_batch(inventory, batch_index):
    """Pin detailed ownership and read-only summaries of incident cross-batch links."""
    return _batch_scope(inventory, _validated_basis(inventory), batch_index)


def directory(inventory):
    """Global discovery inventory, distinct from local detailed authority."""
    basis = _validated_basis(inventory)
    return [{name: row[name] for name in ("key", "kind", "title", "commitment", "reading_ids")}
            for row in basis["candidates"]]


def _wire_handles(basis):
    reading_ids = [row["key"] for row in basis["readings"]]
    reading_handles = {key: f"R{index}" for index, key in enumerate(reading_ids, 1)}
    candidate_handles = {basis["by_reading"][key]: f"S{index}" for index, key in enumerate(reading_ids, 1)}
    return reading_handles, candidate_handles


def prepare_mapping_wire(inventory, batch_index):
    """A compact model-facing directory plus complete owned reading details."""
    basis = _validated_basis(inventory)
    scope = _batch_scope(inventory, basis, batch_index)
    reads, seeds = _wire_handles(basis)
    def link_wire(link):
        target = link["target"]
        return {**link, "target": seeds.get(basis["by_reading"].get(target), seeds.get(target, target))}

    global_rows = []
    by_reading = {row["key"]: row for row in basis["readings"]}
    for row in basis["candidates"]:
        reading = by_reading[row["reading_ids"][0]]
        global_rows.append([seeds[row["key"]], reads[row["reading_ids"][0]], row["kind"], row["title"],
                            row["commitment"], row["holder"], reading.get("source_region"), reading.get("reading_stage"),
                            row["description"][:100],
                            [[link["relation"], seeds.get(link["target"], link["target"])] for link in row["links"]]])
    details = []
    for item in scope["details"]:
        reading = item["reading"]
        content = {"kind": reading["kind"], **content_from(reading)}
        content["links"] = [link_wire(link) for link in content["links"]]
        details.append({"reading_id": reads[reading["key"]], "seed_id": seeds[item["seed_id"]],
                        "content": compact_reading(content),
                        "source_region": reading.get("source_region"), "reading_stage": reading.get("reading_stage"),
                        "evidence": [[anchor["source_id"], anchor["start"], anchor["end"], anchor["relation"], anchor["quote"]]
                                     for anchor in reading["evidence"]]})
    return {"scope_digest": scope["scope_digest"], "directory_columns": ["seed_id", "reading_id", "kind", "title",
        "commitment", "holder", "source_region", "reading_stage", "description_excerpt", "links"],
        "evidence_columns": ["source_id", "start", "end", "relation", "quote"], "directory": global_rows, "details": details}


def apply_mapping_wire(inventory, batch_index, response):
    """Decode only the allowed aliases, then enforce the ordinary receipt contract."""
    validate(WIRE_SCHEMA, response)
    basis = _validated_basis(inventory)
    scope = _batch_scope(inventory, basis, batch_index)
    reads, seeds = _wire_handles(basis)
    reading_ids = {handle: key for key, handle in reads.items()}
    seed_ids = {handle: key for key, handle in seeds.items()}
    _require(type(response) is dict and {"scope_digest", "decisions"} <= set(response) <=
             {"scope_digest", "decisions", "context_requests", "feedback"} and type(response["decisions"]) is list,
             "seed_mapping_invalid_wire_response")
    def resolve(lookup, value):
        _require(type(value) is str and value in lookup, "seed_mapping_invalid_alias")
        return lookup[value]
    def content_links(value):
        _require(type(value) is dict, "seed_mapping_invalid_wire_content")
        result = deepcopy(value)
        if "links" in result:
            _require(type(result["links"]) is list, "seed_mapping_invalid_wire_links")
            for link in result["links"]:
                _require(type(link) is dict and "target" in link, "seed_mapping_invalid_wire_links")
                link["target"] = resolve(seed_ids, link["target"])
        return result
    decisions = []
    for row in response["decisions"]:
        _require(type(row) is dict and {"reading_id", "action"} <= set(row) <= _DECISION_FIELDS,
                 "seed_mapping_invalid_wire_decision")
        action = row["action"]
        additions = row.get("additional", [])
        _require(type(additions) is list, "seed_mapping_invalid_wire_additions")
        for addition in additions:
            _require(type(addition) is dict and set(addition) == {"local_id", "content"} and
                     type(addition["content"]) is dict and set(addition["content"]) <= set(CONTENT),
                     "seed_mapping_invalid_wire_addition")
        decisions.append({"reading_id": resolve(reading_ids, row["reading_id"]), "action": action,
            "reason": row.get("reason", "Retain the complete provisional reading." if action == "retain" else ""),
            "changes": content_links(row.get("changes", {})),
            "additional": [{"local_id": addition["local_id"], "content": expand_reading(content_links(addition["content"]))}
                           for addition in additions],
            "merge_target": resolve(seed_ids, row["merge_target"]) if row.get("merge_target") else ""})
    requests = response.get("context_requests", [])
    _require(type(requests) is list, "seed_mapping_invalid_context_requests")
    decoded_requests = []
    for request in requests:
        _require(type(request) is dict and set(request) == {"reading_ids", "origin_reading_ids", "reason"} and
                 type(request["reading_ids"]) is list and type(request["origin_reading_ids"]) is list,
                 "seed_mapping_invalid_context_requests")
        decoded_requests.append({**request, "reading_ids": [resolve(reading_ids, key) for key in request["reading_ids"]],
                                 "origin_reading_ids": [resolve(reading_ids, key) for key in request["origin_reading_ids"]]})
    feedback = response.get("feedback", [])
    _require(type(feedback) is list, "seed_mapping_invalid_feedback")
    decoded_feedback = []
    for item in feedback:
        validate(FEEDBACK_V4, item)
        decoded_feedback.append({**item, "reading_ids": [resolve(reading_ids, key) for key in item["reading_ids"]],
            **({"reread_reading_ids": [resolve(reading_ids, key) for key in item["reread_reading_ids"]]}
               if "reread_reading_ids" in item else {})})
    return apply_batch(inventory, scope, {"scope_digest": response["scope_digest"], "decisions": decisions,
                                          "context_requests": decoded_requests, "feedback": decoded_feedback})


def _hold(holds, candidate, code, **data):
    value = {"candidate_id": candidate, "code": code, **data}
    if value not in holds:
        holds.append(value)


def _cross_holds(holds, candidate, own, related, *, original=False):
    for index, link in enumerate(candidate["links"]):
        target = link["target"]
        if target not in own:
            code = "cross_batch_link" if target in related else "unresolved_nonlocal_link"
            _hold(holds, candidate["key"], code, link_index=index, link=deepcopy(link), original=original)
            if target in related:
                _hold(holds, target, "cross_batch_endpoint", owner=candidate["key"])


def _apply_batch(inventory, basis, scope, response):
    _require(type(scope) is dict and scope == _batch_scope(inventory, basis, scope.get("batch_index")),
             "seed_mapping_stale_scope")
    _require(type(response) is dict and {"scope_digest", "decisions"} <= set(response) <=
             {"scope_digest", "decisions", "context_requests", "feedback"}
             and response["scope_digest"] == scope["scope_digest"] and type(response["decisions"]) is list,
             "seed_mapping_stale_response")
    own_readings = set(scope["reading_ids"])
    own_seeds = {basis["by_reading"][key] for key in own_readings}
    # All seeds remain visible through the global directory. Proposing a link
    # to a distant seed never confers mutation authority over that seed.
    permitted = set(basis["by_seed"])
    related = permitted - own_seeds
    reading_map = {reading["key"]: {anchor["id"] for anchor in reading["evidence"]}
                   for reading in basis["readings"] if reading["key"] in own_readings}
    original = {row["key"]: row for row in basis["candidates"]}
    decisions, revised, added, holds = {}, {}, [], []

    requests = response.get("context_requests", [])
    _require(type(requests) is list and len(requests) <= 40, "seed_mapping_invalid_context_requests")
    for request in requests:
        validate(CONTEXT_REQUEST, request)
        _require(bool(request["reading_ids"]) and bool(request.get("origin_reading_ids")) and
                 set(request["reading_ids"]) <= set(basis["by_reading"]) and
                 set(request["origin_reading_ids"]) <= own_readings and not request.get("workspace_ids"),
                 "seed_mapping_invalid_context_request_scope")
    feedback = response.get("feedback", [])
    _require(type(feedback) is list and len(feedback) <= 300, "seed_mapping_invalid_feedback")
    for item in feedback:
        validate(FEEDBACK_V4, item)
    validate_feedback_actions(feedback, set(basis["by_reading"]))
    submitted = response["decisions"]
    _require(all(type(row) is dict and _id(row.get("reading_id")) for row in submitted),
             "seed_mapping_invalid_decision_shape")
    submitted_keys = [row["reading_id"] for row in submitted]
    _require(set(submitted_keys) == own_readings and len(submitted_keys) == len(own_readings),
             "seed_mapping_incomplete_decision_coverage")
    submitted_by_id = dict(zip(submitted_keys, submitted))
    for reading_id in scope["reading_ids"]:
        decision = submitted_by_id[reading_id]
        _require(set(decision) == _DECISION_FIELDS,
                 "seed_mapping_invalid_decision_shape")
        key, action = decision["reading_id"], decision["action"]
        reason = decision["reason"]
        _require(_id(key) and key in own_readings and key not in decisions and action in _ACTIONS
                 and type(reason) is str and bool(reason.strip()) and len(reason) <= 1200,
                 "seed_mapping_invalid_decision")
        changes, additions, merge_target = decision["changes"], decision["additional"], decision["merge_target"]
        _require(type(changes) is dict and changes.keys() <= CONTENT.keys() and type(additions) is list
                 and type(merge_target) is str and bool(changes) == (action == "revise")
                 and (action != "additional" or bool(additions)) and bool(merge_target) == (action == "merge_candidate"),
                 "seed_mapping_invalid_decision_payload")
        seed = basis["by_reading"][key]
        draft = deepcopy(original[seed])
        _cross_holds(holds, draft, own_seeds, related, original=True)
        if action == "revise":
            draft.update(deepcopy(changes))
            validate(SYNTH_RECORD, draft)
            content_from(draft)
            # Retain exactly previously unresolved external appearances if a
            # revision still needs them. Never admit an invented remote ID.
            _require(all(link["target"] in permitted or link in original[seed]["links"] for link in draft["links"]),
                     "seed_mapping_unknown_link_target")
            _cross_holds(holds, draft, own_seeds, related)
        if additions:
            local_ids = set()
            _require(len(additions) <= 20, "seed_mapping_addition_limit")
            for addition in additions:
                _require(type(addition) is dict and set(addition) == {"local_id", "content"}
                         and _id(addition["local_id"]) and addition["local_id"] not in local_ids
                         and type(addition["content"]) is dict and addition["content"].keys() == CONTENT.keys(),
                         "seed_mapping_invalid_addition")
                local_id = addition["local_id"]
                local_ids.add(local_id)
                candidate = _candidate(_addition_id(key, local_id), addition["content"], key, reading_map)
                _require(all(link["target"] in permitted for link in candidate["links"]),
                         "seed_mapping_unknown_link_target")
                _cross_holds(holds, candidate, own_seeds, related)
                added.append(candidate)
        if action == "unresolved":
            _hold(holds, seed, "unresolved_mapping", reason=reason)
        elif action == "merge_candidate":
            _require(merge_target in permitted and merge_target != seed, "seed_mapping_unknown_merge_target")
            _hold(holds, seed, "merge_requires_global_adjudication", target=merge_target, reason=reason)
            _hold(holds, merge_target, "merge_requires_global_adjudication", target=seed, reason=reason)
        revised[seed] = draft
        decisions[key] = deepcopy(decision)
    _require(decisions.keys() == own_readings, "seed_mapping_incomplete_decision_coverage")
    # Ownership and output order derive from the frozen batch, never the model.
    rows = [revised[basis["by_reading"][key]] for key in scope["reading_ids"]]
    decisions = [decisions[key] for key in scope["reading_ids"]]
    receipt = {"scope_digest": scope["scope_digest"], "batch_index": scope["batch_index"],
               "decisions": decisions, "candidates": rows, "additional": added, "holds": holds,
               "context_requests": deepcopy(requests), "feedback": deepcopy(feedback)}
    return {**receipt, "receipt_digest": claim_basis_digest(receipt)}


def apply_batch(inventory, scope, response):
    """Validate complete decisions and return reversible provisional changes.

    No other batch can mutate the owned seed, and no existing context can be
    updated or linked. Only exact owned reading evidence is inherited; semantic
    adequacy of the actual decision remains a separate review requirement.
    """
    return _apply_batch(inventory, _validated_basis(inventory), scope, response)


def combine_receipts(inventory, receipts, *, max_graph_checks=512):
    """Require every batch receipt and preserve full original/changed records.

    This is still a review input, never a save payload. The graph queue's
    validated projection is structural only; semantic holds are independent.
    """
    basis = _validated_basis(inventory)
    _require(type(receipts) is list and len(receipts) == len(basis["batches"]),
             "seed_mapping_incomplete_receipts")
    received = {}
    for receipt in receipts:
        _require(type(receipt) is dict and type(receipt.get("batch_index")) is int
                 and receipt["batch_index"] not in received,
                 "seed_mapping_invalid_receipt")
        index = receipt["batch_index"]
        scope = _batch_scope(inventory, basis, index)
        response = {"scope_digest": receipt.get("scope_digest"), "decisions": receipt.get("decisions"),
                    "context_requests": receipt.get("context_requests"), "feedback": receipt.get("feedback")}
        verified = _apply_batch(inventory, basis, scope, response)
        _require(verified == receipt, "seed_mapping_modified_receipt")
        received[index] = verified
    revised, additions, holds, requests, feedback = {}, [], [], [], []
    for index in range(len(basis["batches"])):
        receipt = received[index]
        revised.update({row["key"]: row for row in receipt["candidates"]})
        additions.extend(receipt["additional"])
        holds.extend(receipt["holds"])
        requests.extend(receipt["context_requests"])
        feedback.extend(receipt["feedback"])
    candidates = [revised[row["key"]] for row in basis["candidates"]] + additions
    _require(len({row["key"] for row in candidates}) == len(candidates), "seed_mapping_candidate_collision")
    graph = build_graph_repair_queue(candidates, [], max_graph_checks=max_graph_checks)
    return {"schema": VERSION, "inventory_digest": inventory.digest, "review_required": True,
            "candidates": candidates, "receipts": [received[index] for index in range(len(received))],
            "semantic_holds": holds, "context_requests": requests, "feedback": feedback, "graph_review": graph}
