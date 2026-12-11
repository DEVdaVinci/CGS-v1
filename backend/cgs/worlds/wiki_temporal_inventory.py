"""Pinned canonical inventories and guarded inheritance replay, variant 2.

Actor readers must construct a permitted-evidence inventory separately. The
authoritative definition-catalog certificates here are canonical author reads.
"""

import json
from types import SimpleNamespace

from django.db import connection, transaction

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiEntry, WikiWorld
from .wiki import wiki_access
from .wiki_schema import ACTORS, DEFINITIONS, FIELDS, MAX_CLOCK
from .wiki_temporal import TemporalProfileExceeded, SOLVER_PROFILE, SharedPlacement, UpperBound
from .wiki_temporal_regions import REGION_PROFILE
from .wiki_temporal_inheritance import (InheritedFact, MAX_INVENTORY_ENTRIES, MAX_INVENTORY_FACTS,
                                       PRECEDENCE_PROFILE, prepare_inherited_inventory)
from .wiki_temporal_regions import evaluate_regions
from .wiki_temporal_ordered import QUERY_ORDER, decode_condition, event_position
from .wiki_temporal_reads import (QUERY, _position_at_most, capture_author_temporal_collection, position_descriptor,
                                 read_author_direct_temporal_slot)
from .wiki_temporal_slots import StandingRecord
from .wiki_work_budget import WorkBudget, charge_nodes, profile, retain_output, work_budget


KIND = "canonical_temporal_inherited_snapshot"
PARENT_FIELDS = ("character_class", "species", "extra_class", "inherits_from")


def _key(entry, field, qualifier=None, member=None, collection=False):
    return (str(entry), field, str(qualifier) if qualifier else None,
            json.dumps(member, sort_keys=True, separators=(",", ":")), collection)


_decode = decode_condition


def _reconstruct(snapshot):
    points, constraints, captures, declarations, anchors, boundaries, facts = set(), {}, {}, {}, {}, {}, {}
    kinds = {row["id"]: row["kind"] for row in snapshot["entries"]}
    catalog = {key: SimpleNamespace(**data) for key, data in snapshot["field_catalog"].items()}
    for capture in snapshot["captures"]:
        charge_nodes()
        slot = capture["slot"]
        collection = capture["kind"] == "canonical_temporal_collection_inventory"
        if capture["kind"] not in ("canonical_temporal_slot_snapshot", "canonical_temporal_collection_inventory",
                                    "canonical_temporal_schema_empty_inventory"):
            raise ValueError("Use compatible pinned temporal inventory captures.")
        if capture.get("version") != (2 if snapshot["query"]["kind"] == "range" else 1):
            raise ValueError("Retain the compatible exact-position or free-query inventory reader.")
        if capture["world"] != snapshot["world"] or capture["source_edit"] != snapshot["source_edit"] or capture["query"] != snapshot["query"]:
            raise ValueError("Do not mix temporal sources or query positions.")
        captures[_key(slot["entry_id"], slot["field"], slot["qualifier_id"], slot["member_value"], collection)] = capture
        if capture["kind"] == "canonical_temporal_schema_empty_inventory":
            continue
        graph = capture["graph"]
        if graph["solver"] != SOLVER_PROFILE or graph["clock"] != {"minimum": 0, "maximum": MAX_CLOCK}:
            raise ValueError("Retain the compatible integer-placement provider.")
        points.update(graph["points"])
        for term in graph["constraints"]:
            key = term["left"], term["right"], term["upper"]
            constraints.setdefault(key, set()).update(term["evidence"])
        declarations.update((row["id"], row) for row in capture["declarations"])
        anchors.update((row["assertion_id"], row) for row in capture["anchors"])
        boundaries.update((row["assertion_id"], row) for row in capture["boundaries"])
        for row in capture["records"]:
            declaration = declarations[row["id"]]
            packet = json.loads(row["value_json"])
            pin = packet["unit_pins"][0] if "unit_pins" in packet else None
            fact = InheritedFact(declaration["entry_id"], declaration["field"], declaration["qualifier_id"], packet["unit"],
                row["id"] in anchors, StandingRecord.capture(row["id"], packet["value"],
                (_decode(term) for term in row["validity"]), row["evidence"]),
                (pin["unit_version"], pin["unit_is_intrinsic"], pin.get("unit_label")) if pin is not None else None)
            if row["id"] in facts and facts[row["id"]] != fact:
                raise ValueError("One source cannot give a fact incompatible captured meanings.")
            facts[row["id"]] = fact
            if len(facts) > MAX_INVENTORY_FACTS:
                raise TemporalProfileExceeded("inherited inventory facts")
    graph = SharedPlacement(points, (UpperBound(*key, tuple(sorted(refs))) for key, refs in sorted(constraints.items())))
    return graph, kinds, catalog, captures, declarations, anchors, boundaries, facts


def _captured_position(row, prefix):
    event = row[prefix + "_event_id"]
    return row[prefix + "_tick"], event_position(event, row.get(prefix + "_step_id")) if event else None


class _Coverage:
    def __init__(self, snapshot, kinds, catalog, captures, declarations, anchors, boundaries, facts):
        self.snapshot, self.kinds, self.catalog, self.captures = snapshot, kinds, catalog, captures
        self.declarations, self.anchors, self.boundaries, self.facts = declarations, anchors, boundaries, facts
        query = snapshot["query"]
        self.point = event_position(query["id"], query.get("step_id")) if query["kind"] == "occurrence" else QUERY
        self.query_order = QUERY_ORDER if any(QUERY_ORDER in data.get("graph", {}).get("points", ())
                                              for data in captures.values()) else None

    def _test(self, frame, first, second):
        return frame.test(_position_at_most(*first, *second, query_order=self.query_order))

    def _capture(self, identity, field, qualifier, member, collection):
        exact = self.captures.get(_key(identity, field, qualifier, member, collection))
        if exact is None and self.catalog[field].many and not collection:
            return self.captures.get(_key(identity, field, qualifier, None, True))
        return exact

    def _scopes(self, identity, field, qualifier, member, collection):
        found = {}
        for capture in self.captures.values():
            slot = capture["slot"]
            if (slot["entry_id"], slot["field"], slot["qualifier_id"]) != (identity, field, qualifier):
                continue
            for row in capture.get("coverages", []):
                if row["active"] and (row["selection"] == "collection" or
                        (not collection and row["member_value"] == member)):
                    found[row["id"]] = row
        return tuple(found[key] for key in sorted(found))

    def _walk(self, frame, scopes, bases, *, need_initial=False):
        pending, seen = [], set()
        query = (None, self.point)
        for row in scopes:
            if not row.get("initial_state_complete", False):
                continue
            start, end = _captured_position(row, "from"), _captured_position(row, "through")
            if self._test(frame, start, end) and self._test(frame, start, query):
                pending.append((end, (row["id"], row["source_id"]), True))
        if not need_initial:
            pending.extend((position, refs, False) for position, refs in bases if self._test(frame, position, query))
        while pending:
            charge_nodes()
            position, refs, covered = pending.pop()
            state = position, covered
            if state in seen:
                continue
            seen.add(state)
            if covered and self._test(frame, query, position):
                return tuple(sorted(set(refs)))
            for row in scopes:
                start, end = _captured_position(row, "from"), _captured_position(row, "through")
                if self._test(frame, start, position) and self._test(frame, position, end):
                    pending.append((end, (*refs, row["id"], row["source_id"]), True))
        return None

    def __call__(self, frame, purpose, identity, field, qualifier, member, fact):
        collection = purpose == "parent_collection" and self.catalog[field].many
        capture = self._capture(identity, field, qualifier, member, collection)
        if capture is None:
            return None
        # This certificate concerns the complete authored default/parent
        # configuration, not an unrecorded physical-world membership. Actor
        # inventories cannot acquire it by omitting inaccessible canon rows.
        if (purpose in ("own_absence", "parent_collection") and self.kinds[identity] in self.snapshot["definition_kinds"]
                and not capture.get("anchors") and not capture.get("boundaries") and not capture.get("applied_ends")):
            return (identity,)
        scopes = self._scopes(identity, field, qualifier, member, collection)
        if purpose == "standing_value":
            row = self.declarations[fact.record.identity]
            return self._walk(frame, scopes, [((None, event_position(row["opened_by_id"], row.get("step_id"))), fact.record.evidence)])
        if purpose == "parent_collection" and not collection:
            for row in capture.get("records", []):
                current = self.facts[row["id"]]
                if frame.active(current.record):
                    if not current.standing:
                        return current.record.evidence
                    proof = self(frame, "standing_value", identity, field, qualifier, member, current)
                    if proof is not None:
                        return proof
        bases = []
        if not collection:
            for row in capture.get("declarations", []):
                if self.catalog[field].many and row["value"] != member:
                    continue
                if row["until_tick"] is not None:
                    bases.append(((row["until_tick"], None), (row["id"],)))
                boundary = self.boundaries.get(row["id"])
                if boundary and boundary["active"]:
                    bases.append(((None, event_position(boundary["event_id"], boundary.get("step_id"))),
                                  (boundary["id"], boundary["source_id"])))
                if row.get("persistence") == "instant":
                    bases.append(((None, event_position(row["opened_by_id"], row.get("step_id"))), (row["id"],)))
                for end in capture.get("applied_ends", []):
                    if end["assertion_id"] == row["id"] and end["state"] == "selected":
                        cap = end["boundary"]
                        ending = event_position(cap["event_id"], cap.get("step_id")) if cap.get("event_id") else None
                        bases.append(((cap.get("tick"), ending), (end["id"], end["current_producer_id"])))
        return self._walk(frame, scopes, bases, need_initial=collection)


def prepare_captured_temporal_slot(snapshot, *, lookup_search=False):
    ranged = snapshot.get("query", {}).get("kind") == "range"
    if (snapshot.get("kind") != KIND or snapshot.get("version") != (3 if ranged else 2) or snapshot.get("perspective") != "canon"
            or snapshot.get("region_profile") != REGION_PROFILE or snapshot.get("precedence_profile") != PRECEDENCE_PROFILE):
        raise ValueError("This inventory requires its compatible pinned region and precedence readers.")
    graph, kinds, catalog, captures, declarations, anchors, boundaries, facts = _reconstruct(snapshot)
    coverage = _Coverage(snapshot, kinds, catalog, captures, declarations, anchors, boundaries, facts)
    slot = snapshot["slot"]
    evaluate = prepare_inherited_inventory(slot["entry_id"], slot["field"], facts.values(), kinds, coverage,
        qualifier_id=slot["qualifier_id"], member_value=slot["member_value"], field_catalog=catalog,
        actor_kinds=tuple(snapshot["actor_kinds"]), definition_kinds=tuple(snapshot["definition_kinds"]), lookup_search=lookup_search)
    return graph, evaluate


def replay_inherited_temporal_slot(snapshot):
    graph, evaluate = prepare_captured_temporal_slot(snapshot)
    return evaluate_regions(graph, evaluate)


def read_author_inherited_temporal_slot(world_id, account_id, entry_id, field, *, source_edit,
                                      qualifier_id=None, member_value=None, tick=None, occurrence_id=None,
                                      step_id=None, _unbound_query=False, _whole_collection=False):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            root = WikiEntry.objects.filter(pk=entry_id, wiki_id=world_id).first()
            if root is None or field not in FIELDS or root.kind not in FIELDS[field].kinds:
                raise resource_unavailable()
            context = {"source_edit": source_edit, "tick": tick, "occurrence_id": occurrence_id,
                       "step_id": step_id, "_unbound_query": _unbound_query}
            captures, kinds, results = {}, {str(root.pk): root.kind}, {}

            def capture(identity, key, qualifier=None, member=None, collection=False):
                cache_key = _key(identity, key, qualifier, member, collection)
                if cache_key in captures:
                    return captures[cache_key]
                if kinds[identity] not in FIELDS[key].kinds:
                    query = position_descriptor(tick=tick, occurrence_id=occurrence_id, step_id=step_id, unbound=_unbound_query)
                    root_capture = next(iter(captures.values()))
                    data = {"kind": "canonical_temporal_schema_empty_inventory", "version": 2 if _unbound_query else 1,
                        "world": str(world_id), "source_edit": root_capture["source_edit"], "query": query,
                        "slot": {"entry_id": identity, "field": key, "qualifier_id": str(qualifier) if qualifier else None,
                                 "member_value": member}}
                    result = None
                elif collection:
                    data = capture_author_temporal_collection(world_id, account_id, identity, key,
                        qualifier_id=qualifier, **context)
                    result = None
                else:
                    result, data = read_author_direct_temporal_slot(world_id, account_id, identity, key,
                        qualifier_id=qualifier, member_value=member, **context)
                captures[cache_key], results[cache_key] = data, result
                return data

            root_id = str(root.pk)
            first = capture(root_id, field, qualifier_id, member_value, collection=_whole_collection)
            pending, visited = [root_id], set()
            while pending:
                identity = pending.pop()
                if identity in visited:
                    continue
                visited.add(identity)
                own = capture(identity, field, qualifier_id, member_value, collection=_whole_collection)
                selected = results[_key(identity, field, qualifier_id, member_value, _whole_collection)]
                # A proven always-present own slot masks every parent region.
                if selected is not None and (selected.state == "conflict"
                        or (selected.possible_states and "absent" not in selected.possible_states)):
                    continue
                if not FIELDS[field].inherited or kinds[identity] not in (*ACTORS, *DEFINITIONS):
                    continue
                keys = ("inherits_from",) if kinds[identity] in DEFINITIONS else ("character_class", "species", "extra_class")
                parents = set()
                for key in keys:
                    data = capture(identity, key, collection=FIELDS[key].many)
                    parents.update(row["value"] for row in data.get("declarations", []))
                rows = list(WikiEntry.objects.filter(wiki_id=world_id, pk__in=parents, kind__in=DEFINITIONS).values_list("id", "kind"))
                if {str(key) for key, _ in rows} != parents:
                    raise resource_unavailable()
                kinds.update((str(key), kind) for key, kind in rows)
                if len(kinds) > MAX_INVENTORY_ENTRIES:
                    raise TemporalProfileExceeded("inherited inventory entries")
                pending.extend(sorted(parents - visited))
            keys = {field, *PARENT_FIELDS}
            catalog = {key: {"many": FIELDS[key].many, "inherited": FIELDS[key].inherited,
                "kinds": list(FIELDS[key].kinds), "value_kind": FIELDS[key].value_kind,
                "qualifier_kind": FIELDS[key].qualifier_kind} for key in sorted(keys)}
            requirements = {(row["code"], row["event_id"]) for data in captures.values()
                            for row in data.get("outstanding_requirements", [])}
            snapshot = {"kind": KIND, "version": 3 if _unbound_query else 2, "perspective": "canon", "world": str(world_id), "branch": str(world_id),
                "source_edit": first["source_edit"], "query": first["query"], "slot": first["slot"],
                "region_profile": REGION_PROFILE, "precedence_profile": PRECEDENCE_PROFILE,
                "actor_kinds": list(ACTORS), "definition_kinds": list(DEFINITIONS), "field_catalog": catalog,
                "entries": [{"id": key, "kind": value} for key, value in sorted(kinds.items())],
                "captures": list(captures.values()), "outstanding_requirements": [
                    {"code": code, "event_id": identity} for code, identity in sorted(requirements)]}
            if _whole_collection:
                snapshot["collection_inventory"] = True
                result = None
            else:
                result = replay_inherited_temporal_slot(snapshot)
            retain_output(snapshot)
            if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "The inherited source changed while it was read.")
            return result, snapshot
