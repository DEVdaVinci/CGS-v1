import unicodedata

from django.core import signing
from django.db.models import Exists, OuterRef, Q, TextField as SqlText
from django.db.models.functions import Cast
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from cgs.api import CgsView, StrictSerializer, TextField, parse_id

from . import services
from .search_text import normalized_query, searchable_text


# These characters are letter or symbol category fillers but do not display a visible name by themselves.
BLANK_NAME_BASES = frozenset("\u115f\u1160\u2800\u3164\uffa0")


class WorldInput(StrictSerializer):
    name = TextField(max_length=100)

    def validate_name(self, value):
        name = unicodedata.normalize("NFC", value)
        if len(name) > 100:
            raise ValidationError("Ensure the normalized name has at most 100 characters.")
        if not any(character not in BLANK_NAME_BASES and unicodedata.category(character)[0] in "LNPS" for character in name):
            raise ValidationError("Enter a world name with at least one visible character.")
        return name


class RenameWorldInput(WorldInput):
    expected_title_revision = serializers.IntegerField(min_value=0, max_value=9_007_199_254_740_991)


class WorldListFilters(serializers.Serializer):
    limit = serializers.IntegerField(min_value=1, max_value=100, default=25)
    cursor = TextField(max_length=1000, required=False)
    q = TextField(max_length=100, required=False)


CURSOR_SALT = "cgs.worlds.list"


def cursor_after(token, scope):
    try:
        payload = signing.loads(token, salt=CURSOR_SALT)
    except signing.BadSignature as exc:
        raise ValidationError({"cursor": "Invalid world cursor."}) from exc
    if not isinstance(payload, dict) or payload.get("scope") != scope:
        raise ValidationError({"cursor": "Invalid world cursor."})
    return parse_id(payload.get("after"), "cursor")


class WorldListView(CgsView):
    def get(self, request):
        filters = WorldListFilters(data=request.query_params.dict())
        filters.is_valid(raise_exception=True)
        limit = filters.validated_data["limit"]
        query = normalized_query(filters.validated_data["q"]) if "q" in filters.validated_data else None
        scope = {"account": str(request.user.pk), "q": query}

        memberships = services.visible_worlds(request.user.pk)
        if query:
            memberships = memberships.alias(search_title=searchable_text("world__title"), search_identity=Cast("world_id", SqlText()))
            memberships = memberships.filter(Q(search_title__icontains=query) | Q(search_identity__startswith=query))
        duplicate_titles = services.visible_worlds(request.user.pk).exclude(world_id=OuterRef("world_id")).alias(
            title_key=searchable_text("world__title")).filter(title_key=searchable_text(OuterRef("world__title")))
        memberships = memberships.annotate(title_collision=Exists(duplicate_titles))
        if cursor := filters.validated_data.get("cursor"):
            memberships = memberships.filter(world_id__gt=cursor_after(cursor, scope))

        page = list(memberships.order_by("world_id")[: limit + 1])
        next_cursor = None
        if len(page) > limit:
            page.pop()
            next_cursor = signing.dumps(
                {"scope": scope, "after": str(page[-1].world_id)}, salt=CURSOR_SALT, compress=True,
            )
        return Response({"items": [{**services.summarize_world(item), **({"title_collision": True} if item.title_collision else {})} for item in page],
            "next_cursor": next_cursor})

    def post(self, request):
        request_key = parse_id(request.headers.get("Idempotency-Key"), "Idempotency-Key")
        form = WorldInput(data=request.data)
        form.is_valid(raise_exception=True)
        status, result = services.create_world(request.user.pk, request_key, form.validated_data["name"])
        return Response(result, status=status)


class WorldDetailView(CgsView):
    def get(self, request, world_id):
        membership = services.get_membership(request.user.pk, parse_id(world_id, "world_id"))
        return Response(services.summarize_world(membership))

    def patch(self, request, world_id):
        world_id = parse_id(world_id, "world_id")
        request_key = parse_id(request.headers.get("Idempotency-Key"), "Idempotency-Key")
        form = RenameWorldInput(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(services.rename_world(request.user.pk, world_id, request_key, **form.validated_data))
