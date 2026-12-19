"""Directed, sourced conversion between immutable authored denominations."""

from decimal import Decimal, DecimalException, Inexact, localcontext

from cgs.api import CgsError, resource_unavailable

from .models import WikiEntry, WikiUnitConversionRevision, WikiUnitDeclarationRevision
from .wiki import entry_for, reject
from .wiki_temporal import SharedPlacement, UpperBound, ZERO
from .wiki_temporal_ordered import compare_positions, event_position
from .wiki_temporal_reads import _rows, capture_temporal_position_graph, include_occurrence_steps


MAX_CONVERSION_REVISIONS = 64


def _stored_boundary(boundary):
    if boundary is None or boundary["kind"] != "event_step":
        return boundary
    # A worker which only understands occurrence arrivals must fail closed
    # on this format. A step is never stored as the enclosing arrival.
    return {"kind": "event_step", "anchor": {"event_id": boundary["event_id"], "step_id": boundary["step_id"]}}


def rate_boundary(boundary):
    if boundary is None or boundary["kind"] != "event_step":
        return boundary
    return {"kind": "event_step", **boundary["anchor"]}


def rate_interval(row):
    return {key: rate_boundary(row.effective[key]) for key in ("from", "until")}


def _point(boundary):
    return (ZERO, boundary["tick"]) if boundary["kind"] == "tick" else (boundary["event_id"], 0)


def _ordered_point(boundary):
    return ("@rate-tick:" + str(boundary["tick"]) if boundary["kind"] == "tick"
            else event_position(boundary["event_id"], boundary.get("step_id")))


def _before(left, right, *, inclusive, evidence=()):
    if "event_step" in (left["kind"], right["kind"]):
        return compare_positions(_ordered_point(left), _ordered_point(right), inclusive=inclusive, evidence=evidence)
    source, start = _point(left)
    target, end = _point(right)
    return UpperBound(source, target, int(inclusive) - 1 - start + end, evidence)


def _placement(wiki, visible_edit, positions):
    seeds = {position["event_id"] for position in positions if position["kind"] != "tick"}
    points, constraints, events, _, query = capture_temporal_position_graph(wiki, visible_edit, seeds, tick=0)
    ordered = [position for position in positions if position["kind"] == "event_step"]
    if ordered:
        include_occurrence_steps(wiki, visible_edit, points, constraints, events, query)
        if any(_ordered_point(position) not in points for position in ordered):
            raise resource_unavailable()
        for tick in {position["tick"] for position in positions if position["kind"] == "tick"}:
            point = _ordered_point({"kind": "tick", "tick": tick})
            points.add(point)
            constraints.extend((UpperBound(point, ZERO, tick), UpperBound(ZERO, point, -tick)))
    return SharedPlacement(points, constraints)


def save_unit_conversion(wiki, command):
    units = WikiUnitDeclarationRevision.objects.filter(declaration__entry__wiki=wiki, declaration__field="unit")
    from_unit = units.filter(pk=command["from_unit_id"]).first()
    to_unit = units.filter(pk=command["to_unit_id"]).first()
    if from_unit is None or to_unit is None:
        raise resource_unavailable()
    if from_unit.pk == to_unit.pk:
        reject("UNCHANGED_UNIT_CONVERSION", "Choose a different target denomination.")

    source = entry_for(wiki, command["source_id"], "source")
    context = sorted(command["context_ids"])
    if WikiEntry.objects.filter(wiki=wiki, pk__in=context).count() != len(context):
        raise resource_unavailable()

    start, end = command["from_time"], command.get("until_time")
    source_edit = wiki.edit_counter + 1
    graph = _placement(wiki, source_edit, [start, *([end] if end else [])])
    if end and graph.conjunction([_before(start, end, inclusive=False)]).state in ("refuted", "conflict"):
        reject("INVALID_UNIT_RATE_INTERVAL", "Choose a conversion end that can follow its start.")

    previous = None
    if command.get("supersedes"):
        previous = WikiUnitConversionRevision.objects.filter(pk=command["supersedes"], from_unit=from_unit,
            to_unit=to_unit, context=context).first()
        if previous is None:
            raise resource_unavailable()
        if WikiUnitConversionRevision.objects.filter(supersedes=previous).exists():
            raise CgsError(409, "STALE_UNIT_RATE", "Reopen the current conversion before correcting it.")

    row = WikiUnitConversionRevision.objects.create(
        from_unit=from_unit, to_unit=to_unit, source=source, source_edit=source_edit, context=context,
        effective={"from": _stored_boundary(start), "until": _stored_boundary(end)}, numerator=Decimal(command["numerator"]),
        denominator=Decimal(command["denominator"]), supersedes=previous,
        **({"conversion_id": previous.conversion_id} if previous else {}),
    )
    return row.pk, set()


def capture_conversion(wiki, visible_edit, from_unit_id, to_unit_id, context, position):
    """Capture rate evidence for an authorized author frame; replay is pure."""
    context = sorted(str(identity) for identity in context)
    scoped = WikiUnitConversionRevision.objects.filter(from_unit_id=from_unit_id, to_unit_id=to_unit_id,
        from_unit__declaration__entry__wiki=wiki, to_unit__declaration__entry__wiki=wiki,
        source__wiki=wiki, context=context, source_edit__lte=visible_edit)
    rows = _rows(scoped.exclude(successor__source_edit__lte=visible_edit).select_related("to_unit").order_by("id"),
        MAX_CONVERSION_REVISIONS, "unit conversion candidates")
    if not rows:
        return {"state": "missing"}
    intervals = [(row, rate_interval(row)) for row in rows]
    positions = [position, *(bound for _, interval in intervals for bound in interval.values() if bound is not None)]
    graph = _placement(wiki, visible_edit, positions)
    events = sorted({item["event_id"] for item in positions if item["kind"] != "tick"})
    proven, possible = [], []
    for row, interval in intervals:
        evidence = (str(row.pk), str(row.source_id))
        limits = [_before(interval["from"], position, inclusive=True, evidence=evidence)]
        if interval["until"]:
            limits.append(_before(position, interval["until"], inclusive=False, evidence=evidence))
        result = graph.conjunction(limits)
        if result.state == "conflict":
            return {"state": "conflict", "events": events, "evidence": list(result.evidence)}
        if result.state == "proven":
            proven.append((row, result.evidence))
        elif result.state != "refuted":
            possible.append(row)

    if len(proven) > 1:
        return {"state": "conflict", "events": events, "evidence": sorted({item for _, refs in proven for item in refs})}
    if possible:
        return {"state": "undetermined", "events": events}
    if not proven:
        return {"state": "outside", "events": events}
    row, refs = proven[0]
    return {"state": "value", "revision_id": str(row.pk), "conversion_id": str(row.conversion_id),
        "from_unit_id": str(row.from_unit_id), "to_unit_id": str(row.to_unit_id), "source_id": str(row.source_id),
        "to_label": row.to_unit.label,
        "numerator": format(row.numerator, "f"), "denominator": format(row.denominator, "f"),
        "context": context, "position": position, "events": events, "evidence": list(refs)}


def apply_captured_conversion(amount, capture):
    """Use the captured ratio even after a later correction to the rate."""
    if capture["state"] != "value":
        return None
    from .wiki_expressions import UnsupportedCalculation, signature

    try:
        with localcontext() as intermediate:
            intermediate.prec = 100
            intermediate.traps[Inexact] = True
            scaled = Decimal(amount) * Decimal(capture["numerator"])
            with localcontext() as result:
                result.prec = 50
                converted = scaled / Decimal(capture["denominator"])
        value = format(converted, "f")
        signature({"kind": "quantity", "unit": "scalar", "decimal": value})
        return value
    except (DecimalException, ValueError) as error:
        raise UnsupportedCalculation("The explicit conversion has no result in the exact quantity profile.") from error


def authorize_unit_operand(wiki, node):
    from .wiki_expressions import _conversion_context, authored_conversion_target

    if node["kind"] == "const" and node["value"]["kind"] == "quantity" and node["value"].get("unit_version"):
        target = node["value"]
    elif node["kind"] == "call" and node["operator"] == "O08" and "unit_version" in node["bindings"]:
        target = authored_conversion_target(node["bindings"])
        for ref in _conversion_context(node["bindings"].get("context")):
            entry_for(wiki, ref["id"], ref["kind"])
    else:
        return
    version = WikiUnitDeclarationRevision.objects.filter(pk=target["unit_version"], declaration__entry_id=target["unit"],
        declaration__entry__wiki=wiki, declaration__field="unit").values("label").first()
    if version is None or ("unit_label" in target and target["unit_label"] != version["label"]):
        raise resource_unavailable()
