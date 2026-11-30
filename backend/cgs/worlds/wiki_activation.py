"""Compile and preview the cost, relocation and timed status of an authored ability."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from django.db import transaction

from cgs.api import CgsError, resource_unavailable

from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiLearnedAbility, WikiWorld
from .wiki import EXACT_DECIMAL, at_tick, entry_for, reject, wiki_access
from .wiki_schema import ACTORS, MAX_CLOCK


class UnsupportedActivation(ValueError):
    pass


@dataclass(frozen=True)
class Activation:
    stage: str
    cost_clause: str
    move_clause: str
    status_clause: str
    resource: str
    cost: Decimal
    status: str
    duration: int


def _literal(node, kind):
    if node["kind"] != "const" or node["value"]["kind"] != kind:
        raise UnsupportedActivation("Choose typed operation inputs.")
    return node["value"]


def compile_activation(definition):
    try:
        expression = definition["expression"]
        cost, move, status = expression["args"]
        resource = _literal(cost["bindings"]["resource"], "ref")["ref"]
        amount = _literal(cost["bindings"]["amount"], "quantity")
        status_ref = _literal(status["bindings"]["status"], "ref")["ref"]
        duration = _literal(status["bindings"]["duration"], "quantity")
        if not EXACT_DECIMAL.fullmatch(amount["decimal"]):
            raise UnsupportedActivation("Use the supported Wiki precision for the cost.")
        cost_value = Decimal(amount["decimal"])
        ticks = Decimal(duration["decimal"])
        if (
            definition["roles"] == {"holder": "character", "destination": "place"}
            and definition.get("result_domain") == "proposed_effects"
            and not definition.get("stages") and expression["operator"] == "O23"
            and not expression["bindings"]
            and [node["operator"] for node in (cost, move, status)] == ["O16", "O21", "O22"]
            and all(node["kind"] == "call" and not node["args"] for node in (cost, move, status))
            and set(cost["bindings"]) == {"resource", "amount"}
            and move["bindings"] == {"destination": {"kind": "role", "name": "destination"}}
            and set(status["bindings"]) == {"status", "duration"}
            and resource["kind"] == "resource" and amount["unit"] == resource["id"]
            and status_ref["kind"] == "status_def" and duration["unit"] == "tick"
            and cost_value.is_finite() and cost_value >= 0
            and ticks.is_finite() and 1 <= ticks <= MAX_CLOCK and ticks == ticks.to_integral_value()
        ):
            return Activation(
                expression["clause"], cost["clause"], move["clause"], status["clause"],
                resource["id"], cost_value, status_ref["id"], int(ticks),
            )
    except (KeyError, TypeError, ValueError, InvalidOperation) as error:
        raise UnsupportedActivation("Use ordered cost, move and timed status operations.") from error
    raise UnsupportedActivation("Use ordered cost, move and timed status operations.")


def validate_activation(wiki, definition):
    try:
        activation = compile_activation(definition)
    except UnsupportedActivation as error:
        reject("UNSUPPORTED_ACTIVATION_EXPRESSION", str(error))
    entry_for(wiki, activation.resource, "resource")
    entry_for(wiki, activation.status, "status_def")


def quantity(value, unit):
    return {"kind": "quantity", "decimal": str(value) if isinstance(value, int) else format(value, "f"), "unit": unit}


def _ref(kind, pk):
    return {"kind": "ref", "ref": {"kind": kind, "id": str(pk)}}


def evaluate_activation(world_id, account_id, definition, holder_id, destination_id, tick, expected_edit):
    """Return the check result and ordered hypothetical effects from one read snapshot."""
    activation = compile_activation(definition)
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        edit = WikiWorld.objects.filter(pk=world_id).values_list("edit_counter", flat=True).first() or 0
        if edit != expected_edit:
            raise CgsError(409, "STALE_WIKI", "This Wiki changed before you previewed.", conflict_revision=edit)
        entries = WikiEntry.objects.filter(wiki_id=world_id)
        holder = entries.filter(pk=holder_id, kind__in=ACTORS).first()
        if holder is None:
            raise resource_unavailable()
        for pk, kind in (
            (definition["entry"], "ability"), (destination_id, "place"),
            (activation.resource, "resource"), (activation.status, "status_def"),
        ):
            if not entries.filter(pk=pk, kind=kind).exists():
                raise resource_unavailable()
        grant = WikiLearnedAbility.objects.filter(
            character=holder, ability_id=definition["entry"], learned_at__lte=tick,
        ).first()
        check = grant.evaluations.order_by("-source_edit").first() if grant else None
        if grant and grant.ended_at is not None and tick >= grant.ended_at:
            return False, "ACCESS_ENDED", activation.stage, []
        if grant is None or (check and check.status == "failed"):
            return False, "GRANT_REQUIRED", activation.stage, []
        if check and check.status == "unresolved":
            return None, "GRANT_UNRESOLVED", activation.stage, []
        from .wiki_retention import retention_at
        retention = retention_at(grant, tick)
        if retention and retention.status == "failed":
            return False, "RETENTION_REQUIREMENT_FAILED", activation.stage, []
        if retention and retention.status == "unresolved":
            return None, "RETENTION_UNRESOLVED", activation.stage, []
        facts = at_tick(WikiAssertion.objects.filter(entry=holder), tick)
        balances = {Decimal(value) for value in facts.filter(
            field="resource_amount", qualifier_id=activation.resource,
        ).values_list("value", flat=True)}
        if len(balances) != 1:
            return None, "BALANCE_UNRESOLVED", activation.cost_clause, []
        before, = balances
        if before < activation.cost:
            return False, "INSUFFICIENT_RESOURCE", activation.cost_clause, []
        origins = set(facts.filter(field="located_in").values_list("value", flat=True))
        if len(origins) != 1:
            return None, "ORIGIN_UNRESOLVED", activation.move_clause, []
        origin, = origins
        if tick + activation.duration > MAX_CLOCK:
            return False, "STATUS_END_OUT_OF_RANGE", activation.status_clause, []

        subject = _ref("character", holder.pk)
        effects = [
            ("O18", activation.cost_clause, {
                "holder": subject, "resource": _ref("resource", activation.resource),
                "before": quantity(before, activation.resource),
                "delta": quantity(-activation.cost, activation.resource),
                "after": quantity(before - activation.cost, activation.resource),
            }),
            ("O21", activation.move_clause, {
                "subject": subject, "origin": _ref("place", origin), "destination": _ref("place", destination_id),
            }),
            ("O22", activation.status_clause, {
                "subject": subject, "status": _ref("status_def", activation.status),
                "start": quantity(tick, "tick"), "end": quantity(tick + activation.duration, "tick"),
            }),
        ]
        return True, "ACTIVATION_READY", activation.stage, [
            {"operator": operator, "source_clause": clause, "stage": activation.stage, "arguments": arguments}
            for operator, clause, arguments in effects
        ]
