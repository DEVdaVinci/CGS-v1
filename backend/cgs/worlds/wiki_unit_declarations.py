"""Immutable declaration pins for authored measurements."""

from .models import WikiAssertion, WikiUnitDeclarationRevision
from .wiki_schema import FIELDS, MEASURED_FIELDS


def resource_unit_is_intrinsic(field, qualifier_id):
    return (qualifier_id is not None and field in MEASURED_FIELDS and FIELDS[field].qualifier_kind == "resource"
        and not WikiAssertion.objects.filter(entry_id=qualifier_id, field="unit").exists())


def measurement_unit(field, qualifier_id, tick, *, occurrence_id=None, step_id=None):
    from .wiki import unit_at

    label, declaration_id = unit_at(field, qualifier_id, tick, occurrence_id=occurrence_id, step_id=step_id)
    if declaration_id is None:
        return None, None, None, resource_unit_is_intrinsic(field, qualifier_id)
    revision = WikiUnitDeclarationRevision.objects.filter(declaration_id=declaration_id).order_by(
        "-revision").values("id", "label").first()
    # A live label can still be shown for a legacy or unrecoverable binding,
    # but arithmetic must never manufacture the missing revision.
    version_id = revision["id"] if revision and revision["label"] == label else None
    return label, declaration_id, version_id, False


def public_unit_declaration(record):
    return (record.unit_source_id is not None and not record.unit_source.author_only and
            (record.unit_version_id is None or not record.unit_version.author_only))


def authored_unit_field(field):
    from .wiki_operational_rules import FIXED_UNITS

    if field not in MEASURED_FIELDS or field in FIXED_UNITS:
        return False
    descriptor = FIELDS[field]
    return descriptor.value_kind in ("decimal", "integer") and descriptor.qualifier_kind in ("resource", "trait")


def unit_slot_type(node, subject_kind, qualifier, link=False):
    from .wiki_expressions import InvalidExpression
    from .wiki_operational_rules import entry_kinds, field_type

    field = node["bindings"]["field"]["value"]["value"]
    if not authored_unit_field(field):
        return field_type(subject_kind, field, qualifier, link)
    descriptor = FIELDS[field]
    source = node["bindings"].get("qualifier", {})
    if (link or not set(entry_kinds(subject_kind)) <= set(descriptor.kinds) or qualifier != ("ref", descriptor.qualifier_kind)
        or source.get("kind") != "const" or source["value"].get("kind") != "ref"):
        raise InvalidExpression("Choose a measured field with its pinned Resource or Trait qualifier.")
    return "quantity", source["value"]["ref"]["id"]


def measurement_atom(amount, unit, records, *, legacy_intrinsic=False):
    from .wiki_expressions import UNRESOLVED_UNIT

    if not records:
        return UNRESOLVED_UNIT
    versions = {record.get("unit_version") for record in records}
    if len(versions) != 1:
        return UNRESOLVED_UNIT
    version = next(iter(versions))
    if version is not None:
        labels = {record.get("unit_label") for record in records}
        label = labels.pop() if len(labels) == 1 else None
        return {"kind": "quantity", "decimal": amount, "unit": unit, "unit_version": version,
            **({"unit_label": label} if label else {})}
    if all(record.get("unit_is_intrinsic") or legacy_intrinsic for record in records):
        return {"kind": "quantity", "decimal": amount, "unit": unit}
    return UNRESOLVED_UNIT
