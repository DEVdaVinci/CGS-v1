"""Shared start/preview policy. Preview projects only the metadata needed to choose work."""
from django.db.models import Case, Count, F, Value, When

from cgs.worlds.services import digest_json
from .models import AuthoringDecision, AuthoringRegion, AuthoringRun


MAPPING_EXPERIMENTS = ("optimization_profile", "scoped_resynthesis_contract", "endpoint_narrow_context",
                       "support_aware_batching", "materialize_feedback_questions", "support_augmentation_tuples",
                       "structural_reconciliation_precheck", "seeded_parallel_mapping", "seeded_mapping_protocol", "source_affinity_mapping",
                       "compact_feedback_responses")


def mapping_experiments_match(run, report):
    return all(getattr(run, "pinned_" + field) == report.get(field) for field in MAPPING_EXPERIMENTS)


def completed_candidates(session, selected, *, compare_context):
    # Keep reports, evidence and proposal payloads out of this query.
    rows = session.runs.filter(state="complete").exclude(report__has_key="provisional_checkpoint_review").annotate(
        transport=F("report__synthesis_transport"), basis=F("report__read_basis"),
        contract=F("report__synthesis_contract"), direct_strategy=F("report__direct_draft_pipeline__version"),
        **{"pinned_" + field: F("report__" + field) for field in MAPPING_EXPERIMENTS},
    ).defer("report", "authority").order_by("-created_at", "-id")
    if not compare_context:
        rows = rows.defer("context")
    return [row for row in rows if set(row.source_ids) <= selected]


def select_base(candidates, model, method, context, report):
    for run in candidates:
        if (run.direct_strategy is not None or run.model != model or run.method != method or run.contract != report["synthesis_contract"]
                or run.basis != report["read_basis"] or run.context != context
                or (run.transport or "standard") != report.get("synthesis_transport", "standard")
                or not mapping_experiments_match(run, report)):
            continue
        # Check the final region only. Do not transfer the checkpoint itself,
        # or fall back to an earlier one if the final region has none.
        final = run.regions.filter(
            stage__in=["synthesize", "reconcile"], completed_at__isnull=False,
        ).annotate(has_checkpoint=Case(
            When(result__candidate_checkpoint__isnull=True, then=Value(False)),
            When(result__candidate_checkpoint__in=[{}, [], False, "", 0], then=Value(False)),
            When(result__candidate_checkpoint=None, then=Value(False)),
            default=Value(True),
        )).order_by("-ordinal").values_list("ordinal", "has_checkpoint").first()
        if final and final[1]:
            return {"run_id": str(run.pk), "ordinal": final[0]}


def select_readings(session, sources, model, method, context, basis, base):
    from .analysis import compact_source_read_basis, expanded_source_read_basis, legacy_source_read_basis
    from .contracts import region_spans

    spans = {(source.pk, start, end) for source in sources for start, end in region_spans(source.text)}
    selected = {str(source.pk) for source in sources}
    preferred = base and base["run_id"]
    # Source-only extraction and audit are independent of project context.
    compatible_bases = (basis,) if basis in (compact_source_read_basis(), compact_source_read_basis(2)) else (basis, expanded_source_read_basis(), legacy_source_read_basis())
    rows = AuthoringRegion.objects.filter(
        run__session=session, run__model=model, run__method=method,
        run__report__read_basis__in=compatible_bases,
        source_id__in=[source.pk for source in sources], stage__in=["extract", "audit", "recheck"],
        completed_at__isnull=False, result__coverage__in=("checked", "partial"),
    ).exclude(run__report__has_key="direct_draft_pipeline").exclude(
        run__report__has_key="provisional_checkpoint_review").order_by("-completed_at", "id").values(
        "id", "run_id", "source_id", "start", "end", "stage", "ordinal")
    rows = list(rows)
    # Reread challenges can rely on other sources and previously selected context.
    rereads = {row["run_id"] for row in rows if row["stage"] == "recheck"}
    compatible = set()
    for run in AuthoringRun.objects.filter(pk__in=rereads, state="complete").only("source_ids", "context"):
        if set(run.source_ids) <= selected and (run.context == context or not any(
                run.context.get(key) for key in ("records", "wiki_catalog", "rejected", "browsing_context"))):
            compatible.add(run.pk)
    # Prefer the checkpoint's original order, then fill gaps newest first.
    if preferred:
        rows.sort(key=lambda row: row["ordinal"] if str(row["run_id"]) == preferred else float("inf"))
    reusable = {}
    for row in rows:
        span = (row["source_id"], row["start"], row["end"])
        if span not in spans or (row["stage"] == "recheck" and row["run_id"] not in compatible):
            continue
        key = (*span, row["stage"])
        # Multiple independent challenges of one window can belong to the same checkpoint.
        if key not in reusable or (row["stage"] == "recheck" and str(row["run_id"]) == preferred):
            reusable.setdefault(key, []).append(row["id"])
    return reusable, len(spans)


def preflight_summary(session, sources, model, method, context, report, candidates, base, readings, windows):
    selected = {str(source.pk) for source in sources}
    exact = [run for run in candidates if set(run.source_ids) == selected]
    # Supporting proposals also have a decision, even at review revision zero.
    ids = [run.pk for run in exact]
    if base:
        ids.append(base["run_id"])
    decisions = dict(AuthoringDecision.objects.filter(proposal__run_id__in=ids).values(
        "proposal__run_id").annotate(total=Count("id")).values_list("proposal__run_id", "total"))
    reviews = []
    for run in exact:
        differences = []
        if model:
            if run.model != model:
                differences.append("model")
            if run.method != method:
                differences.append("method")
            if (run.transport or "standard") != report.get("synthesis_transport", "standard"):
                differences.append("transport")
            if not mapping_experiments_match(run, report):
                differences.append("mapping optimizations")
            if run.context != context:
                differences.append("context")
            if run.basis != report["read_basis"] or run.contract != report["synthesis_contract"]:
                differences.append("interpretation version")
            if run.direct_strategy is not None:
                differences.append("interpretation strategy")
        reviews.append({"id": str(run.pk), "created_at": run.created_at.isoformat(),
                        "model": run.model, "method": run.method, "transport": run.transport or "standard",
                        "differences": differences, "reviewed": run.pk in decisions})
    result = {"reviews": reviews}
    if not model:
        return result
    result.update(windows=windows, eligible={stage: sum(len(ids) for key, ids in readings.items() if key[-1] == stage)
                  for stage in ("extract", "audit", "recheck")}, base=base,
                  base_reviewed=bool(base and base["run_id"] in {str(pk) for pk in decisions}))
    if method == "direct_draft":
        result["direct_plan"] = {"windows": windows, "source_operations": 3 * windows, "initial_global_checks": 1}
        if report.get("synthesis_transport") == "packed":
            result["direct_plan"]["protocol"] = "compact"
    # Reject changes between display and submission, including a new review decision
    # that leaves the number of eligible regions unchanged.
    result["token"] = digest_json([str(session.pk), sorted(selected), model, method, context, report,
                                   result, sorted((str(pk), count) for pk, count in decisions.items()),
                                   sorted(pk for group in readings.values() for pk in group)])
    return result
