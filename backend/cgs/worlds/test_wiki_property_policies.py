from copy import deepcopy
from decimal import Decimal

from django.test import SimpleTestCase

from .test_wiki_expressions import call, literal
from .wiki_expressions import InvalidExpression
from .wiki_property_policies import PropertyPolicy, property_policy, resolve_property_sources


def reading(value=None, *, state=None):
    return {"state": state or ("missing" if value is None else "value"),
        "value": None if value is None else {"kind": "quantity", "decimal": value, "unit": "scalar"},
        "evidence": []}


class PropertyPolicyTests(SimpleTestCase):
    policy = PropertyPolicy(5, "linked_sources_v1", ("species",), "none")

    def resolve(self, direct, parents, *, policy=None, finalize=None):
        return resolve_property_sources("subject", policy or self.policy,
            lambda identity: direct[identity],
            lambda identity, fields: {"state": "value", "parents": parents.get(identity, []), "evidence": []},
            finalize=finalize)

    def test_direct_value_wins_without_reading_unselected_sources(self):
        def forbidden(*args):
            self.fail("A direct value does not require inherited sources.")
        result, nodes = resolve_property_sources("subject", self.policy, lambda identity: reading("3"), forbidden)
        self.assertEqual(result["value"]["decimal"], "3")
        self.assertEqual(set(nodes), {"subject"})
        self.assertEqual(nodes["subject"]["raw"], nodes["subject"]["effective"])

    def test_peer_values_compare_numerically_and_keep_conflicts(self):
        direct = {"subject": reading(), "first": reading("2"), "second": reading("2.0")}
        parents = {"subject": ["first", "second"]}
        self.assertEqual(self.resolve(direct, parents)[0]["state"], "value")
        direct["second"] = reading("3")
        result, nodes = self.resolve(direct, parents)
        self.assertEqual(result["state"], "conflict")
        self.assertIsNone(result["value"])
        self.assertEqual(nodes["subject"]["parents"], ["first", "second"])

    def test_unknown_direct_or_relationship_is_not_an_absence(self):
        direct = {"subject": reading(state="undetermined"), "parent": reading("2")}
        result, nodes = self.resolve(direct, {"subject": ["parent"]})
        self.assertEqual(result["state"], "undetermined")
        self.assertEqual(set(nodes), {"subject"})
        result, _ = resolve_property_sources("subject", self.policy, lambda identity: reading(),
            lambda identity, fields: {"state": "undetermined", "evidence": []})
        self.assertEqual(result["code"], "PROPERTY_SOURCE_RELATIONSHIPS_UNRESOLVED")

    def test_missing_peer_coefficient_is_not_a_nonapplicable_source(self):
        direct = {"subject": reading(), "known": reading("0"), "other": reading()}
        parents = {"subject": ["known", "other"]}
        result, _ = self.resolve(direct, parents)
        self.assertEqual(result["state"], "undetermined")
        self.assertIsNone(result["value"])
        direct["other"] = reading(state="absent")
        result, _ = self.resolve(direct, parents)
        self.assertEqual(result["state"], "value")
        self.assertEqual(result["value"]["decimal"], "0")

    def test_cycle_and_source_limit_remain_unfinished(self):
        result, _ = self.resolve({"subject": reading(), "parent": reading()},
            {"subject": ["parent"], "parent": ["subject"]})
        self.assertEqual(result["state"], "undetermined")
        self.assertIn("PROPERTY_SOURCE_CYCLE", result["causes"])
        result, _ = resolve_property_sources("subject", self.policy, lambda identity: reading(),
            lambda identity, fields: {"state": "value", "parents": [str(i) for i in range(129)]})
        self.assertEqual(result["code"], "PROPERTY_SOURCE_SCOPE_UNFINISHED")

    def test_each_sources_effective_value_precedes_the_receivers_local_transform(self):
        policy = PropertyPolicy(5, "linked_sources_v1", ("species",), "ordered_v1")
        direct = {"subject": reading(), "parent": reading("2")}
        original = deepcopy(direct)
        def transform(identity, baseline):
            value = deepcopy(baseline)
            value["value"]["decimal"] = str(Decimal(value["value"]["decimal"]) * Decimal("0.5"))
            return value
        result, nodes = self.resolve(direct, {"subject": ["parent"]}, policy=policy, finalize=transform)
        self.assertEqual(Decimal(result["value"]["decimal"]), Decimal("0.5"))
        self.assertEqual(nodes["parent"]["raw"]["value"]["decimal"], "2")
        self.assertEqual(Decimal(nodes["subject"]["baseline"]["value"]["decimal"]), Decimal("1"))
        self.assertEqual(direct, original)
        with self.assertRaises(InvalidExpression):
            self.resolve(direct, {"subject": ["parent"]}, policy=policy)

    def test_old_none_and_explicit_versioned_policy_keep_distinct_meanings(self):
        old = {"purpose": "property", "expression": call("O01", inheritance=literal("text", value="none"))}
        self.assertEqual(property_policy(old), PropertyPolicy(1, "none", (), "none"))
        new = {"purpose": "property", "format_version": 5, "expression": call("O01",
            kinds=literal("collection", members=[]), unit=literal("text", value="scalar"),
            unit_label=literal("text", value="coefficient"), inheritance=literal("text", value="linked_sources_v1"),
            inheritance_fields=literal("collection", members=[{"kind": "text", "value": "species"}]),
            source_precedence=literal("text", value="own_then_peers"), modifiers=literal("text", value="none"))}
        self.assertEqual(property_policy(new), self.policy)
        new["expression"]["bindings"]["inheritance_fields"]["value"]["members"].append({"kind": "text", "value": "species"})
        with self.assertRaises(InvalidExpression):
            property_policy(new)
        self.assertEqual(property_policy(old).inheritance, "none")
