"""Authored modifier applications, separate from native point measurements."""

from django.conf import settings
from django.db.models import Exists, OuterRef

from cgs.api import CgsError, resource_unavailable

from .models import WikiModifierSupport, WikiPropertyModifier
from .wiki import at_tick, check_interval, entry_for, reject
from .wiki_expressions import InvalidExpression, signature
from .wiki_property_policies import property_policy
from .wiki_rule_wire import rule_validator
from .wiki_temporal import TemporalProfileExceeded


MAX_ACTIVE_MODIFIERS = 64


def record_property_modifier(wiki, command):
    if not settings.WIKI_PROPERTY_POLICY_WRITES:
        raise CgsError(503, "PROPERTY_POLICY_AUTHORING_UNAVAILABLE", "Property policies require their compatible deployment.")
    from .wiki_responses import kinds, property_definition, unit

    subject = entry_for(wiki, command["subject_id"])
    prop = entry_for(wiki, command["property_id"], "property")
    source = entry_for(wiki, command["source_id"], "source")
    try:
        declaration = property_definition(wiki.pk, prop.pk, command["from_tick"])
        if property_policy(declaration.definition).modifiers != "ordered_v1" or subject.kind not in kinds(declaration.definition):
            raise InvalidExpression("Choose a compatible subject and an authored ordered modifier policy.")
        operand = command["operand"]
        required = "scalar" if command["operation"] == "multiply" else unit(declaration.definition)
        if not rule_validator("Value").is_valid(operand) or signature(operand) != ("quantity", required):
            raise InvalidExpression("Use a typed operand in the modifier's declared unit.")
    except InvalidExpression as error:
        reject("INVALID_PROPERTY_MODIFIER", str(error))
    check_interval(command["from_tick"], command["until_tick"])
    support = command.get("support")
    if support:
        if not getattr(settings, "WIKI_MODIFIER_SUPPORT_WRITES", False):
            raise CgsError(503, "MODIFIER_SUPPORT_UNAVAILABLE", "Conditional support needs a compatible runtime.")
        from .wiki_schema import FIELDS
        if bool(support.get("item")) != bool(support.get("relationship")) or not (support.get("item") or support.get("status")):
            reject("INVALID_MODIFIER_SUPPORT", "Choose an item and its relationship, a required status, or both.")
        if support.get("item"):
            item = entry_for(wiki, support["item"], "item")
            if item.pk == subject.pk or subject.kind not in FIELDS[support["relationship"]].target_kinds:
                reject("INVALID_MODIFIER_SUPPORT", "Choose a different item and a compatible recipient.")
        if support.get("status"):
            entry_for(wiki, support["status"], "status_def")
    previous = None
    if command.get("supersedes"):
        previous = WikiPropertyModifier.objects.filter(pk=command["supersedes"], subject=subject, property=prop).first()
        if previous is None:
            raise resource_unavailable()
        if WikiPropertyModifier.objects.filter(supersedes=previous).exists():
            raise CgsError(409, "STALE_PROPERTY_MODIFIER", "Reopen the current modifier before correcting it.")
    row = WikiPropertyModifier.objects.create(subject=subject, property=prop, definition_revision=declaration,
        source_edit=wiki.edit_counter + 1, operation=command["operation"], operand=operand,
        position=command["position"], from_tick=command["from_tick"], until_tick=command["until_tick"], source=source,
        author_only=command["author_only"] or (previous is not None and previous.author_only), supersedes=previous)
    if support:
        WikiModifierSupport.objects.create(modifier=row, item_id=support.get("item"), status_id=support.get("status"),
            relationship=support.get("relationship", ""), combination=support["combination"])
    return row.pk, set()


def describe_modifier(row):
    result = {"id": str(row.pk), "kind": "property_modifier", "property_id": str(row.property_id),
        "operation": row.operation, "operand": row.operand, "position": row.position,
        "definition_revision": str(row.definition_revision_id), "source_id": str(row.source_id),
        "source_name": row.source.name, "from_tick": row.from_tick, "until_tick": row.until_tick}
    support = getattr(row, "support", None)
    if support:
        result["support"] = {"combination": support.combination}
        if support.item_id:
            result["support"].update(item=str(support.item_id), relationship=support.relationship)
        if support.status_id:
            result["support"]["status"] = str(support.status_id)
    return result


def active_property_modifiers(subject, property_id, tick):
    successor = WikiPropertyModifier.objects.filter(supersedes_id=OuterRef("pk"))
    rows = list(at_tick(WikiPropertyModifier.objects.filter(subject=subject, property_id=property_id)
        .annotate(replaced=Exists(successor)).filter(replaced=False), tick)
        .select_related("source", "support").order_by("position", "pk")[:MAX_ACTIVE_MODIFIERS + 1])
    if len(rows) > MAX_ACTIVE_MODIFIERS:
        raise TemporalProfileExceeded("active property modifiers")
    return [describe_modifier(row) for row in rows]
