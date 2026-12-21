"""Pinned independent mapping batches followed by ordinary global reconciliation."""
from copy import deepcopy
from hashlib import sha256
import json

from django.utils import timezone

from .contracts import ContractError, array, canonical, obj, string
from .models import AuthoringRegion
from .seeded_mapping import (MAPPING_INSTRUCTIONS, WIRE_SCHEMA, apply_mapping_wire, combine_receipts,
                             prepare_mapping_wire, seed_inventory)


PLAN_KEY = "seeded_mapping_pipeline"
PARTITION = "seed_partition"
ASSEMBLY = "seed_assembly"
OUTPUT_CAP = 16384
GLOBAL_OUTPUT_CAP = 16384
WORKERS = 2


def _require(condition, code):
    if not condition:
        raise ContractError(code)


def _digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def plan(run, region, readings, ranges):
    _require(run.budget_id and run.session.workspace.world_id is None and not any(run.context.get(key) for key in
             ("records", "wiki_catalog", "rejected", "browsing_context")) and PLAN_KEY not in run.report,
             "seed_mapping_requires_fresh_context")
    version = run.report.get("seeded_mapping_protocol", 1)
    if version == 2:
        from .analysis import source_manifest
        from .parallel_batch_planner import plan_parallel_batches
        windows = list(run.regions.filter(stage__in=("extract", "audit", "recheck"), completed_at__isnull=False)
                       .values("ordinal", "source_id", "start", "end"))
        ordered, ranges = plan_parallel_batches(readings, source_manifest(run), source_windows=windows,
            max_readings=min(30, max(1, (len(readings) + 1) // 2)))
        batches = [[row["key"] for row in ordered[start:end]] for start, end in ranges]
        inventory_digest = _digest({"readings": readings, "batches": batches, "source_ids": run.source_ids})
    else:
        _require(version == 1, "seed_mapping_invalid_protocol")
        batches = [[row["key"] for row in readings[start:end]] for start, end in ranges]
        inventory_digest = seed_inventory(readings, batches, source_ids=run.source_ids).digest
    _require(bool(readings) and bool(batches), "seed_mapping_empty_plan")
    floor = region.ordinal + 1
    assembly_ordinal = floor + len(batches)
    run.report[PLAN_KEY] = {"version": version, "phase": "partitions", "inventory_digest": inventory_digest,
        "ranges": [list(pair) for pair in ranges], "floor": floor, "assembly_ordinal": assembly_ordinal,
        "output_cap": OUTPUT_CAP, "global_output_cap": GLOBAL_OUTPUT_CAP, "workers": run.report.get("source_worker_limit", WORKERS)}
    if version == 2:
        run.report[PLAN_KEY]["batches"] = batches
    run.report["scope_history"] = [{"mode": "full", "reason": "seeded_independent_mapping", "selected": len(readings),
                                    "total": len(readings), "affected_targets": len(readings)}]
    AuthoringRegion.objects.bulk_create([
        *[AuthoringRegion(run=run, ordinal=floor + index, stage=PARTITION, start=start, end=end)
          for index, (start, end) in enumerate(ranges)],
        AuthoringRegion(run=run, ordinal=assembly_ordinal, stage=ASSEMBLY)])
    return {"reading_count": len(readings), "selected_reading_count": len(readings), "planned_regions": len(batches) + 1,
            "seeded_mapping": True}


def config(run):
    plan = run.report.get(PLAN_KEY)
    _require(isinstance(plan, dict) and plan.get("version") in (1, 2) and run.budget_id and
             plan.get("output_cap") == OUTPUT_CAP and plan.get("global_output_cap") == GLOBAL_OUTPUT_CAP and plan.get("workers") in (2, 3) and
             plan.get("workers") == run.report.get("source_worker_limit", WORKERS),
             "seed_mapping_invalid_plan")
    return plan


def grouped_active(run):
    return run.report.get(PLAN_KEY, {}).get("version") == 2


def grouped_inventory(run):
    from .analysis import run_readings
    plan = config(run)
    readings = run_readings(run)
    batches = plan.get("batches")
    _require(plan["version"] == 2 and isinstance(batches, list) and
             _digest({"readings": readings, "batches": batches, "source_ids": run.source_ids}) == plan["inventory_digest"],
             "grouped_mapping_stale_inventory")
    by_key = {row["key"]: row for row in readings}
    keys = [key for batch in batches for key in batch]
    _require(len(keys) == len(set(keys)) == len(by_key) and set(keys) == set(by_key), "grouped_mapping_invalid_batches")
    return by_key, batches


def grouped_details(run, region):
    by_key, batches = grouped_inventory(run)
    return [by_key[key] for key in batches[batch_index(run, region)]]


def inventory_for_run(run):
    from .analysis import run_readings
    plan = config(run)
    readings = run_readings(run)
    batches = [[row["key"] for row in readings[start:end]] for start, end in plan["ranges"]]
    inventory = seed_inventory(readings, batches, source_ids=run.source_ids)
    _require(inventory.digest == plan["inventory_digest"], "seed_mapping_stale_reading_basis")
    return inventory


def batch_index(run, region):
    plan = config(run)
    index = region.ordinal - plan["floor"]
    _require(plan["phase"] == "partitions" and region.stage == PARTITION and region.run_id == run.pk and
             0 <= index < len(plan["ranges"]) and [region.start, region.end] == plan["ranges"][index],
             "seed_mapping_wrong_partition")
    return index


def request(run, region):
    from .analysis import FEEDBACK_ACTION_INSTRUCTIONS, CURRENT_MEANING_INSTRUCTIONS
    wire = prepare_mapping_wire(inventory_for_run(run), batch_index(run, region))
    data = canonical(wire)
    _require(len(data.encode()) <= 1_000_000, "seed_mapping_scope_too_large")
    return (MAPPING_INSTRUCTIONS + "\nReturn optional feedback using the exact ordinary interpretation routes and action schema. " +
            FEEDBACK_ACTION_INSTRUCTIONS + CURRENT_MEANING_INSTRUCTIONS + canonical(WIRE_SCHEMA)), data


def output_cap(run, region):
    batch_index(run, region)
    return config(run)["output_cap"]


def ground_partition(run, region, output, *, context_delivery=None):
    if grouped_active(run):
        from .grouped_mapping import ground
        return ground(run, region, output, grouped_details(run, region), context_delivery=context_delivery)
    def unique_pairs(pairs):
        value = dict(pairs)
        _require(len(value) == len(pairs), "seed_mapping_duplicate_json_key")
        return value

    def invalid_constant(_value):
        raise ContractError("seed_mapping_invalid_json")

    try:
        value = json.loads(output, object_pairs_hook=unique_pairs, parse_constant=invalid_constant)
    except (ValueError, RecursionError) as error:
        raise ContractError("seed_mapping_invalid_json") from error
    return apply_mapping_wire(inventory_for_run(run), batch_index(run, region), value)


def assemble(run, region):
    plan = config(run)
    _require(plan["phase"] == "partitions" and region.ordinal == plan["assembly_ordinal"], "seed_mapping_wrong_assembly")
    parts = list(run.regions.filter(stage=PARTITION, completed_at__isnull=False).order_by("ordinal"))
    _require([part.ordinal for part in parts] == list(range(plan["floor"], plan["assembly_ordinal"])),
             "seed_mapping_incomplete_receipts")
    if grouped_active(run):
        from .grouped_mapping import combine
        by_key, batches = grouped_inventory(run)
        part, holds, covered = combine([item.result for item in parts], batches)
        reading_count = len(by_key)
        run.report["grouped_mapping_coverage"] = {"mapped": covered, "open": reading_count - covered}
    else:
        inventory = inventory_for_run(run)
        combined = combine_receipts(inventory, [part.result for part in parts])
        records = deepcopy(combined["candidates"])
        known = {row["key"]: row for row in records}
        # Nonlocal link requests cannot become a dangling persisted draft link.
        # Their exact appearances remain in immutable receipts and review holds.
        for row in records:
            row["links"] = [link for link in row["links"] if link["target"] in known]
        holds = []
        for index, issue in enumerate(combined["semantic_holds"], 1):
            linked = [issue.get("candidate_id"), issue.get("owner"), issue.get("target"), issue.get("link", {}).get("target")]
            candidate_ids = list(dict.fromkeys(key for key in linked if key in known))
            reading_ids = list(dict.fromkeys(key for candidate in candidate_ids for key in known[candidate]["reading_ids"]))
            holds.append({"hold_id": f"H{index}", "issue": issue, "candidate_ids": candidate_ids, "reading_ids": reading_ids})
        part = {"records": records, "feedback": combined["feedback"], "unresolved": [], "limitations": [], "confirmations": [],
                "context_requests": combined["context_requests"]}
        reading_count = len(inventory.snapshot()["readings"])
    result = {"part": part, "holds": holds, "context_requests": part["context_requests"],
              "receipt_digests": [part.result["receipt_digest"] for part in parts]}
    region.result = result
    region.completed_at = timezone.now()
    region.save(update_fields=["result", "completed_at"])
    run.report[PLAN_KEY] = {**plan, "phase": "global", "assembly_digest": _digest(result)}
    run.report["partition_floor"] = region.ordinal
    run.report["seeded_inventory"] = {"readings": reading_count, "partitions": len(parts),
        "candidates": len(part["records"]), "holds": len(holds), "assembly_ordinal": region.ordinal}
    AuthoringRegion.objects.create(run=run, ordinal=region.ordinal + 1, stage="reconcile")
    return result


def assembly_result(run):
    plan = config(run)
    row = run.regions.filter(ordinal=plan["assembly_ordinal"], stage=ASSEMBLY, completed_at__isnull=False).first()
    _require(row and _digest(row.result) == plan.get("assembly_digest"), "seed_mapping_stale_assembly")
    return row.result


def global_active(run):
    return run.report.get(PLAN_KEY, {}).get("phase") == "global"


def review_packet(run, reading_keys):
    assembled = assembly_result(run)
    from .analysis import translate_reading_result
    return {"holds": [{**hold, "reading_ids": [reading_keys[key] for key in hold["reading_ids"]]}
                      for hold in assembled["holds"]],
            "context_requests": [{**item, "reading_ids": [reading_keys[key] for key in item["reading_ids"]],
                "origin_reading_ids": [reading_keys[key] for key in item["origin_reading_ids"]]}
                for item in assembled["context_requests"]],
            "feedback": translate_reading_result({"feedback": assembled["part"]["feedback"]}, reading_keys, {})["feedback"]}


def global_schema(schema):
    dispositions = array(obj({"hold_id": string(30), "status": {"enum": ["supported", "open", "context_required"]},
                              "reading_ids": array(string(80), 100), "reason": string(1200)}), 3000)
    return {**schema, "properties": {**schema["properties"], "seed_dispositions": dispositions},
            "required": [*schema["required"], "seed_dispositions"]}


GLOBAL_GUIDANCE = ("The independently mapped reading seeds are provisional, not established facts. Evaluate every supplied "
    "hold exactly once in seed_dispositions using its exact H identifier, supported reading handles, a reason, and status "
    "supported, open, or context_required. A supported merge requires an explicit identity_merges action; a cross-batch "
    "link must preserve the exact relation and qualification in the resulting graph. Keep unresolved nonlocal identities "
    "and source meanings open or request necessary exact reading context. The prior batch context requests remain review "
    "obligations. Independently review the full inventory for omissions, corrections, competing meanings and relationships. ")


def check_dispositions(run, decisions, readings, resolution, final_records):
    assembled = assembly_result(run)
    holds = {hold["hold_id"]: hold for hold in assembled["holds"]}
    _require(len(decisions) == len(holds) and {row["hold_id"] for row in decisions} == set(holds),
             "seed_mapping_incomplete_global_disposition")
    known_reads = {row["key"] for row in readings}
    records = {row["key"]: row for row in final_records}
    original_names = {row["key"]: row["title"] for row in assembled["part"]["records"]}
    merges = {row["from"]: row["to"] for row in resolution.get("identity_merges", [])}
    def survivor(key):
        seen = set()
        while key in merges and key not in seen:
            seen.add(key)
            key = merges[key]
        return key

    results = []
    for decision in decisions:
        hold = holds[decision["hold_id"]]
        issue = hold["issue"]
        support = set(decision["reading_ids"])
        _require(support and support <= known_reads and bool(support & set(hold["reading_ids"])),
                 "seed_mapping_invalid_global_support")
        resolved = False
        if decision["status"] == "supported":
            if issue["code"] == "merge_requires_global_adjudication":
                left, right = issue["candidate_id"], issue["target"]
                common = survivor(left)
                resolved = (common == survivor(right) and common in records and
                            all(key == common or key not in records for key in (left, right)))
            elif issue["code"] == "cross_batch_link":
                row = records.get(survivor(issue["candidate_id"]))
                link = {**issue["link"], "target": survivor(issue["link"]["target"])}
                resolved = row is not None and link in row["links"] and link["target"] in records
            elif issue["code"] == "cross_batch_endpoint":
                owner = records.get(survivor(issue["owner"]))
                resolved = owner is not None and any(link["target"] == survivor(issue["candidate_id"]) and
                    link["target"] in records for link in owner["links"])
        results.append({**hold, "decision": decision, "resolved": resolved,
                        "candidate_titles": [original_names[key] for key in hold["candidate_ids"]]})
    return {"dispositions": results, "remaining": sum(not row["resolved"] for row in results),
            "context_requests": assembled["context_requests"]}
