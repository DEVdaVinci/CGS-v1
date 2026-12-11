"""Exact-frame canonical read classification; never an actor evidence source."""
from decimal import Decimal

from django.db.models import Q

from .models import WikiAssertion
from .wiki import at_tick
from .wiki_records import effective_values
from .wiki_schema import FIELDS


FIXED_EXPRESSION_PROFILE = "cgs.canonical-fixed-expression.v1"


class NeedsJointFixedRead(Exception):
    """Discard the numeric evaluation prefix and capture the complete expression."""


class NeedsJointFrameRead(Exception):
    """Discard the numeric proposal prefix and evaluate its complete frame."""


def world_has_history(wiki):
    return WikiAssertion.objects.filter(entry__wiki=wiki).filter(
        Q(from_tick__isnull=True) | Q(event_boundaries__isnull=False) | Q(applied_end__isnull=False)).exists()


def slot_has_history(wiki, entry, field, qualifier=None, *, tick=None):
    """Inspect potential ancestry, including inactive/unknown parent positions.

    A numeric fast path is safe only when neither its value nor an applicable
    default address can depend on an occurrence-backed boundary.
    """
    from .wiki_analysis_indexes import Dependencies, INHERITANCE
    direct = WikiAssertion.objects.filter(entry=entry, field=field, qualifier_id=qualifier)
    if direct.filter(Q(from_tick__isnull=True) | Q(event_boundaries__isnull=False) | Q(applied_end__isnull=False)).exists():
        return True
    # A known numeric own scalar masks defaults at this exact query. Unrelated
    # parent history must not expand its inventory or reduce its capacity.
    if tick is not None and not FIELDS[field].many and len(list(at_tick(direct, tick).values_list("value", flat=True).distinct()[:2])) == 1:
        return False
    subjects = {str(entry.pk)}
    fields = Q(field=field, qualifier_id=qualifier)
    if FIELDS[field].inherited:
        potential = Dependencies(wiki)
        subjects = potential.sources(entry)
        if potential.fallback_reason:
            return True
        fields |= Q(field__in=INHERITANCE)
    return WikiAssertion.objects.filter(entry__wiki=wiki, entry_id__in=subjects).filter(fields).filter(
        Q(from_tick__isnull=True) | Q(event_boundaries__isnull=False) | Q(applied_end__isnull=False)).exists()


def capture_numeric_read(entry, ref, field, qualifier, tick):
    """Retain the existing complete exact-time search on an unaffected path."""
    from .wiki_operational_rules import field_type
    from .wiki_unit_declarations import authored_unit_field, measurement_atom, resource_unit_is_intrinsic

    authored = authored_unit_field(field)
    all_values = effective_values(entry, at_tick(WikiAssertion.objects.filter(entry=entry), tick), tick, evidence_field=field)
    values = [row for row in all_values if row["field"] == field and row.get("qualifier_id") == (qualifier["id"] if qualifier else None)]
    unresolved_parent = FIELDS[field].inherited and any(row["field"] in ("character_class", "species", "inherits_from")
        and row["state"] == "conflict" for row in all_values)
    ids = {identity for value in values for identity in value.get("assertion_ids", [])}
    evidence = [{"id": str(fact.pk), "kind": "assertion", "entry_id": str(fact.entry_id), "value": fact.value,
        "from_tick": fact.from_tick, "until_tick": fact.until_tick, "source": fact.source,
        "citation_id": str(fact.citation_id) if fact.citation_id else None,
        **({"unit_version": str(fact.unit_version_id) if fact.unit_version_id else None,
            "unit_is_intrinsic": fact.unit_is_intrinsic, "unit_label": fact.recorded_unit} if authored else {})}
        for fact in WikiAssertion.objects.filter(pk__in=ids).order_by("pk")]
    kind, unit = (("quantity", qualifier["id"]) if authored else
        field_type(ref["kind"], field, ("ref", qualifier["kind"]) if qualifier else None,
                   FIELDS[field].many or len(FIELDS[field].target_kinds) > 1))
    atoms = []
    by_id = {row["id"]: row for row in evidence}
    legacy_intrinsic = authored and resource_unit_is_intrinsic(field, qualifier["id"])
    for value in values:
        # W1 emits a scalar "unknown" placeholder when the scoped search
        # found no value. O07 must still be able to consult its own coverage
        # operand; that placeholder is not a potentially matching producer.
        if value["state"] == "unknown" and not value.get("assertion_ids") and not unresolved_parent:
            continue
        if value["state"] != "value":
            atom = {"kind": "unknown", "reason": "The selected canonical field is conflicting or unresolved."}
        elif authored:
            atom = measurement_atom(format(Decimal(value["value"]), "f"), unit,
                [by_id[identity] for identity in value.get("assertion_ids", [])], legacy_intrinsic=legacy_intrinsic)
        elif kind == "quantity":
            atom = {"kind": kind, "decimal": format(Decimal(value["value"]), "f"), "unit": unit}
        elif kind == "ref":
            atom = {"kind": kind, "ref": {"id": value["value"], "kind": unit}}
        else:
            atom = {"kind": kind, "value": value["value"]}
        if atom not in atoms:
            atoms.append(atom)
    if not atoms and unresolved_parent:
        atoms.append({"kind": "unknown", "reason": "The applicable canonical inheritance path is unresolved."})
    dependency = {"subject": ref, "field": field, "qualifier": qualifier, "tick": tick,
        "evidence": sorted(ids), "empty": not atoms}
    return atoms, evidence, dependency
