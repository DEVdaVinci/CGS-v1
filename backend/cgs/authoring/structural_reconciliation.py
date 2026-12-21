"""Read-only targeted review of structurally invalid synthesis links."""
from uuid import uuid5

from .contracts import (CONTEXT_REQUEST, KINDS, ContractError, canonical, grounded_synthesis,
                        validate, validate_content, validate_graph)
from .graph_repair_queue import build_graph_repair_queue


def _issue(code, **details):
    return {"code": code, **details}


def _unique_inventory(rows, key):
    if not isinstance(rows, list):
        raise ContractError("invalid_structural_inventory")
    inventory = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get(key), str) or not row[key]:
            raise ContractError("invalid_structural_identity")
        if row[key] in inventory:
            raise ContractError("duplicate_structural_identity")
        inventory[row[key]] = row
    return inventory


def _candidate_rows(run, records, readings):
    if not hasattr(run, "source_ids"):
        raise ContractError("missing_structural_source_scope")
    existing, catalog = run.context["records"], run.context["wiki_catalog"]
    workspace = _unique_inventory(existing, "id")
    catalog_ids = _unique_inventory(catalog, "id")
    rejected_ids = _unique_inventory(run.context.get("rejected", []), "id")
    allowed_context_ids = workspace.keys() | catalog_ids.keys() | rejected_ids.keys()
    known = _unique_inventory(readings, "key")
    raw = _unique_inventory(records, "key")
    for row in existing:
        if row.get("kind") not in KINDS or type(row.get("revision")) is not int:
            raise ContractError("invalid_structural_context_record")
        validate_content(row["payload"])
    if any(row.get("kind") not in KINDS for row in catalog):
        raise ContractError("invalid_structural_catalog_record")
    output = {"records": records, "feedback": [], "unresolved": [], "limitations": []}
    proposals, report = grounded_synthesis(run, canonical(output), readings, existing, catalog)
    assigned = {record["target"] if record["operation"] == "update" else
                str(uuid5(run.id, "record:" + key)): key for key, record in raw.items()}
    residual = {str(uuid5(run.id, "residual:" + key)): key for key in report["unmapped_readings"]}
    if (set(assigned) & set(residual) or len(assigned) != len(raw) or
            len(proposals) != len(assigned) + len(residual)):
        raise ContractError("invalid_structural_proposal_mapping")
    mapped = _unique_inventory(proposals, "record_id")
    if (set(mapped) != set(assigned) | set(residual) or
            any(row["operation"] == "create" and row["record_id"] in workspace for row in proposals)):
        raise ContractError("invalid_structural_proposal_mapping")
    candidates = []
    for proposal in proposals:
        identifier = proposal["record_id"]
        source = raw[assigned[identifier]] if identifier in assigned else known[residual[identifier]]
        payload = proposal["payload"]
        candidates.append({**payload, "key": identifier, "kind": proposal["kind"],
                           "reading_ids": list(source["reading_ids"]) if identifier in assigned else [source["key"]],
                           "evidence_ids": [anchor["id"] for anchor in proposal["evidence"]],
                           "operation": proposal["operation"],
                           "target": identifier if proposal["operation"] == "update" else "",
                           "expected_revision": proposal["expected_revision"],
                           "before": proposal.get("before"), "group": proposal["group"],
                           "requires": proposal.get("explicit_dependencies", [])})
    return workspace, known, raw, assigned, candidates, allowed_context_ids


def _finding(item, assigned, raw, workspace, candidate_by_id):
    owner_id, target_id = item["owner_id"], item["link"]["target"]
    if owner_id not in assigned:
        raise ContractError("unmapped_structural_link_owner")
    owner = raw[assigned[owner_id]]
    target = raw[assigned[target_id]] if target_id in assigned else None
    if target is None and target_id not in workspace:
        raise ContractError("unmapped_structural_link_target")
    target_key = assigned.get(target_id, target_id)
    origin = list(dict.fromkeys(owner["reading_ids"]))
    reading_ids = list(dict.fromkeys(target["reading_ids"])) if target else origin.copy()
    workspace_ids = [identifier for identifier in dict.fromkeys([owner_id, target_id]) if identifier in workspace]
    link = item["link"]
    errors = sorted(set(item["contract_errors"].values()))
    reason = (f"Candidate {owner['key']} has a structurally invalid {link['relation']} link to {target_key} "
              f"at link position {item['link_index'] + 1}, role {link['role'] or 'unspecified'} "
              f"({', '.join(errors)}). Reconsider this exact relationship using the grounded owner and target "
              "readings and the permitted existing context. Preserve their distinct identities, evidence, roles, "
              "qualification, chronology and time domains. Correct only what the evidence establishes; if "
              "unsupported or ambiguous, retain a specific open author question. Do not invent a relationship or "
              "replace it with a weaker relation merely to pass a graph check.")
    evidence_ids = list(dict.fromkeys(candidate_by_id[owner_id]["evidence_ids"] +
                                      (candidate_by_id[target_id]["evidence_ids"] if target else [])))
    return {"owner_key": owner["key"], "target_key": target_key, "owner_id": owner_id, "target_id": target_id,
            "link_index": item["link_index"], "relation": link["relation"], "role": link["role"],
            "qualifier": link["qualifier"], "contract_errors": errors, "order_dependent": item.get("order_dependent", False),
            "reading_ids": reading_ids, "origin_reading_ids": origin, "workspace_ids": workspace_ids,
            "evidence_ids": evidence_ids, "reason": reason, "eligible": False}


def structural_review_requests(run, records, readings, *, other_requests=()):
    """Return bounded requests, exact root findings and a safe diagnostic issue.

    Produce the normal grounded proposals first, including the open residuals.
    The authorized context graph and actual assigned record IDs govern validity.
    Never modify the supplied candidates or accept the repair queue's projection
    as synthesis output. Only localized link appearances can generate requests.
    """
    try:
        workspace, known, raw, assigned, candidates, allowed_context_ids = _candidate_rows(run, records, readings)
        candidate_by_id = {row["key"]: row for row in candidates}
        context_graph = {key: (row["kind"], row["payload"]) for key, row in workspace.items()}
        validate_graph(context_graph)
    except ContractError as error:
        return [], [], _issue("structural_grounding_unavailable", contract_error=str(error))
    except (KeyError, TypeError, AttributeError, ValueError):
        return [], [], _issue("structural_grounding_unavailable", contract_error="incomplete_structural_basis")

    graph = {**context_graph, **{row["key"]: (row["kind"], row) for row in candidates}}
    duplicate_links = []
    for row in candidates:
        seen = set()
        for index, link in enumerate(row["links"]):
            identity = canonical(link)
            if identity in seen:
                duplicate_links.append({"owner_id": row["key"], "link_index": index, "link": link,
                                        "contract_errors": {"duplicate": "duplicate_structural_link"}})
            seen.add(identity)
    if not duplicate_links:
        try:
            validate_graph(graph)
            return [], [], None
        except ContractError:
            pass
    try:
        receipt = build_graph_repair_queue(candidates, list(workspace.values()))
        items = {}
        for item in [*receipt["link_findings"], *duplicate_links]:
            appearance = (item["owner_id"], item["link_index"])
            if appearance in items:
                items[appearance]["contract_errors"].update(item["contract_errors"])
            else:
                items[appearance] = {**item, "contract_errors": dict(item["contract_errors"])}
        findings = [_finding(item, assigned, raw, workspace, candidate_by_id) for item in items.values()]
    except ContractError as error:
        return [], [], _issue("structural_isolation_unavailable", contract_error=str(error))
    # Preserve both possible roots from order-dependent isolation. Detached
    # duplicate links and non-link graph invariants need an explicit hold first.
    if receipt["issue"] or duplicate_links:
        code = "duplicate_structural_link" if duplicate_links else "structural_isolation_unavailable"
        isolation = {field: receipt["issue"][field] for field in ("code", "contract_error")
                     if receipt["issue"] and field in receipt["issue"]}
        return [], findings, _issue(code, **({"isolation": isolation} if isolation else {}))
    allowed_hold_codes = {"invalid_link_appearance", "linked_candidate_held", "required_candidate_held", "joint_group_held"}
    if not findings or any(reason["code"] not in allowed_hold_codes
                           for held in receipt["held_owners"] for reason in held["reasons"]):
        return [], findings, _issue("structural_unlocalized_invariant")

    requests = []
    for finding in findings:
        request = {field: finding[field] for field in ("reading_ids", "origin_reading_ids", "workspace_ids", "reason")}
        try:
            validate(CONTEXT_REQUEST, request)
        except ContractError:
            finding["ineligible_reason"] = "structural_request_schema_limit"
            continue
        finding["eligible"] = True
        requests.append(request)
    # Keep every finding even when a combined scope is not safely bounded.
    combined = set()
    try:
        for request in [*other_requests, *requests]:
            validate(CONTEXT_REQUEST, request)
            referenced = set(request["reading_ids"]) | set(request.get("origin_reading_ids", []))
            if not referenced or referenced - known.keys() or set(request.get("workspace_ids", [])) - allowed_context_ids:
                raise ContractError("invalid_structural_request_scope")
            combined.update(referenced)
    except (ContractError, TypeError, KeyError):
        for finding in findings:
            finding["eligible"] = False
            finding["ineligible_reason"] = "invalid_structural_request_scope"
        return [], findings, _issue("invalid_structural_request_scope")
    if requests and (len(combined) * 2 > len(known) or combined == set(known)):
        for finding in findings:
            finding["eligible"] = False
            finding["ineligible_reason"] = "structural_request_scope_limit"
        return [], findings, _issue("structural_request_scope_limit")
    if any(not finding["eligible"] for finding in findings):
        return requests, findings, _issue("structural_request_schema_limit")
    return list({canonical(request): request for request in requests}.values()), findings, None
