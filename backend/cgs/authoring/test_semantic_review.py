from copy import deepcopy
from types import SimpleNamespace

from django.test import SimpleTestCase

from .semantic_review import affected_proposals, ordering_questions


class SemanticReviewTests(SimpleTestCase):
    def test_only_explicit_question_with_distinct_evidence_at_both_ends(self):
        graph = {
            "earlier": {"links": [], "evidence": {"a"}},
            "later": {"links": [{"relation": "after", "target": "earlier"}], "evidence": {"b"}},
            "other": {"links": [{"relation": "before", "target": "earlier"}], "evidence": {"c"}},
        }
        question = {"id": "open", "relation": "related_to", "endpoints": ["later"], "evidence": {"a", "b"}}
        before = deepcopy((graph, question))
        self.assertEqual(ordering_questions(graph, [question]),
                         [{"owner": "later", "link_index": 0, "target": "earlier", "question": "open"}])
        self.assertEqual((graph, question), before)
        for change in ({"endpoints": ["other"]}, {"evidence": {"a"}}, {"relation": "performer"},
                       {"evidence": {"a", "unknown"}}):
            self.assertEqual(ordering_questions(graph, [{**question, **change}]), [])
        self.assertEqual(ordering_questions(graph, [{**question, "endpoints": ["earlier", "later"]}]),
                         ordering_questions(graph, [question]))

    def test_transitive_dependency_and_joint_group_closure(self):
        def row(identity, dependencies=(), links=(), group=""):
            return SimpleNamespace(pk=identity, record_id=identity, dependencies=dependencies, group=group,
                                   payload={"links": [{"target": key} for key in links]})
        rows = [row("a", ["edited"]), row("b", links=["a"], group="joint"),
                row("c", group="joint"), row("d", dependencies=["c", "a"]), row("e", links=["d"]),
                row("unrelated", group="other"), row("other", dependencies=["unrelated"])]
        self.assertEqual({p.pk for p in affected_proposals(rows, {"edited"}, set())}, {"a", "b", "c", "d", "e"})
        self.assertEqual({p.pk for p in affected_proposals(rows, set(), {"joint"})}, {"b", "c", "d", "e"})
