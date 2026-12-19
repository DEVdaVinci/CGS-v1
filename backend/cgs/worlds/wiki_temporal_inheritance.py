"""In-memory W1 default precedence inside shared temporal activation regions."""

from dataclasses import dataclass
from types import SimpleNamespace
import json

from .wiki_records import _direct_values, _inherit, definition_roots
from .wiki_schema import ACTORS, DEFINITIONS, FIELDS
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_regions import RegionalValue, evaluate_regions
from .wiki_temporal_slots import StandingRecord
from .wiki_work_budget import charge_nodes


PRECEDENCE_PROFILE = "cgs.recorded-default-precedence.v1"
MAX_INVENTORY_FACTS = 256
MAX_INVENTORY_ENTRIES = 128


@dataclass(frozen=True)
class InheritedFact:
    entry_id: str
    field: str
    qualifier_id: str | None
    unit: str | None
    standing: bool
    record: StandingRecord
    unit_pin: tuple | None = None

    def proxy(self):
        return SimpleNamespace(pk=self.record.identity, entry_id=self.entry_id, field=self.field,
            qualifier_id=self.qualifier_id, value=json.loads(self.record.value_json), recorded_unit=self.unit)


class _ActiveInheritanceCycle(Exception):
    pass


def prepare_inherited_inventory(subject_id, field, facts, entry_kinds, coverage,
                                 *, qualifier_id=None, member_value=None, field_catalog=FIELDS,
                                 actor_kinds=ACTORS, definition_kinds=DEFINITIONS, lookup_search=False):
    """Evaluate one scalar/member with authorized, guarded coverage callbacks.

    ``coverage(frame, purpose, entry_id, field, qualifier, member, fact)`` returns
    a tuple of permitted evidence when established, or None when unestablished.
    Purposes are standing_value, own_absence, and parent_collection. Numeric
    declarations remain positive roots. An empty inventory never creates an
    absence or all-member completeness certificate.

    lookup_search is a private candidate-search mode for a named O07 lookup.
    It may inspect past an unproved negative own-field lookup, but cannot
    bypass an uncertain positive/override, standing persistence or parent
    configuration. An empty search still requires the caller's certificate;
    it establishes no canonical absence and supplies no reusable coverage.
    """
    if field not in field_catalog or subject_id not in entry_kinds or not callable(coverage):
        raise ValueError("Choose an authorized typed inventory and coverage resolver.")
    if len(entry_kinds) > MAX_INVENTORY_ENTRIES:
        raise TemporalProfileExceeded("inheritance entries")
    grouped, pins, count = {}, {}, 0
    for fact in facts:
        charge_nodes()
        count += 1
        if count > MAX_INVENTORY_FACTS:
            raise TemporalProfileExceeded("inheritance facts")
        if not isinstance(fact, InheritedFact) or fact.entry_id not in entry_kinds:
            raise ValueError("Every fact must belong to the authorized inventory.")
        grouped.setdefault(fact.entry_id, []).append(fact)
        if fact.unit_pin is not None:
            pins[fact.record.identity] = fact.unit_pin
    desired = (field, qualifier_id, member_value if field_catalog[field].many else None)

    def evaluate(frame):
        cache, visiting, evidence = {}, set(), set()

        def established(purpose, identity, key, qualifier=None, member=None, fact=None):
            refs = coverage(frame, purpose, identity, key, qualifier, member, fact)
            if refs is None:
                return False
            evidence.update(refs)
            return True

        def active(fact):
            if not frame.active(fact.record):
                return False
            evidence.update(fact.record.evidence)
            return True

        def read(identity):
            charge_nodes()
            if identity in cache:
                return cache[identity]
            if identity not in entry_kinds:
                return {}, True
            if identity in visiting:
                raise _ActiveInheritanceCycle()
            if len(visiting) >= MAX_INVENTORY_ENTRIES:
                raise TemporalProfileExceeded("inheritance depth")
            visiting.add(identity)
            own, own_unknown = [], False
            for fact in grouped.get(identity, ()):
                if fact.field == field and fact.qualifier_id == qualifier_id:
                    proxy = fact.proxy()
                    if (not field_catalog[field].many or proxy.value == member_value) and active(fact):
                        if fact.standing and not established("standing_value", identity, field, qualifier_id, member_value, fact):
                            own_unknown = True
                        else:
                            own.append(proxy)
            if own or own_unknown:
                result = _direct_values(own, field_catalog), own_unknown
            elif not established("own_absence", identity, field, qualifier_id, member_value) and not lookup_search:
                result = {}, True
            elif not field_catalog[field].inherited or entry_kinds[identity] not in (*actor_kinds, *definition_kinds):
                result = {}, False
            else:
                parent_fields = ("inherits_from",) if entry_kinds[identity] in definition_kinds else ("character_class", "species", "extra_class")
                if not all(established("parent_collection", identity, key) for key in parent_fields):
                    result = {}, True
                else:
                    links, uncertain, uncertain_fields = [], False, set()
                    for fact in grouped.get(identity, ()):
                        if fact.field in parent_fields and active(fact):
                            if fact.standing and not established("standing_value", identity, fact.field, fact.qualifier_id,
                                    fact.proxy().value if field_catalog[fact.field].many else None, fact):
                                uncertain = True
                                uncertain_fields.add(fact.field)
                            else:
                                links.append(fact.proxy())
                    if entry_kinds[identity] not in definition_kinds:
                        for key in ("character_class", "species"):
                            if key in uncertain_fields:
                                links = [proxy for proxy in links if proxy.field != key]
                            elif len({proxy.value for proxy in links if proxy.field == key}) > 1:
                                uncertain = True
                    parents = ({proxy.value for proxy in links} if entry_kinds[identity] in definition_kinds
                               else definition_roots(entry_kinds[identity], identity, links, definition_kinds))
                    inherited = [read(parent) for parent in sorted(parents)]
                    result = _inherit({}, (values for values, _ in inherited), field_catalog), uncertain or any(unknown for _, unknown in inherited)
            visiting.remove(identity)
            cache[identity] = result
            return result

        try:
            slots, unknown = read(subject_id)
        except _ActiveInheritanceCycle:
            return RegionalValue("conflict", evidence=tuple(sorted(evidence)))
        candidates = slots.get(desired, set())
        values = {(value, unit) for value, unit, _, _ in candidates}
        if len(values) > 1:
            return RegionalValue("conflict", evidence=tuple(sorted(evidence)))
        if unknown:
            return RegionalValue("undetermined", evidence=tuple(sorted(evidence)))
        if not values:
            return RegionalValue("absent", evidence=tuple(sorted(evidence)), details={"search_disposition": "searched_no_match"} if lookup_search else None)
        value, unit = next(iter(values))
        packet = {"value": value, "unit": unit}
        if any(identity in pins for _, _, _, identity in candidates):
            selected = {pins.get(identity, (None, False, None)) for _, _, _, identity in candidates}
            packet["unit_pins"] = [{"unit_version": version, "unit_is_intrinsic": intrinsic, "unit_label": label}
                for version, intrinsic, label in sorted(selected, key=lambda pin: (pin[0] or "", pin[1], pin[2] or ""))]
        return RegionalValue.known(packet, tuple(sorted(evidence)))

    return evaluate


def evaluate_inherited_inventory(graph, subject_id, field, facts, entry_kinds, coverage,
                                 *, qualifier_id=None, member_value=None, field_catalog=FIELDS,
                                 actor_kinds=ACTORS, definition_kinds=DEFINITIONS):
    evaluate = prepare_inherited_inventory(subject_id, field, facts, entry_kinds, coverage,
        qualifier_id=qualifier_id, member_value=member_value, field_catalog=field_catalog,
        actor_kinds=actor_kinds, definition_kinds=definition_kinds)
    return evaluate_regions(graph, evaluate)
