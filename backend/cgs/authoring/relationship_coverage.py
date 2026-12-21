"""Identify a missing explicitly typed endpoint in a grounded relationship."""


def endpoint_review_requests(records, known_reading_ids, *, other_requests=()):
    known = set(known_reading_ids)
    requests = []
    findings = []
    for record in records:
        if record["kind"] != "relationship":
            continue
        roles = {link["relation"] for link in record["links"]}
        endpoints = roles & {"subject", "object"}
        if len(endpoints) != 1:
            continue
        missing = ({"subject", "object"} - endpoints).pop()
        ids = list(dict.fromkeys(record["reading_ids"]))
        reason = (f"Relationship candidate {record['key']} ({record['title']}) has no linked {missing}. "
                  "Reconsider materialization using its exact grounded readings. If they establish another party "
                  "without identifying it, represent the open referent and link the correct role. Preserve the "
                  "existing party and qualifications. If the other party is unsupported, retain a specific open "
                  "author question. Do not invent an identity or duplicate an existing party.")
        finding = {"candidate_id": record["key"], "missing_role": missing, "reading_ids": ids,
                   "reason": reason, "eligible": bool(ids and len(ids) <= 40 and set(ids) <= known and len(reason) <= 1200)}
        findings.append(finding)
        if finding["eligible"]:
            requests.append({"origin_reading_ids": ids, "reading_ids": ids, "workspace_ids": [], "reason": reason})
    combined = {key for request in [*requests, *other_requests]
                for key in [*request["origin_reading_ids"], *request["reading_ids"]]}
    if requests and (combined == known or len(combined) > max(2, len(known) * 0.5)):
        for finding in findings:
            finding["eligible"] = False
        return [], findings
    return requests, findings


def required_endpoint_context(records, requested_reading_ids, affected_targets):
    """Keep exact affected candidates and their immediate graph dependencies."""
    requested = set(requested_reading_ids)
    affected = set(affected_targets)
    roots = {record["key"] for record in records if record["key"] in affected and
             requested.intersection(record["reading_ids"])}
    by_key = {record["key"]: record for record in records}
    support = {key for root in roots for key in by_key[root]["reading_ids"]}
    outgoing = {link["target"] for root in roots for link in by_key[root]["links"]}
    outgoing.update(key for root in roots for key in by_key[root].get("requires", []))
    groups = {by_key[root].get("group") for root in roots} - {None, ""}
    incoming = {record["key"] for record in records if
                any(link["target"] in roots for link in record["links"]) or
                roots.intersection(record.get("requires", [])) or record.get("group") in groups}
    return roots | (outgoing & by_key.keys()) | incoming, support, outgoing - by_key.keys()
