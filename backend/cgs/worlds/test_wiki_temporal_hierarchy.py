from copy import deepcopy
from unittest import TestCase

from django.db import transaction
from django.test import TransactionTestCase, override_settings

from cgs.api import CgsError
from . import test_wiki as fixtures
from .models import WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary, WikiEvent, WikiWorld
from .wiki import check_hierarchies
from .wiki_temporal import ZERO, SharedPlacement, UpperBound
from .wiki_temporal_hierarchy import TemporalEdge, assess_hierarchy, capture_hierarchy, replay_hierarchy
from .wiki_temporal_reads import QUERY
from .wiki_temporal_source import proposed_temporal_source
from .wiki_temporal_writes import record_canonical_history


def edge(identity, source, target, *terms):
    return TemporalEdge(identity, source, target, terms, (identity,))


class TemporalHierarchyKernelTests(TestCase):
    def test_opposite_sides_of_the_same_occurrence_never_form_a_cycle(self):
        graph = SharedPlacement([QUERY, "o"])
        edges = [edge("a-b", "a", "b", UpperBound(QUERY, "o", -1)),
                 edge("b-a", "b", "a", UpperBound("o", QUERY, 0))]
        self.assertEqual(assess_hierarchy(graph, edges, ["a"])["state"], "acyclic")

    def test_distinct_events_keep_possible_certain_and_impossible_cycles_distinct(self):
        terms = [edge("a-b", "a", "b", UpperBound(QUERY, "o", -1)),
                 edge("b-a", "b", "a", UpperBound("e", QUERY, 0))]
        result = assess_hierarchy(SharedPlacement([QUERY, "o", "e"]), terms, ["a"])
        self.assertEqual(result["state"], "possible_cycle")
        self.assertEqual(result["cycles"][0]["state"], "possible")
        known = SharedPlacement([QUERY, "o", "e"], [UpperBound("e", ZERO, 5), UpperBound(ZERO, "e", -5),
            UpperBound("o", ZERO, 10), UpperBound(ZERO, "o", -10)])
        self.assertEqual(assess_hierarchy(known, terms, ["a"])["state"], "certain_cycle")
        after = SharedPlacement([QUERY, "o", "e"], [UpperBound("o", "e", 0)])
        self.assertEqual(assess_hierarchy(after, terms, ["a"])["state"], "acyclic")

    def test_union_of_conditional_cycles_can_be_certain_and_inconsistent_base_is_not_vacuous(self):
        graph = SharedPlacement([QUERY, "o"])
        edges = [edge("ab", "a", "b", UpperBound("o", ZERO, 4)), edge("ba", "b", "a"),
                 edge("ac", "a", "c", UpperBound(ZERO, "o", -5)), edge("ca", "c", "a")]
        report = assess_hierarchy(graph, edges, ["a"])
        self.assertEqual(report["state"], "certain_cycle")
        self.assertEqual({row["state"] for row in report["cycles"]}, {"possible"})
        bad = SharedPlacement([QUERY, "o"], [UpperBound("o", ZERO, -1, ("bad-bound",))])
        report = assess_hierarchy(bad, edges, ["a"])
        self.assertEqual(report["state"], "conflict")
        self.assertIn("bad-bound", report["evidence"])


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalHierarchyStorageTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def corpus(self):
        self.a, self.b = self.entry("Court"), self.entry("Hall")
        self.source = self.entry("Canonical containment account", "source")
        self.old = self.fact(self.a, "located_in", self.b)
        self.o, self.e = [self.apply({"op": "record_event", "name": name, "date_precision": "unknown", "tick": None})
                          for name in ("Reorganization", "Other start")]
        self.wiki = WikiWorld.objects.get(pk=self.world)
        self.basis = {"basis": "world_authored_canon", "source_id": self.source, "intent": "canonical_history",
                      "persistence": "standing", "field": "located_in"}
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            record_canonical_history(self.wiki, {**self.basis, "declaration": "end", "entry_id": self.a,
                "value": self.b, "event_id": self.o, "end_assertion_id": self.old})
            self.reverse, _ = record_canonical_history(self.wiki, {**self.basis, "declaration": "value", "entry_id": self.b,
                "value": self.a, "event_id": self.o})
            self.edit += 1
            self.wiki.edit_counter = self.edit
            self.wiki.save(update_fields=["edit_counter"])

    def test_saved_shared_boundary_is_acyclic_and_replay_survives_a_later_correction(self):
        self.corpus()
        report, captured = capture_hierarchy(self.wiki, "located_in", [self.a, self.b])
        self.assertEqual(report["state"], "acyclic")
        check_hierarchies(self.wiki, {(self.a, "located_in"), (self.b, "located_in")})
        self.assertEqual(replay_hierarchy(deepcopy(captured)), report)
        WikiAssertion.objects.filter(pk=self.reverse).update(opened_by_id=self.e)
        current, _ = capture_hierarchy(self.wiki, "located_in", [self.a, self.b])
        self.assertEqual(current["state"], "possible_cycle")
        self.assertEqual(replay_hierarchy(captured), report)
        self.assertEqual(captured["source_edit"], self.edit)
        self.assertTrue(captured["boundaries"] and captured["anchors"] and captured["events"])

    def test_ordinary_writer_rejects_a_possible_joint_cycle_without_partial_canon(self):
        self.corpus()
        WikiAssertion.objects.filter(pk=self.reverse).update(opened_by_id=self.e)
        before = list(WikiAssertion.objects.values())
        response = self.post({"op": "record_fact", "entry_id": self.a, "field": "located_in", "value": self.b,
                              "from_tick": 0, "until_tick": 1})
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["field_errors"][0]["code"], "RELATIONSHIP_CYCLE")
        self.assertIn("could", response.json()["field_errors"][0]["message"])
        self.assertEqual(list(WikiAssertion.objects.values()), before)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
