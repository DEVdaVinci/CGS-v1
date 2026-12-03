"""Correlated upper bounds for an identified, untaught issuing instrument.

These choices describe permitted net effects, never a fabricated Definition.
An active adopted record stops selection even when its rights are false.
"""
import json
from hashlib import sha256

from .wiki_authority_definitions import clause_node, literal_ref, literal_text
from .wiki_work_budget import charge_nodes


class NeedOpaqueChoice(Exception):
    def __init__(self, key):
        self.key = key


class InvalidOpaqueAlternative(Exception):
    pass


def _key(*values):
    return json.dumps(values, sort_keys=True, separators=(",", ":"))


def _point(tick):
    if type(tick) is int:
        return ["tick", tick]
    if tick.get("kind") == "tick":
        return ["tick", tick["tick"]]
    return ["position", tick]


def _temporal_name(point):
    from .wiki_temporal_expressions import _point as temporal_point
    return temporal_point({"kind": "tick", "tick": point[1]} if point[0] == "tick" else point[1])


class OpaquePowerBound:
    def __init__(self, orders, choices, *, region=None):
        self.orders, self.choices, self.region = orders, choices, region
        self.calls = []

    def choose(self, *parts):
        charge_nodes()
        key = _key(*parts)
        if key not in self.choices:
            raise NeedOpaqueChoice(key)
        value = self.choices[key]
        if type(value) is not bool:
            raise ValueError("Retain each captured Boolean net-effect choice.")
        return value

    def candidates(self, family, known):
        opaque = [{**row, "_opaque_issuing": True} for row in self.orders.get(family, ())]
        return sorted([*known, *opaque], key=lambda row: row["logical_revision"], reverse=True)

    def point_choice(self, kind, identity, point, *context):
        from .wiki_temporal import UpperBound
        for key in self.choices:
            parts = json.loads(key)
            if (len(parts) != 3 + len(context) or parts[:2] != [kind, identity]
                    or parts[3:] != list(context)):
                continue
            same = parts[2] == point
            if not same and self.region is not None:
                left, right = _temporal_name(parts[2]), _temporal_name(point)
                same = (self.region.test(UpperBound(left, right, 0))
                    and self.region.test(UpperBound(right, left, 0)))
            if same:
                return self.choose(*parts)
        return self.choose(kind, identity, point, *context)

    def active(self, identity, tick):
        active = self.point_choice("active", identity, _point(tick))
        points = []
        for key, value in self.choices.items():
            parts = json.loads(key)
            if len(parts) == 3 and parts[:2] == ["active", identity]:
                points.append((parts[2], value))
        if self.region is not None:
            from .wiki_temporal import UpperBound
            positives = [_temporal_name(point) for point, value in points if value]
            negatives = [_temporal_name(point) for point, value in points if not value]
            for middle in negatives:
                for left in positives:
                    for right in positives:
                        if (self.region.test(UpperBound(left, middle, 0))
                                and self.region.test(UpperBound(middle, right, 0))):
                            raise InvalidOpaqueAlternative("One effective interval cannot exclude an interior shared position.")
            return active
        numeric = [(point[1], value) for point, value in points if point[0] == "tick"]
        positives = [point for point, value in numeric if value]
        if positives and any(not value and min(positives) <= point <= max(positives) for point, value in numeric):
            raise InvalidOpaqueAlternative("One effective interval cannot exclude an interior numeric point.")
        return active

    def value(self, identity, issuer, target_definition, clause, tick, *, permission, need_delegate, enactment_bindings):
        self.calls.append({"id": identity, "issuer": issuer, "target_family": target_definition["family"],
            "clause": clause, "point": _point(tick), "permission": permission,
            "need_delegate": need_delegate, "enactment_bindings": enactment_bindings})
        bindings_key = _key(enactment_bindings)
        # Independent failed adoption can expose a predecessor. Continuing loss
        # is represented by false rights below and can never expose one.
        if not self.choose("adopted", identity, bindings_key) or not self.active(identity, tick):
            return "skip"
        metadata = target_definition["expression"]["bindings"]
        signature = _key(issuer, permission, target_definition["family"], clause,
            literal_ref(metadata["jurisdiction"]), literal_text(metadata["operation"]))
        matches = [json.loads(key)[2] for key, value in self.choices.items()
            if value and json.loads(key)[:2] == ["grant", identity]]
        if len(set(matches)) > 1:
            raise InvalidOpaqueAlternative("One instrument cannot grant incompatible recipient/permission/target scopes.")
        if matches and signature not in matches:
            return False
        if not self.choose("grant", identity, signature):
            return False
        if need_delegate and not self.choose("can_delegate", identity):
            return False
        if not self.point_choice("rights", identity, _point(tick), bindings_key):
            return False
        # A stable clause ID does not establish unchanged original meaning.
        # Keep compatibility separate from the instrument's shared predicate.
        try:
            meaning = clause_node(target_definition, clause)
        except ValueError:
            meaning = {"unavailable_clause": clause, "definition": target_definition}
        meaning_digest = sha256(_key(meaning).encode("utf-8")).hexdigest()
        return self.choose("reference_compatible", identity, target_definition["family"], clause, meaning_digest)
