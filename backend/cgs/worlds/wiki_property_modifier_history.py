"""Current and source-pinned history reads for a subject's property modifiers."""

from django.conf import settings
from django.db import transaction
from rest_framework.response import Response

from cgs.api import CgsError, CgsView, parse_id, resource_unavailable
from .drafts import _scoped_read
from .models import WikiEntry, WikiPropertyModifier, WikiWorld
from .wiki import wiki_access
from .wiki_property_modifiers import describe_modifier
from .wiki_read_contract import require_compatible_reader
from .wiki_rule_history import _page
from .wiki_schema import WikiHistoryPageQuery


def _scoped_modifiers(entry, base_edit):
    return WikiPropertyModifier.objects.filter(subject=entry, source_edit__lte=base_edit).select_related(
        "source", "support")


def _describe(row, *, replaced):
    return {**describe_modifier(row), "author_only": row.author_only, "replaced": replaced}


def modifier_history_page(rows, base_edit, after=None, focus=None):
    archive = rows.filter(successor__source_edit__lte=base_edit).order_by("-source_edit", "id")
    return _page(archive, lambda row: {**_describe(row, replaced=True), "source_edit": row.source_edit,
        "supersedes": str(row.supersedes_id) if row.supersedes_id else None},
        base_edit, after, "property_modifier_history_page", focus)


def modifier_article_projection(entry, current_edit):
    # The live article captures its current source edit in the same read snapshot.
    # Older source pins use modifier_history_page and the successor's source edit.
    rows = _scoped_modifiers(entry, current_edit)
    ordered = rows.order_by("from_tick", "position", "id")
    current = list(ordered.filter(is_current_revision=True))
    current_ids = {row.pk for row in current}
    # Preserve the original preview array for readers that still use it.
    preview = [_describe(row, replaced=True) for row in ordered[:101] if row.pk not in current_ids]
    return [_describe(row, replaced=False) for row in current] + preview, modifier_history_page(rows, current_edit)


class WikiPropertyModifierHistoryView(CgsView):
    def get(self, request, world_id, entry_id):
        world_id, entry_id = parse_id(world_id, "world_id"), parse_id(entry_id, "entry_id")
        query = WikiHistoryPageQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        with transaction.atomic():
            _scoped_read()
            wiki_access(world_id, request.user.pk)
            require_compatible_reader(request)
            if not settings.WIKI_PROPERTY_POLICY_WRITES:
                raise resource_unavailable()
            wiki = WikiWorld.objects.filter(pk=world_id).first()
            entry = WikiEntry.objects.filter(wiki_id=world_id, pk=entry_id).first() if wiki else None
            if entry is None:
                raise resource_unavailable()
            args = query.validated_data
            if args["base_edit"] > wiki.edit_counter:
                raise CgsError(409, "FUTURE_HISTORY_SOURCE", "Choose a captured Wiki revision that already exists.")
            return Response(modifier_history_page(_scoped_modifiers(entry, args["base_edit"]), **args))
