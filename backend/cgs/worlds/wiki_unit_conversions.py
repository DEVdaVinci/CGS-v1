"""Directed, sourced conversion between immutable authored denominations."""

from decimal import Decimal, DecimalException, Inexact, localcontext

from cgs.api import CgsError, resource_unavailable

from .models import WikiEntry, WikiUnitConversionRevision, WikiUnitDeclarationRevision
from .wiki import entry_for, reject
from .wiki_temporal import SharedPlacement, UpperBound, ZERO
from .wiki_temporal_reads import _rows, capture_temporal_position_graph


MAX_CONVERSION_REVISIONS = 64


def _point(bound):
    return (ZERO, bound["tick"]) if bound["kind"] == "tick" else (bound["event_id"], 0)


def _before(left, right, *, inclusive, evidence=()):
    source, start = _point(left)
    target, end = _point(right)
    return UpperBound(source, target, int(inclusive) - 1 - start + end, evidence)


def _placement(wiki, visible_edit, positions):
    seeds = {position["event_id"] for position in positions if position["kind"] == "event"}
    points, constraints, _, _, _ = capture_temporal_position_graph(wiki, visible_edit, seeds, tick=0)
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
        effective={"from": start, "until": end}, numerator=Decimal(command["numerator"]),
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
    positions = [position]
    for row in rows:
        positions.append(row.effective["from"])
        if row.effective["until"]:
            positions.append(row.effective["until"])
    graph = _placement(wiki, visible_edit, positions)
    events = sorted({item["event_id"] for item in positions if item["kind"] == "event"})
    proven, possible = [], []
    for row in rows:
        evidence = (str(row.pk), str(row.source_id))
        limits = [_before(row.effective["from"], position, inclusive=True, evidence=evidence)]
        if row.effective["until"]:
            limits.append(_before(position, row.effective["until"], inclusive=False, evidence=evidence))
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
