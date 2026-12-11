"""Author-owned measurement and conversion history."""

from django.db import transaction
from django.db.models import Q
from rest_framework import serializers
from rest_framework.response import Response

from cgs.api import CgsError, CgsView, parse_id, resource_unavailable

from .drafts import _scoped_read
from .models import WikiEntry, WikiEvent, WikiEventStep, WikiUnitConversionRevision, WikiUnitDeclarationRevision, WikiWorld
from .wiki import wiki_access
from .wiki_read_contract import require_compatible_reader
from .wiki_schema import ExactClock, StrictSerializer, WikiHistoryPageQuery, WikiRef
from .wiki_unit_conversions import rate_interval
from .wiki_ordered_rate_knowledge import actor_ordered_rate, preview_ordered_rate_lesson


PAGE_SIZE = 20


class UnitHistoryQuery(WikiHistoryPageQuery):
    rates_after = WikiRef(required=False)
    ordered_rates = serializers.BooleanField(default=False)


def _page(rows, cursor, focus=None):
    if focus:
        row = rows.filter(pk=focus).first()
        if row is None:
            raise resource_unavailable()
        return [row], None
    if cursor:
        position = rows.filter(pk=cursor).values("id", "created_at").first()
        if position is None:
            raise resource_unavailable()
        rows = rows.filter(Q(created_at__lt=position["created_at"]) |
            Q(created_at=position["created_at"], id__gt=position["id"]))
    records = list(rows.order_by("-created_at", "id")[:PAGE_SIZE + 1])
    return records[:PAGE_SIZE], str(records[PAGE_SIZE - 1].pk) if len(records) > PAGE_SIZE else None


def _unit(row):
    return {"id": str(row.pk), "declaration_id": str(row.declaration_id), "revision": row.revision,
        "label": row.label, "source_edit": row.source_edit, **row.snapshot, "author_only": row.author_only}


def _rate(row, interval, base_edit, protected_entries):
    successor = getattr(row, "successor", None)
    return {"id": str(row.pk), "conversion_id": str(row.conversion_id), "from_unit": _unit(row.from_unit),
        "to_unit": _unit(row.to_unit), "to_entry_id": str(row.to_unit.declaration.entry_id),
        "source_id": str(row.source_id), "source_name": row.source.name, "source_edit": row.source_edit,
        "effective": interval, "context_ids": row.context, "numerator": format(row.numerator, "f"),
        "denominator": format(row.denominator, "f"), "replaced": bool(successor and successor.source_edit <= base_edit),
        "requires_author_only": row.from_unit.author_only or row.to_unit.author_only or row.source.author_only
            or bool(protected_entries.intersection((str(row.from_unit.declaration.entry_id),
                str(row.to_unit.declaration.entry_id), *row.context)))}


class WikiUnitHistoryView(CgsView):
    def get(self, request, world_id, entry_id):
        world_id, entry_id = parse_id(world_id, "world_id"), parse_id(entry_id, "entry_id")
        query = UnitHistoryQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        args = query.validated_data
        with transaction.atomic():
            _scoped_read()
            wiki_access(world_id, request.user.pk)
            require_compatible_reader(request)
            wiki = WikiWorld.objects.filter(pk=world_id).first()
            entry = WikiEntry.objects.filter(wiki=wiki, pk=entry_id, kind__in=("resource", "trait")).first() if wiki else None
            if entry is None:
                raise resource_unavailable()
            base_edit = args["base_edit"]
            if base_edit > wiki.edit_counter:
                raise CgsError(409, "FUTURE_HISTORY_SOURCE", "Choose a recorded Wiki revision.")
            units, next_unit = _page(WikiUnitDeclarationRevision.objects.filter(declaration__entry=entry,
                declaration__field="unit").filter(Q(source_edit__isnull=True) | Q(source_edit__lte=base_edit)),
                args.get("after"), args.get("focus"))
            rates, next_rate = _page(WikiUnitConversionRevision.objects.filter(
                from_unit__declaration__entry=entry, to_unit__declaration__entry__wiki=wiki, source__wiki=wiki,
                source_edit__lte=base_edit).select_related("from_unit__declaration", "to_unit__declaration", "source", "successor"),
                args.get("rates_after"))
            rate_refs = {identity for row in rates for identity in (row.from_unit.declaration.entry_id,
                row.to_unit.declaration.entry_id, *row.context)}
            protected = {str(identity) for identity in WikiEntry.objects.filter(wiki=wiki, pk__in=rate_refs,
                author_only=True).values_list("pk", flat=True)}
            intervals = [(row, rate_interval(row)) for row in rates]
            rate_boundaries = [boundary for _, interval in intervals for boundary in interval.values() if boundary is not None]
            step_ids = {boundary["step_id"] for boundary in rate_boundaries if boundary["kind"] == "event_step"}
            event_ids = {boundary["event_id"] for boundary in rate_boundaries if boundary["kind"] != "tick"}
            if step_ids and not args["ordered_rates"]:
                raise CgsError(426, "COMPATIBLE_READER_REQUIRED", "Reopen unit history in a client that shows named positions.")
            steps = {str(identity): name for identity, name in WikiEventStep.objects.filter(
                event__wiki=wiki, pk__in=step_ids, source_edit__lte=base_edit).values_list("pk", "name")}
            events = {str(identity): name for identity, name in WikiEvent.objects.filter(
                wiki=wiki, pk__in=event_ids).values_list("pk", "name")}
            if step_ids != steps.keys() or event_ids != events.keys():
                raise resource_unavailable()
            return Response({"kind": "unit_history", "version": 1, "base_edit": base_edit,
                "units": [_unit(row) for row in units], "rates": [_rate(row, interval, base_edit, protected) for row, interval in intervals],
                **({"rate_steps": steps} if steps else {}), **({"rate_events": events} if events else {}),
                "next_unit": next_unit, "next_rate": next_rate})



class OrderedRateReviewInput(StrictSerializer):
    source_id = WikiRef()
    unit_position_lesson_id = WikiRef()
    learned_at = ExactClock()
    author_only = serializers.BooleanField(default=False)
    expected_edit = ExactClock()


class ActorOrderedRateInput(StrictSerializer):
    rate_lesson_id = WikiRef()
    position_lesson_id = WikiRef()
    learned_by = ExactClock()
    amount = serializers.RegexField(r"^-?(?:0|[1-9][0-9]{0,49})(?:[.][0-9]{1,50})?$", max_length=102)


class WikiOrderedRateReviewView(CgsView):
    def post(self, request, world_id, entry_id):
        require_compatible_reader(request)
        body = OrderedRateReviewInput(data=request.data)
        body.is_valid(raise_exception=True)
        return Response(preview_ordered_rate_lesson(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(entry_id, "entry_id"), body.validated_data))


class WikiActorOrderedRateView(CgsView):
    def post(self, request, world_id, entry_id):
        require_compatible_reader(request)
        body = ActorOrderedRateInput(data=request.data)
        body.is_valid(raise_exception=True)
        return Response(actor_ordered_rate(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(entry_id, "entry_id"), body.validated_data))
