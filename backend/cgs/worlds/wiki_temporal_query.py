"""Joint canonical read plans for forward, inverse and hierarchy projections.

Inputs are already-authorized, source-pinned captures. Live adapters authorize
before collection and again before publication. Actor readers need a separate
permitted-evidence provider; this module never fetches missing canon for them.
"""

from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
import json

from .wiki_temporal import SharedPlacement, TemporalProfileExceeded, UpperBound
from .wiki_temporal_ordered import alias_question, substitute_condition
from .wiki_temporal_inventory import prepare_captured_temporal_slot
from .wiki_temporal_reads import QUERY
from .wiki_temporal_regions import RegionalValue, evaluate_regions
from .wiki_work_budget import charge_nodes


READ_PLAN_PROFILE = "cgs.canonical-shared-read-plan.v1"
COLLECTION_READ_PLAN_PROFILE = "cgs.canonical-shared-read-plan.v2"
MAX_PLAN_READS = 64


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class TemporalReadKey:
    # Whole collections here are explicitly asserted inventories. Effective
    # inherited collections require their own precedence-aware provider.
    entry_id: str
    field: str
    qualifier_id: str | None
    member_json: str
    query_json: str
    collection: bool = False

    @classmethod
    def capture(cls, entry_id, field, query, *, qualifier_id=None, member_value=None, collection=False):
        if type(collection) is not bool or (collection and member_value is not None):
            raise ValueError("Select one member or an explicit whole collection.")
        return cls(str(entry_id), field, str(qualifier_id) if qualifier_id else None, _json(member_value), _json(query), collection)

    @classmethod
    def from_snapshot(cls, snapshot):
        slot = snapshot["slot"]
        return cls.capture(slot["entry_id"], slot["field"], snapshot["query"],
            qualifier_id=slot["qualifier_id"], member_value=slot["member_value"],
            collection=snapshot["kind"] == "canonical_temporal_collection_plan_input")


class MissingTemporalRead(Exception):
    """A collector must capture this input before accepting any aggregate."""
    def __init__(self, key):
        self.key = key
        super().__init__("The shared temporal operation needs another captured input.")


def _point(query):
    if query["kind"] == "occurrence":
        return query["id"]
    if query["kind"] != "tick":
        raise ValueError("Use a query position supported by the captured provider.")
    return "@captured-question:" + sha256(_json(query).encode()).hexdigest()


class _AliasedFrame:
    def __init__(self, frame, point):
        self.frame, self.point = frame, point

    def test(self, term):
        return self.frame.test(substitute_condition(term, lambda name: alias_question(self.point, name)))

    def active(self, record):
        return all(self.test(term) for term in record.validity)


class _ReadView:
    def __init__(self, plan, frame):
        self.plan, self.frame, self.evidence = plan, frame, set()

    def read(self, key):
        charge_nodes()
        if key not in self.plan._readers:
            raise MissingTemporalRead(key)
        point, reader = self.plan._readers[key]
        value = reader(_AliasedFrame(self.frame, point))
        self.evidence.update(value.evidence)
        return value

    def require_reference(self, key):
        if key not in self.plan._readers:
            raise MissingTemporalRead(key)
        if self.plan._catalog[key.field]["value_kind"] != "reference":
            raise ValueError("Project membership from a captured reference field.")


class CanonicalReadPlan:
    def __init__(self, captures):
        snapshots = []
        for capture in captures:
            charge_nodes()
            if len(snapshots) >= MAX_PLAN_READS:
                raise TemporalProfileExceeded("canonical joint read inventory")
            snapshots.append(deepcopy(capture))
        self._snapshots = tuple(snapshots)
        if not self._snapshots:
            raise ValueError("A joint projection needs an explicit authorized input inventory.")
        first = self._snapshots[0]
        self.world, self.source_edit = first["world"], first["source_edit"]
        points, constraints, records, catalog, self._readers = set(), {}, {}, {}, {}
        for capture in self._snapshots:
            charge_nodes()
            if capture["world"] != self.world or capture["source_edit"] != self.source_edit or capture["branch"] != self.world:
                raise ValueError("A joint operation cannot combine canonical worlds, branches or source revisions.")
            from .wiki_temporal_collections import COLLECTION_KIND, prepare_collection_plan_input
            graph, reader = (prepare_collection_plan_input(capture) if capture["kind"] == COLLECTION_KIND
                             else prepare_captured_temporal_slot(capture))
            key, point = TemporalReadKey.from_snapshot(capture), _point(capture["query"])
            if key in self._readers:
                raise ValueError("Capture each exact slot and query once.")
            self._readers[key] = point, reader
            for field, descriptor in capture["field_catalog"].items():
                if field in catalog and catalog[field] != descriptor:
                    raise ValueError("Retain compatible captured field profiles across the joint operation.")
                catalog[field] = descriptor
            # One source gives each record one captured meaning, even when it
            # appears in several queries or inherited paths.
            for inventory in capture["captures"]:
                for kind, identity in (("declarations", "id"), ("events", "id"), ("orders", "id"),
                        ("anchors", "assertion_id"), ("boundaries", "id"), ("coverages", "id")):
                    for row in inventory.get(kind, []):
                        record_key = kind, row[identity]
                        if record_key in records and records[record_key] != row:
                            raise ValueError("Do not combine incompatible meanings of the same captured record.")
                        records[record_key] = row
            alias = lambda name: alias_question(point, name)
            points.update(alias(name) for name in graph.points)
            for term in graph.constraints:
                refs = constraints.setdefault((alias(term.left), alias(term.right), term.upper), set())
                refs.update(term.evidence)
                if len(refs) > 32:
                    raise TemporalProfileExceeded("shared constraint evidence")
        self.graph = SharedPlacement(points, [UpperBound(*key, tuple(sorted(refs)))
            for key, refs in sorted(constraints.items())])
        self._catalog = catalog

    def evaluate(self, operation, *, progress=None):
        def evaluate(frame):
            view = _ReadView(self, frame)
            value = operation(view)
            if not isinstance(value, RegionalValue):
                raise ValueError("A projection must return an explicit regional value or knowledge state.")
            return replace(value, evidence=tuple(sorted(set(value.evidence) | view.evidence)))
        return evaluate_regions(self.graph, evaluate, progress=progress)

    def snapshot(self):
        collection = any(key.collection for key in self._readers)
        return {"kind": "canonical_temporal_read_plan", "version": 2 if collection else 1,
            "profile": COLLECTION_READ_PLAN_PROFILE if collection else READ_PLAN_PROFILE,
            "world": self.world, "source_edit": self.source_edit, "captures": deepcopy(list(self._snapshots))}

    @classmethod
    def reopen(cls, snapshot):
        if (snapshot.get("kind") != "canonical_temporal_read_plan" or
                (snapshot.get("version"), snapshot.get("profile")) not in (
                    (1, READ_PLAN_PROFILE), (2, COLLECTION_READ_PLAN_PROFILE))):
            raise ValueError("Retain the compatible shared read-plan provider.")
        plan = cls(snapshot["captures"])
        if plan.snapshot()["version"] != snapshot["version"]:
            raise ValueError("Do not disguise a collection-capable input as an earlier plan.")
        if (plan.world, plan.source_edit) != (snapshot["world"], snapshot["source_edit"]):
            raise ValueError("Retain the captured plan's canonical source identity.")
        return plan


def reference_membership(view, key, target_id):
    """Resolve the complete forward slot before projecting one inverse member."""
    if key.collection:
        raise ValueError("Select an exact member or consume the explicit asserted-collection packet.")
    view.require_reference(key)
    value = view.read(key)
    if value.state == "value":
        return RegionalValue.known(json.loads(value.value_json)["value"] == str(target_id))
    if value.state == "absent":
        return RegionalValue.known(False)
    return RegionalValue(value.state)


def evaluate_author_read_plan(world_id, account_id, *, source_edit, initial_keys, operation):
    """Collect one authorized snapshot and resolve all discovered reads jointly.

    ``operation`` is server-owned code. A consumer that persists its result must
    pin its own operation profile and parameters alongside these input captures.
    No live SQL runs inside the region callback.
    """
    from django.db import connection, transaction
    from cgs.api import CgsError, resource_unavailable
    from .drafts import _scoped_read
    from .models import WikiEntry, WikiWorld
    from .wiki import wiki_access
    from .wiki_temporal_inventory import read_author_inherited_temporal_slot
    from .wiki_work_budget import WorkBudget, profile, retain_output, work_budget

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
                raise CgsError(409, "STALE_WIKI", "Reopen the current shared temporal inputs.")
            captures = {}

            def collect(key):
                charge_nodes()
                if not isinstance(key, TemporalReadKey):
                    raise ValueError("Collect an explicit typed temporal read key.")
                if key in captures:
                    return
                if len(captures) >= MAX_PLAN_READS:
                    raise TemporalProfileExceeded("canonical joint read inventory")
                query = json.loads(key.query_json)
                if query["kind"] not in ("tick", "occurrence"):
                    raise CgsError(422, "INVALID_TEMPORAL_POSITION", "Choose a supported exact tick or occurrence position.")
                if key.collection:
                    from .wiki_temporal_collections import collection_plan_input
                    from .wiki_temporal_reads import capture_author_temporal_collection
                    capture = capture_author_temporal_collection(world_id, account_id, key.entry_id, key.field,
                        source_edit=source_edit, qualifier_id=key.qualifier_id, tick=query.get("tick"), occurrence_id=query.get("id"),
                        step_id=query.get("step_id"))
                    kind = WikiEntry.objects.get(wiki_id=world_id, pk=key.entry_id).kind
                    capture = collection_plan_input(capture, kind)
                else:
                    _, capture = read_author_inherited_temporal_slot(world_id, account_id, key.entry_id, key.field,
                        source_edit=source_edit, qualifier_id=key.qualifier_id, member_value=json.loads(key.member_json),
                        tick=query.get("tick"), occurrence_id=query.get("id"), step_id=query.get("step_id"))
                if TemporalReadKey.from_snapshot(capture) != key:
                    raise ValueError("Retain the exact normalized read identity.")
                captures[key] = capture

            for key in initial_keys:
                collect(key)
            while True:
                charge_nodes()
                plan = CanonicalReadPlan(captures.values())
                try:
                    result = plan.evaluate(operation)
                    break
                except MissingTemporalRead as missing:
                    if missing.key in captures:
                        raise ValueError("The collector failed to provide its captured read.")
                    collect(missing.key)
                    # A growing input graph invalidates any completed region
                    # prefix. Only the newly complete plan may be aggregated.
            if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
                raise CgsError(409, "STALE_WIKI", "The shared temporal inputs changed during collection.")
            snapshot = plan.snapshot()
            retain_output(snapshot)
            return result, snapshot
