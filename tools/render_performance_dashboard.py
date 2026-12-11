"""Build the offline CGS diagnostics report from one or more local logs."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
import sys


PREFIX = "CGS_PERF "
SCOPED_TEXT = (
    "route", "method", "operation", "save_path", "work_id", "work_kind", "outcome", "queue_reason",
    "parent_event_id", "clock_domain", "child_capture", "sql_scope", "worker_peak_rss_measurement",
)
SCOPED_NUMBERS = (
    "status", "contexts_found", "contexts_processed", "contexts_in_batch", "interactive_checks",
    "generation", "ready_wait_ms", "started_monotonic_ns", "parent_stage_id", "logger_dropped_events",
    "stages_omitted", "peak_memory_bytes", "worker_rss_lower_bound_bytes", "supervisor_peak_rss_bytes",
    "wait4_peak_rss_bytes", "memory_limit_bytes",
)


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= sys.maxsize


def text(value):
    return isinstance(value, str) and 0 < len(value) <= 120


def timestamp(value):
    try:
        time = datetime.fromisoformat(value)
        return time.timestamp() * 1000 if time.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def timing(value, stage=False):
    if not isinstance(value, dict) or not text(value.get("name")) or not number(value.get("duration_ms")):
        return None
    if stage and (not number(value.get("offset_ms")) or any(
            key in value and not number(value[key]) for key in ("self_ms", "sql_count", "sql_ms"))):
        return None
    data = {key: value[key] for key in ("name", "duration_ms")}
    for key in ("offset_ms", "self_ms", "sql_count", "sql_ms", "stage_id", "parent_stage_id"):
        if number(value.get(key)):
            data[key] = value[key]
    if data.get("self_ms", 0) > data["duration_ms"]:
        return None
    return data


def clean_event(event):
    if not isinstance(event, dict):
        return None
    parsed = timing(event)
    absolute = timestamp(event.get("started_at"))
    if parsed is None or absolute is None or not all(text(event.get(key)) for key in ("id", "environment", "build")):
        return None
    result = {**parsed, "wall_ms": absolute}
    for key in ("id", "environment", "build", *SCOPED_TEXT):
        if text(event.get(key)):
            result[key] = event[key]
    for key in SCOPED_NUMBERS:
        if number(event.get(key)) and (key != "generation" or type(event[key]) is int):
            result[key] = event[key]
    result["context_count_complete"] = event.get("context_count_complete") is True
    stages = event.get("stages", [])
    invalid = 0
    seen = set()
    valid = []
    if not isinstance(stages, list):
        invalid, stages = 1, []
    for row in stages:
        stage = timing(row, stage=True)
        if (stage is None or stage["offset_ms"] + stage["duration_ms"] > result["duration_ms"] + 1
                or (stage.get("stage_id") in seen)):
            invalid += 1
        else:
            if "stage_id" in stage:
                seen.add(stage["stage_id"])
            valid.append(stage)
    return {**result, "stages": sorted(valid, key=lambda row: row["offset_ms"]), "invalid_stages": invalid}


def identity(event):
    return event["environment"], event["build"], event["id"]


def read_events(lines):
    quality = Counter()
    events, fingerprints, conflicts = {}, {}, set()
    for line in lines:
        _, marker, payload = line.partition(PREFIX)
        if not marker:
            continue
        quality["trace_lines"] += 1
        try:
            event = json.loads(payload)
            if not isinstance(event, dict):
                raise ValueError
            if type(event.get("schema")) is not int or event["schema"] != 1:
                quality["unsupported_schema"] += 1
                continue
            clean = clean_event(event)
            if clean is None:
                raise ValueError
            fingerprint = json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        except (ValueError, TypeError, RecursionError, OverflowError):
            quality["invalid_events"] += 1
            continue
        key = identity(clean)
        variants = fingerprints.setdefault(key, set())
        if fingerprint in variants:
            quality["duplicate_events"] += 1
            continue
        if variants:
            conflicts.add(key)
            events.pop(key, None)
        else:
            events[key] = clean
        variants.add(fingerprint)
    rows = list(events.values())
    quality.update({
        "event_id_collisions": len(conflicts),
        "quarantined_events": sum(len(fingerprints[key]) for key in conflicts),
        "kept_events": len(rows),
        "invalid_stages": sum(row["invalid_stages"] for row in rows),
        "omitted_stages": sum(row.get("stages_omitted", 0) for row in rows),
        "reported_logger_drops": sum(row.get("logger_dropped_events", 0) for row in rows),
    })
    return rows, quality


def group_events(events):
    attached = defaultdict(set)
    for event in events:
        if event.get("work_id") and event.get("parent_event_id"):
            scope = (event["environment"], event["build"], event["parent_event_id"])
            attached[scope].add(event["work_id"])
    groups = defaultdict(list)
    for event in events:
        linked = attached[identity(event)]
        work = event.get("work_id")
        if not work and len(linked) == 1:
            work = next(iter(linked))
        key = (*identity(event)[:2], "work", work) if work else (*identity(event)[:2], "event", event["id"])
        groups[key].append(event)
    return groups


def validation_time(events):
    duration, found = 0.0, False
    for event in events:
        legacy_end = None
        for stage in event["stages"]:
            if not stage["name"].startswith("validate_") or stage["name"] == "validate_request":
                continue
            found = True
            if "self_ms" in stage:
                duration += stage["self_ms"]
            else:
                start = stage["offset_ms"]
                end = start + stage["duration_ms"]
                duration += max(0, end - max(start, legacy_end if legacy_end is not None else start))
                legacy_end = max(end, legacy_end if legacy_end is not None else end)
    return round(duration, 3) if found else None


def clock_offsets(events, initial):
    domain = initial.get("clock_domain")
    aligned = bool(domain) and all(
        row.get("clock_domain") == domain and "started_monotonic_ns" in row for row in events
    )
    time = {row["id"]: row["wall_ms"] - initial["wall_ms"] for row in events}
    skew = False
    if aligned:
        measured = {row["id"]: (row["started_monotonic_ns"] - initial["started_monotonic_ns"]) / 1_000_000
                    for row in events}
        skew = any(abs(measured[key] - offset) > 100 for key, offset in time.items())
        time = measured
    return time, aligned, skew


def associate_workers(events):
    attempts = sorted((row for row in events if row["name"] == "worker_attempt"),
                      key=lambda row: (row.get("generation", 0), row["wall_ms"]))
    children = [row for row in events if row["name"] == "save_worker"]
    children_by_attempt = {}
    problems = Counter()
    attached_children = set()
    generations = {row["generation"] for row in attempts if row.get("generation", 0) > 0}
    if generations:
        problems["missing_attempt_generations"] = max(generations) - len(generations)
    for attempt in attempts:
        matched = [child for child in children if child.get("parent_event_id") == attempt["id"]]
        peers = [row for row in attempts if row.get("generation") == attempt.get("generation")]
        if not matched and attempt.get("generation") and len(peers) == 1:
            matched = [child for child in children if not child.get("parent_event_id")
                       and child.get("generation") == attempt["generation"]]
        if len(matched) == 1 and matched[0].get("generation") == attempt.get("generation"):
            children_by_attempt[attempt["id"]] = matched[0]
            attached_children.add(matched[0]["id"])
        elif len(matched):
            problems["ambiguous_worker_links"] += 1
        elif (attempt.get("work_kind") == "save_validation"
              and attempt.get("outcome") not in {"capacity", "lost_lease"}):
            if attempt.get("child_capture") == "unavailable":
                problems["child_capture_unavailable"] += 1
            else:
                problems["unobserved_child_spans"] += 1
    problems["orphan_child_spans"] = len(children) - len(attached_children)
    return attempts, children_by_attempt, problems


def summarize(group, events):
    requests = [row for row in events if row["name"] == "request"]
    submissions = [row for row in requests if row.get("save_path") != "existing_receipt"]
    queued = [row for row in submissions if row.get("status") == 202]
    initial = min(queued or submissions or requests or events, key=lambda row: row["wall_ms"])
    clock, aligned, skew = clock_offsets(events, initial)
    events.sort(key=lambda row: clock[row["id"]])
    attempts, children, problems = associate_workers(events)
    if attempts and not submissions:
        problems["missing_submission"] += 1
    problems["clock_not_comparable"] = int(not aligned and len(events) > 1)
    problems["wall_clock_skew"] = int(skew)
    problems["partial_stage_records"] = sum(bool(row["invalid_stages"] or row.get("stages_omitted")) for row in events)

    completed = [row for row in attempts if row.get("outcome") == "complete"]
    publish = None
    publish_time = None
    if len(completed) == 1:
        attempt = completed[0]
        child = children.get(attempt["id"])
        stages = [row for row in child["stages"] if row["name"] == "publish"] if child else []
        if len(stages) == 1:
            publish = stages[0]["duration_ms"]
            observed = clock[child["id"]] + stages[0]["offset_ms"] + publish
            attempt_end = clock[attempt["id"]] + attempt["duration_ms"]
            if (aligned and queued and 0 <= observed <= attempt_end + 2
                    and clock[child["id"]] >= clock[attempt["id"]] - 2):
                publish_time = round(observed, 3)
        else:
            problems["publication_span_unobserved"] += 1
    if len(completed) > 1:
        problems["ambiguous_worker_links"] += 1

    op = initial.get("operation") or initial.get("route") or initial.get("work_kind") or initial["name"]
    if initial.get("save_path") == "existing_receipt":
        op += " (receipt replay)"
    state = attempts[-1].get("outcome") if attempts else "queued" if initial.get("status") == 202 else None
    start = min(clock.values())
    end = max(clock[row["id"]] + row["duration_ms"] for row in events)
    trace = []
    for row in events:
        offset = clock[row["id"]]
        if row["name"] == "worker_attempt":
            # The same-process timer includes the wait for a separate child.
            # A matched, comparable child gives the only observed exclusion.
            row = dict(row)
            elapsed_self = row.pop("self_ms", None)
            child = children.get(row["id"])
            if aligned and child and elapsed_self is not None:
                child_start = clock[child["id"]]
                child_end = child_start + child["duration_ms"]
                if offset - 2 <= child_start and child_end <= offset + row["duration_ms"] + 2:
                    row["self_ms"] = round(max(0, elapsed_self - child["duration_ms"]), 3)
        trace.append({"row": row, "start_ms": round(offset - start, 3)})
    return {
        "key": group, "initial": initial, "operation": op, "state": state, "trace": trace,
        "basis": "one_event" if len(events) == 1 else "shared_monotonic" if aligned else "recorded_wall",
        "window_ms": round(end - start, 3),
        "requests": len(requests), "attempts": len(attempts),
        "same_request_replays": sum(row.get("save_path") == "existing_receipt" for row in requests),
        "metrics": {
            "request": initial["duration_ms"] if initial["name"] == "request" else None,
            "validation": validation_time(events),
            "publication": publish,
            "server_to_publication": publish_time,
        },
        "factors": {
            "contexts": completed[0].get("contexts_processed") if len(completed) == 1
                        else initial.get("contexts_found") if initial["context_count_complete"] else None,
            "sql_count": initial.get("sql_count") if initial["name"] == "request" else None,
            "interactive_checks": initial.get("interactive_checks"),
        },
        "issues": {key: value for key, value in problems.items() if value},
    }


def make_report(lines):
    events, quality = read_events(lines)
    runs = [summarize(group, rows) for group, rows in group_events(events).items()]
    runs.sort(key=lambda run: run["initial"]["wall_ms"], reverse=True)
    return {"quality": dict(quality), "runs": runs}


def log_lines(paths):
    if not paths:
        yield from sys.stdin
    for path in paths:
        with path.open(encoding="utf-8-sig", errors="replace") as stream:
            yield from stream


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="*", type=Path, help="Log files. With no files, read standard input.")
    parser.add_argument("-o", "--output", type=Path, default=Path("performance-dashboard.html"))
    args = parser.parse_args()
    report = make_report(log_lines(args.logs))
    # Guard the script delimiter even when a build label contains it.
    data = json.dumps(report, ensure_ascii=True, allow_nan=False).replace("<", "\\u003c")
    template = Path(__file__).with_name("performance_dashboard.html").read_text(encoding="utf-8")
    args.output.write_text(template.replace("/* CGS_PERFORMANCE_REPORT */{}", data, 1), encoding="utf-8")
    print(f"{args.output.resolve()} ({report['quality']['kept_events']} performance events)")


if __name__ == "__main__":
    main()
