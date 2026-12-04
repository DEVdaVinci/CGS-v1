"""Bounded author history; archived repairs never look like an empty history."""
from django.db import connection, transaction
from django.db.models import F, Q
from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiLearnedAbility, WikiRetentionRepairApplication, WikiWorld
from .wiki import wiki_access


PAGE_SIZE = 25


def repair_schema_available():
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s)", [WikiRetentionRepairApplication._meta.db_table])
        return cursor.fetchone()[0] is not None


def require_repair_schema():
    if not repair_schema_available():
        raise CgsError(426, "RETENTION_REPAIR_READER_REQUIRED", "Retain the continuing-repair archive and upgrade its compatible schema before reviewing or saving repairs.")


def history_page(grant, base_edit, after=None, *, available=None, reader_version=1):
    available = repair_schema_available() if available is None else available
    if not available:
        return {"state": "compatible_reader_required", "base_edit": base_edit, "repairs": [], "next": None}
    query = WikiRetentionRepairApplication.objects.filter(base_evaluation__grant=grant,
        source_edit__lte=base_edit, receipt__isnull=False)
    if after is not None:
        bookmark = query.filter(pk=after).values("pk", "source_edit").first()
        if bookmark is None:
            raise resource_unavailable()
        query = query.filter(Q(source_edit__lt=bookmark["source_edit"]) |
            Q(source_edit=bookmark["source_edit"], pk__lt=bookmark["pk"]))
    rows = list(query.order_by("-source_edit", "-pk").annotate(goal=F("before_state__0__goal"),
        wire_version=F("before_state__0__version"), replacement_checks=F("before_state__-1__checks")).values(
        "id", "source_edit", "receipt_id", "base_evaluation_id", "successor_evaluation_id", "source_id",
        "from_tick", "until_tick", "edits", "policy", "goal", "wire_version", "replacement_checks")[:PAGE_SIZE + 1])
    if any((row["wire_version"] or 1) not in (1, 2, 3) or (row["wire_version"] or 1) > reader_version for row in rows):
        return {"state": "compatible_reader_required", "base_edit": base_edit, "repairs": [], "next": None}
    page = rows[:PAGE_SIZE]
    records = []
    for row in page:
        version = row.pop("wire_version") or 1
        if version < 3:
            row.pop("replacement_checks")
        records.append({key: str(value) if key in ("id", "receipt_id", "base_evaluation_id", "successor_evaluation_id", "source_id") and value is not None
            else value for key, value in row.items()})
        records[-1]["goal"] = records[-1]["goal"] or "continuing_eligibility"
        if reader_version >= 2:
            records[-1]["version"] = version
    return {"state": "ready", "base_edit": base_edit, "repairs": records,
        "next": str(page[-1]["id"]) if len(rows) > PAGE_SIZE else None}


def read_repair_history(world_id, account_id, grant_id, base_edit, after=None, reader_version=1):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        head = WikiWorld.objects.get(pk=world_id).edit_counter
        if head != base_edit:
            raise CgsError(409, "STALE_WIKI", "Reopen the ability history before loading more continuing repairs.", conflict_revision=head)
        grant = WikiLearnedAbility.objects.filter(pk=grant_id, character__wiki_id=world_id, ability__wiki_id=world_id).first()
        if grant is None:
            raise resource_unavailable()
        return history_page(grant, head, after, reader_version=reader_version)
