"""Offline isolation of graph failures in an exact provisional inventory.

The original candidate rows and authorized context are immutable replay input.
Only full, unchanged candidate rows can enter the separately validated
analysis projection. Findings and held rows require review before any repair;
this module never proposes a replacement link or authorizes publication.
"""
from collections import defaultdict, deque
from copy import deepcopy

from .claim_shadow import claim_basis_digest
from .contracts import (CONTENT, KINDS, LINK, SYNTH_FIELDS, ContractError, content_from,
                        string, validate, validate_content, validate_graph)


class _GraphLimit(Exception):
    """The local validator has reached its explicitly bounded check count."""


def _inventory(rows, field):
    if not isinstance(rows, list):
        raise ContractError("graph_repair_invalid_inventory")
    result = {}
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get(field), str) or not row[field].strip()
                or len(row[field]) > 80):
            raise ContractError("graph_repair_invalid_identity")
        if row[field] in result:
            raise ContractError("graph_repair_duplicate_identity")
        result[row[field]] = row
    return result


def _kind(row):
    if row.get("kind") not in KINDS:
        raise ContractError("graph_repair_invalid_kind")
    return row["kind"]


def _hold(held, owner, **reason):
    if reason not in held[owner]:
        held[owner].append(reason)


def _hold_closure(candidates, held):
    """Keep incoming reference/dependency owners and joint groups together."""
    incoming, members = defaultdict(list), defaultdict(list)
    for owner, row in candidates.items():
        links = row.get("links")
        if isinstance(links, list):
            for index, link in enumerate(links):
                target = link.get("target") if isinstance(link, dict) else None
                if isinstance(target, str) and target in candidates and target != owner:
                    incoming[target].append((owner, {"code": "linked_candidate_held", "target": target, "link_index": index}))
        requires = row.get("requires", [])
        if isinstance(requires, list):
            for index, target in enumerate(requires):
                if isinstance(target, str) and target in candidates and target != owner:
                    incoming[target].append((owner, {"code": "required_candidate_held", "target": target, "requires_index": index}))
        group = row.get("group", "")
        if isinstance(group, str) and group:
            members[group].append(owner)
    queue = deque(owner for owner in candidates if owner in held)
    closed_groups = set()
    while queue:
        target = queue.popleft()
        for owner, reason in incoming[target]:
            if owner not in held:
                queue.append(owner)
            _hold(held, owner, **reason)
        group = candidates[target].get("group", "")
        if isinstance(group, str) and group and group not in closed_groups:
            closed_groups.add(group)
            for owner in members[group]:
                if owner != target:
                    if owner not in held:
                        queue.append(owner)
                    _hold(held, owner, code="joint_group_held", target=target, group=group)


def _isolate(items, check, failures, direction):
    """Find failing original appearances using batched monotone admission."""
    accepted = set()

    def visit(batch):
        if not batch:
            return
        try:
            check(accepted.union(batch))
        except ContractError as error:
            if len(batch) == 1:
                failures[batch[0]][direction] = str(error)
            else:
                middle = len(batch) // 2
                visit(batch[:middle])
                visit(batch[middle:])
        else:
            accepted.update(batch)

    visit(items)
    return accepted


def build_graph_repair_queue(candidates, existing, *, provenance=None, satisfied_dependencies=(), max_graph_checks=512):
    """Return an exact local receipt with an analysis-only admissible projection.

    Candidates are ordered, folded provisional synthesis rows keyed by
    `key`. Existing context is the caller's pinned, authorized inventory of
    typed records keyed by `id` with `kind` and `payload`. The caller must
    provide the complete authorized graph needed by these records. Optional
    source/support provenance is copied verbatim into the local replay basis.
    A materialized update must use its exact existing record identity, kind
    and pinned revision. An admitted update overlays its old payload; a held
    update leaves the authorized baseline record untouched. The optional
    satisfied dependencies identify already-saved proposals in that baseline.

    A graph failure can have multiple interacting link appearances. Forward
    and reverse admission retain both sets of findings; every implicated owner
    is held as a full original row. Incoming links, explicit prerequisites
    and joint groups propagate holds. A failed context, unexplained graph
    invariant or check-budget exhaustion leaves an explicit unresolved result.
    """
    if type(max_graph_checks) is not int or max_graph_checks < 1:
        raise ContractError("graph_repair_invalid_check_limit")
    if (not isinstance(satisfied_dependencies, (list, tuple)) or
            any(not isinstance(key, str) for key in satisfied_dependencies) or
            len(set(satisfied_dependencies)) != len(satisfied_dependencies)):
        raise ContractError("graph_repair_invalid_satisfied_dependencies")
    basis = deepcopy({"candidates": candidates, "existing": existing, "provenance": provenance})
    if satisfied_dependencies:
        basis["satisfied_dependencies"] = list(satisfied_dependencies)
    basis_digest = claim_basis_digest(basis)
    candidates = _inventory(basis["candidates"], "key")
    existing = _inventory(basis["existing"], "id")
    satisfied = set(satisfied_dependencies)
    if satisfied - existing.keys() or satisfied & candidates.keys():
        raise ContractError("graph_repair_invalid_satisfied_dependencies")

    checks = 0
    held, failures = defaultdict(list), defaultdict(dict)
    issue = None
    context_graph, graph = {}, {}
    context_valid = False
    admitted = set()

    def check(records):
        nonlocal checks
        if checks >= max_graph_checks:
            raise _GraphLimit()
        checks += 1
        validate_graph(records)

    # Even an empty projection needs a verified authorized base graph.
    context_owner = None
    try:
        for context_owner, row in existing.items():
            kind = _kind(row)
            if not isinstance(row.get("payload"), dict):
                raise ContractError("graph_repair_invalid_context_payload")
            validate_content(row["payload"])
            context_graph[context_owner] = (kind, row["payload"])
        context_owner = None
        check(context_graph)
        context_valid = True
    except ContractError as error:
        issue = {"code": "authorized_context_not_valid", "contract_error": str(error)}
        if context_owner is not None:
            issue["context_id"] = context_owner

    if context_valid:
        for owner, row in candidates.items():
            try:
                kind = _kind(row)
                operation, prior = row.get("operation", "create"), existing.get(owner)
                if operation == "update":
                    if not prior or row.get("target", owner) != owner:
                        raise ContractError("graph_repair_update_identity_unavailable")
                    if kind != prior["kind"]:
                        raise ContractError("graph_repair_update_kind_mismatch")
                    if (type(row.get("expected_revision")) is not int or type(prior.get("revision")) is not int or
                            row["expected_revision"] != prior.get("revision") or
                            ("before" in row and claim_basis_digest(row["before"]) != claim_basis_digest(prior["payload"]))):
                        raise ContractError("graph_repair_update_stale")
                elif operation != "create" or prior is not None or row.get("target"):
                    raise ContractError("graph_repair_non_update_overlap_or_operation")
                links = row.get("links")
                if not isinstance(links, list) or len(links) > CONTENT["links"]["maxItems"]:
                    raise ContractError("graph_repair_invalid_link_inventory")
                payload = content_from({**row, "links": []})
                validate(SYNTH_FIELDS["requires"], row.get("requires", []))
                validate(string(100, empty=True), row.get("group", ""))
            except ContractError as error:
                _hold(held, owner, code="non_link_content_or_structure", contract_error=str(error))
                continue
            graph[owner] = (kind, payload)
            for index, required in enumerate(row.get("requires", [])):
                if required not in candidates and required not in satisfied:
                    _hold(held, owner, code="unresolved_proposal_dependency", target=required, requires_index=index)

        def check_links(appearances):
            records = dict(context_graph)
            for owner, (kind, payload) in graph.items():
                links = [link for index, link in enumerate(candidates[owner]["links"])
                         if (owner, index) in appearances]
                records[owner] = (kind, {**payload, "links": links})
            check(records)

        try:
            # Updating typed fields can invalidate a frozen incoming saved
            # link even before any new link is admitted. Identify individually
            # invalid overlays, restore their old nodes and recheck the
            # remaining skeleton. Coupled non-link failures stay unresolved.
            try:
                check_links(set())
            except ContractError:
                invalid_overlays = []
                for owner, row in graph.items():
                    if owner not in context_graph:
                        continue
                    try:
                        check({**context_graph, owner: row})
                    except ContractError as error:
                        _hold(held, owner, code="update_non_link_graph_conflict", contract_error=str(error))
                        invalid_overlays.append(owner)
                if not invalid_overlays:
                    raise
                for owner in invalid_overlays:
                    del graph[owner]
                check_links(set())
            items = []
            known = context_graph.keys() | graph.keys()
            for owner, row in candidates.items():
                if owner not in graph:
                    continue
                for index, link in enumerate(row["links"]):
                    appearance = (owner, index)
                    try:
                        validate(LINK, link)
                        if link["target"] not in known:
                            code = ("target_candidate_unavailable" if link["target"] in candidates
                                    else "dangling_draft_reference")
                            raise ContractError(code)
                    except ContractError as error:
                        failures[appearance]["direct"] = str(error)
                    else:
                        items.append(appearance)
            forward = _isolate(items, check_links, failures, "forward")
            if len(forward) == len(items):
                reverse = forward
            else:
                reverse = _isolate(items[::-1], check_links, failures, "reverse")
            check_links(forward & reverse)
        except _GraphLimit:
            issue = {"code": "graph_check_limit_reached"}
        except ContractError as error:
            issue = {"code": "unresolved_graph_invariant", "contract_error": str(error)}

    findings = []
    for owner, row in candidates.items():
        links = row.get("links")
        if isinstance(links, list):
            for index, link in enumerate(links):
                reasons = failures.get((owner, index))
                if reasons:
                    appearance = {"owner_id": owner, "link_index": index, "link": link}
                    identity = claim_basis_digest(appearance)
                    findings.append({**appearance, "appearance_id": identity, "contract_errors": reasons,
                                     "order_dependent": ("forward" in reasons) != ("reverse" in reasons)})
                    _hold(held, owner, code="invalid_link_appearance", appearance_id=identity)

    if not issue:
        _hold_closure(candidates, held)
        admitted = set(candidates) - held.keys()
        try:
            projection_graph = {**context_graph, **{
                owner: (_kind(row), content_from(row)) for owner, row in candidates.items() if owner in admitted}}
            check(projection_graph)
        except _GraphLimit:
            issue = {"code": "graph_check_limit_reached"}
        except ContractError as error:
            issue = {"code": "unresolved_projection_invariant", "contract_error": str(error)}
    if issue:
        # The authorized context by itself is the only projection established
        # if isolation was incomplete. Preserve every candidate for review.
        admitted = set()
        for owner in candidates:
            _hold(held, owner, code=issue["code"])
        _hold_closure(candidates, held)

    projection_ids = [owner for owner in candidates if owner in admitted]
    projection = {"state": "validated" if context_valid else "unavailable", "analysis_only": True,
                  "candidate_ids": projection_ids, "candidates": [candidates[owner] for owner in projection_ids],
                  "context_ids": list(existing)}
    held_owners = [{"candidate_id": owner, "reasons": held[owner],
                    "reading_ids": row.get("reading_ids", []), "evidence_ids": row.get("evidence_ids", [])}
                   for owner, row in candidates.items() if owner in held]
    body = {"schema_version": 1, "basis": basis, "basis_digest": basis_digest, "max_graph_checks": max_graph_checks,
            "graph_checks": checks, "status": "unresolved" if issue else "localized",
            "issue": issue, "link_findings": findings, "held_owners": held_owners, "projection": projection}
    return deepcopy({**body, "receipt_digest": claim_basis_digest(body)})


def restore_graph_repair_basis(receipt):
    """Verify deterministic replay, then return the exact original local basis."""
    if not isinstance(receipt, dict) or not isinstance(receipt.get("basis"), dict):
        raise ContractError("graph_repair_invalid_receipt")
    basis = receipt["basis"]
    if set(basis) not in ({"candidates", "existing", "provenance"},
                         {"candidates", "existing", "provenance", "satisfied_dependencies"}):
        raise ContractError("graph_repair_invalid_receipt")
    rebuilt = build_graph_repair_queue(basis["candidates"], basis["existing"], provenance=basis["provenance"],
                                       satisfied_dependencies=basis.get("satisfied_dependencies", ()),
                                       max_graph_checks=receipt.get("max_graph_checks"))
    if claim_basis_digest(rebuilt) != claim_basis_digest(receipt):
        raise ContractError("graph_repair_receipt_changed")
    return deepcopy(rebuilt["basis"])
