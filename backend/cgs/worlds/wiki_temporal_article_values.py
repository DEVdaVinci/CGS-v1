"""Canonical article values using shared temporal slots where they affect state.

Ordinary numeric-only configurations retain the W1 reader. Actor knowledge is
not an input to this author adapter and must never use it as a canon fallback.
"""

from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiAppliedTransitionEnd, WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary, WikiEntry, WikiWorld
from .wiki import wiki_access
from .wiki_records import _describe_values, _direct_values, effective_values
from .wiki_schema import ACTORS, DEFINITIONS, FIELDS
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_inheritance import MAX_INVENTORY_ENTRIES, MAX_INVENTORY_FACTS
from .wiki_temporal_inventory import PARENT_FIELDS
from .wiki_temporal_query import TemporalReadKey
from .wiki_temporal_reads import _current, _rows
from .wiki_temporal_source import temporal_visible_source
from .wiki_temporal_state import read_author_slot_states
from .wiki_temporal_work import bounded_temporal_profile
from .wiki_work_budget import WorkBudget, profile, retain_output, work_budget


ARTICLE_VALUES_PROFILE = "cgs.canonical-article-values.v1"


def _inventory(entry, visible, *, fields=None):
    """All possible authored default paths; activation is resolved later."""
    kinds, pending, visited, facts = {str(entry.pk): entry.kind}, {str(entry.pk)}, set(), []
    ends = _current(WikiAssertionEventBoundary, "assertion_id", visible, assertion__entry__wiki_id=entry.wiki_id).filter(active=True)
    while pending:
        selected = WikiAssertion.objects.filter(entry__wiki_id=entry.wiki_id, entry_id__in=pending)
        if fields is not None:
            selected = selected.filter(field__in=fields)
        rows = _rows(selected.annotate(_temporal_end=(Exists(ends.filter(assertion_id=OuterRef("pk"))) |
            Exists(WikiAppliedTransitionEnd.objects.filter(assertion_id=OuterRef("pk")))))
                     .order_by("id"), MAX_INVENTORY_FACTS - len(facts), "article default inventory")
        facts.extend(rows)
        visited.update(pending)
        parents = {row.value for row in rows if row.field in PARENT_FIELDS and kinds[str(row.entry_id)] in (*ACTORS, *DEFINITIONS)}
        entries = list(WikiEntry.objects.filter(wiki_id=entry.wiki_id, pk__in=parents, kind__in=DEFINITIONS).values_list("pk", "kind"))
        if set(map(str, (identity for identity, _ in entries))) != parents:
            raise resource_unavailable()
        kinds.update((str(identity), kind) for identity, kind in entries)
        if len(kinds) > MAX_INVENTORY_ENTRIES:
            raise TemporalProfileExceeded("article default entries")
        pending = parents - visited
    return facts, kinds


def _value_rows(entry, report, facts):
    by_id = {str(fact.pk): fact for fact in facts}
    values = []
    for row in report["slots"]:
        slot, state = row["slot"], row["state"]
        definition = FIELDS[slot["field"]]
        if state == "absent" and definition.many:
            continue
        item = {"field": slot["field"], "temporal": True, "state": "unknown" if state in ("absent", "undetermined") else state}
        if slot["qualifier_id"] is not None:
            item["qualifier_id"] = slot["qualifier_id"]
        if definition.many:
            item["member_value"] = slot["member_value"]
        if state == "value":
            item["value"] = row["value"]["value"]
            if row["value"]["unit"] is not None:
                item["unit"] = row["value"]["unit"]
        contributors = [by_id[identity] for identity in row["evidence"] if identity in by_id and by_id[identity].field == slot["field"]]
        item["assertion_ids"] = sorted(str(fact.pk) for fact in contributors)
        if any(fact.entry_id != entry.pk for fact in contributors):
            item["default_sources"] = sorted({str(fact.entry_id) for fact in contributors})
        values.append(item)
    return values


@bounded_temporal_profile
def read_author_article_values(world_id, account_id, entry_id, *, source_edit, query):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            wiki = WikiWorld.objects.filter(pk=world_id).first()
            if wiki is None:
                raise resource_unavailable()
            if type(source_edit) is not int or source_edit < 0:
                raise CgsError(422, "INVALID_TEMPORAL_SOURCE", "Choose an explicit source revision.")
            if wiki.edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "Reopen the current article inputs.")
            entry = WikiEntry.objects.filter(wiki=wiki, pk=entry_id).first()
            if entry is None:
                raise resource_unavailable()
            # The direct slot provider validates the exact position whenever
            # used. Validate it also on an unchanged numeric-only fast path.
            from .wiki_temporal_positions import validate_query_position
            validate_query_position(wiki, query)
            own = list(WikiAssertion.objects.filter(entry=entry).order_by("field", "from_tick", "id"))
            symbolic_world = (WikiAssertionAnchor.objects.filter(assertion__entry__wiki=wiki).exists()
                or WikiAssertionEventBoundary.objects.filter(assertion__entry__wiki=wiki).exists()
                or WikiAppliedTransitionEnd.objects.filter(assertion__entry__wiki=wiki).exists())
            if query["kind"] == "tick" and not symbolic_world:
                return effective_values(entry, own, query["tick"]), None
            visible = temporal_visible_source(world_id, source_edit, nested=nested)
            # Discover only possible default paths before reading their values.
            # Unrelated numeric fields must not consume a symbolic inventory's
            # fixed capacity merely because another article has an anchor.
            _, kinds = _inventory(entry, visible, fields=PARENT_FIELDS)
            inherited = {key for key, definition in FIELDS.items() if definition.inherited}
            ends = _current(WikiAssertionEventBoundary, "assertion_id", visible, assertion__entry__wiki=wiki).filter(active=True)
            relevant = WikiAssertion.objects.filter(entry_id__in=kinds, entry__wiki=wiki).filter(
                Q(entry=entry) | Q(field__in=inherited | set(PARENT_FIELDS))).annotate(
                _temporal_end=(Exists(ends.filter(assertion_id=OuterRef("pk"))) |
                    Exists(WikiAppliedTransitionEnd.objects.filter(assertion_id=OuterRef("pk"))))).filter(
                Q(from_tick__isnull=True) | Q(_temporal_end=True))
            changed_fields = set(_rows(relevant.values_list("field", flat=True).distinct(), len(FIELDS), "article temporal fields"))
            if query["kind"] == "tick" and not changed_fields:
                return effective_values(entry, own, query["tick"]), None
            parent_changes = bool(changed_fields & set(PARENT_FIELDS))
            selected_fields = None if query["kind"] == "occurrence" else changed_fields | set(PARENT_FIELDS) | (inherited if parent_changes else set())
            facts, _ = _inventory(entry, visible, fields=selected_fields)
            temporal = [fact for fact in facts if fact.from_tick is None or fact._temporal_end]
            if query["kind"] == "tick" and not temporal:
                return effective_values(entry, own, query["tick"]), None
            fields = {fact.field for fact in temporal if fact.entry_id == entry.pk or FIELDS[fact.field].inherited}
            if parent_changes or query["kind"] == "occurrence":
                fields.update(fact.field for fact in facts if FIELDS[fact.field].inherited or
                              (query["kind"] == "occurrence" and fact.entry_id == entry.pk))
            fields = {key for key in fields if entry.kind in FIELDS[key].kinds}
            specs = {(fact.field, str(fact.qualifier_id) if fact.qualifier_id else None,
                      fact.value if FIELDS[fact.field].many else None)
                     for fact in facts if fact.field in fields and (fact.entry_id == entry.pk or FIELDS[fact.field].inherited)}
            keys = [TemporalReadKey.capture(entry.pk, field, query, qualifier_id=qualifier, member_value=member)
                    for field, qualifier, member in sorted(specs, key=lambda row: (row[0], row[1] or "", str(row[2])))]
            if query["kind"] == "occurrence":
                baseline = _describe_values(entry, {}, {})
            else:
                ordinary = [fact for fact in own if fact.field not in fields and fact.from_tick is not None]
                if parent_changes:
                    active = [fact for fact in ordinary if fact.from_tick <= query["tick"] and
                              (fact.until_tick is None or query["tick"] < fact.until_tick)]
                    direct = _direct_values(active)
                    baseline = _describe_values(entry, direct, direct)
                else:
                    baseline = effective_values(entry, ordinary, query["tick"])
            snapshot, report = None, None
            values = [row for row in baseline if row["field"] not in fields]
            if keys:
                report, snapshot = read_author_slot_states(world_id, account_id, source_edit=source_edit, keys=keys)
                values.extend(_value_rows(entry, report, facts))
            # Unrecorded scalar slots remain unknown, never known empty.
            represented = {row["field"] for row in values}
            values.extend(row for row in _describe_values(entry, {}, {}) if row["field"] not in represented)
            order = {key: index for index, key in enumerate(FIELDS)}
            values.sort(key=lambda row: (order[row["field"]], row.get("qualifier_id", ""), str(row.get("member_value", row.get("value", "")))))
            retained = None if snapshot is None else {"profile": ARTICLE_VALUES_PROFILE, "report": report, "capture": snapshot}
            retain_output(values)
            if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "The article inputs changed while they were read.")
            return values, retained
