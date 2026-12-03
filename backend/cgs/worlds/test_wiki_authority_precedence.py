from itertools import combinations, product

from django.test import SimpleTestCase

from .wiki_authority_precedence import effective_clauses


class AuthorityPrecedenceTests(SimpleTestCase):
    def test_dags_agree_with_independently_enumerated_effective_sets(self):
        nodes = tuple("ABCD")
        possible_edges = tuple(combinations(nodes, 2))
        for enabled in product((False, True), repeat=6):
            edges = [(source, target, ()) for (source, target), include in zip(possible_edges, enabled) if include]
            for applicable in product((False, True), repeat=4):
                scope = dict(zip(nodes, applicable))
                answers = []
                for candidate in product((False, True), repeat=4):
                    active = dict(zip(nodes, candidate))
                    if all(active[node] == (scope[node] and not any(active[source] for source, target, _ in edges if target == node)) for node in nodes):
                        answers.append(active)
                self.assertEqual(len(answers), 1)
                actual = effective_clauses(scope, edges)
                self.assertEqual(actual["effective"], answers[0])
                self.assertEqual(actual["cycles"], [])

    def test_displaced_waiver_stops_its_override_and_guarded_priority_can_be_removed(self):
        actual = effective_clauses({"requirement": True, "waiver": True, "withdrawal": True},
            [("waiver", "requirement", ()), ("withdrawal", "waiver", ())])
        self.assertEqual(actual["effective"], {"requirement": True, "waiver": False, "withdrawal": True})
        actual = effective_clauses({"A": True, "B": True, "priority": True, "withdrawal": True},
            [("A", "B", ("priority",)), ("withdrawal", "priority", ())])
        self.assertTrue(actual["effective"]["A"])
        self.assertTrue(actual["effective"]["B"])
        self.assertFalse(actual["effective"]["priority"])

    def test_cycles_keep_independent_answers_and_unknown_guards_are_conditional(self):
        edges = [("A", "B", ("priority",)), ("B", "A", ())]
        actual = effective_clauses({"A": True, "B": True, "priority": True, "independent": True}, edges)
        self.assertTrue(actual["effective"]["independent"])
        self.assertEqual(actual["cycles"], [{"clauses": ["A", "B"], "conditional": False}])
        unknown = effective_clauses({"A": True, "B": True, "priority": None}, edges)
        self.assertEqual(unknown["cycles"], [{"clauses": ["A", "B"], "conditional": True}])
        closed = effective_clauses({"A": True, "B": True, "priority": False}, edges)
        self.assertEqual(closed["effective"], {"A": False, "B": True, "priority": False})
        self.assertEqual(closed["cycles"], [])
