from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4
import json
import unittest

from .compact_output import expand_reading, expand_record
from .contracts import canonical, grounded_synthesis, SYNTH_RECORD, validate
from .question_materialization import feedback_question_payload, materialize_author_questions


def feedback(**changes):
    return {"route": "P3→P1", "action": "author_clarification",
            "trigger": "The author has left the arrival time open.",
            "resolution": "Ask whether the arrival precedes the meeting.",
            "reading_ids": ["R1"], "requires_recheck": False,
            "reread_reading_ids": [], "reread_question": "", "reread_reason": "none", **changes}


def candidate(key, reading_ids, *, kind="event", **changes):
    return expand_record({"key": key, "kind": kind, "title": "Arrival",
                          "description": "The source describes an arrival.", "commitment": "tentative",
                          "operation": "create", "reading_ids": reading_ids, **changes})


class QuestionMaterializationTests(unittest.TestCase):
    def setUp(self):
        self.records = [candidate("P1", ["R1"]), candidate("P2", ["R2"])]
        self.reading_map = {"R1": {"E1", "E2"}, "R2": {"E2", "E3"}, "R3": {"E4"}}

    def test_exact_grounded_question_is_open_and_deterministic(self):
        item = feedback(reading_ids=["R2", "R1", "R2"])
        before = deepcopy((self.records, item, self.reading_map))
        additions, outcomes = materialize_author_questions(self.records, [item], self.reading_map)
        self.assertEqual(len(additions), 1)
        question = additions[0]
        digest = sha256(canonical(item).encode()).hexdigest()
        self.assertEqual(question["key"], "question:" + digest)
        self.assertEqual(question["kind"], "question")
        self.assertEqual(question["commitment"], "open")
        self.assertEqual(question["reading_ids"], ["R2", "R1"])
        self.assertEqual(question["evidence_ids"], ["E1", "E2", "E3"])
        self.assertIn(item["trigger"], question["description"])
        self.assertIn(item["resolution"], question["description"])
        self.assertEqual(question["operation"], "create")
        self.assertFalse(question["target"])
        self.assertFalse(question["links"])
        self.assertFalse(question["requires"])
        validate(SYNTH_RECORD, question)
        self.assertEqual(outcomes, [{"digest": digest, "reading_ids": ["R2", "R1"],
                                     "status": "created", "candidate_key": question["key"]}])
        self.assertEqual(materialize_author_questions(self.records, [item], self.reading_map), (additions, outcomes))
        self.assertEqual((self.records, item, self.reading_map), before)

    def test_duplicate_feedback_creates_one_question_and_distinct_overlap_is_preserved(self):
        first = feedback()
        second = feedback(trigger="The speaker's identity is unclear.", resolution="Ask who spoke.")
        additions, outcomes = materialize_author_questions(self.records, [first, first, second], self.reading_map)
        self.assertEqual(len(additions), 2)
        self.assertEqual(len(outcomes), 2)
        self.assertNotEqual(additions[0]["key"], additions[1]["key"])
        self.assertEqual([entry["status"] for entry in outcomes], ["created", "created"])
        repeat, statuses = materialize_author_questions([*self.records, additions[0]],
                                                        [first, second], self.reading_map)
        self.assertEqual(repeat, [])
        self.assertEqual([entry["status"] for entry in statuses],
                         ["existing_candidate", "review_possible_question_overlap"])

    def test_unmapped_unknown_empty_or_unverified_sources_are_held(self):
        for item, evidence in (
            (feedback(reading_ids=[]), self.reading_map),
            (feedback(reading_ids=["R99"]), self.reading_map),
            (feedback(reading_ids=["R3"]), self.reading_map),
            (feedback(reading_ids=["R1"]), {**self.reading_map, "R1": set()}),
            (feedback(requires_recheck=True), self.reading_map),
            (feedback(reread_reading_ids=["R1"]), self.reading_map),
        ):
            with self.subTest(item=item):
                additions, outcomes = materialize_author_questions(self.records, [item], evidence)
                self.assertEqual(additions, [])
                self.assertEqual(outcomes[0]["status"], "held_unmapped_or_unresolved_source")
        non_author = feedback(action="context_review")
        self.assertEqual(materialize_author_questions(self.records, [non_author], self.reading_map), ([], []))

    def test_substantive_confirmation_is_a_valid_basis_but_question_alone_is_not(self):
        item = feedback(reading_ids=["R3"])
        additions, outcomes = materialize_author_questions(self.records, [item], self.reading_map,
                                                          confirmations=[{"reading_ids": ["R3"]}])
        self.assertEqual(outcomes[0]["status"], "created")
        self.assertEqual(additions[0]["evidence_ids"], ["E4"])
        pending = [*self.records, candidate("Q0", ["R3"], kind="question")]
        self.assertEqual(materialize_author_questions(pending, [item], self.reading_map)[1][0]["status"],
                         "held_unmapped_or_unresolved_source")

    def test_saved_question_and_collision_prevent_new_candidate(self):
        item = feedback()
        saved = {"id": "saved", "kind": "question",
                 "payload": feedback_question_payload(item, title=item["trigger"])}
        additions, outcomes = materialize_author_questions(self.records, [item], self.reading_map, existing=[saved])
        self.assertEqual(additions, [])
        self.assertEqual(outcomes[0]["status"], "existing_saved_question")
        digest = sha256(canonical(item).encode()).hexdigest()
        records = [*self.records, candidate("question:" + digest, ["R2"])]
        additions, outcomes = materialize_author_questions(records, [item], self.reading_map)
        self.assertEqual(additions, [])
        self.assertEqual(outcomes[0]["status"], "held_candidate_collision")

    def test_record_and_evidence_counts_fail_closed(self):
        full = [candidate(f"P{i}", ["R1"]) for i in range(1000)]
        additions, outcomes = materialize_author_questions(full, [feedback()], self.reading_map)
        self.assertEqual(additions, [])
        self.assertEqual(outcomes[0]["status"], "held_record_limit")
        additions, outcomes = materialize_author_questions(self.records, [feedback()],
                                                           {**self.reading_map, "R1": {f"E{i}" for i in range(5001)}})
        self.assertEqual(additions, [])
        self.assertEqual(outcomes[0]["status"], "held_evidence_limit")

    def test_normal_grounding_preserves_prior_proposals_and_unmapped_residual(self):
        readings = []
        for index, key in enumerate(("R1", "R2", "R3")):
            quote = f"Exact source passage {index}."
            readings.append(expand_reading({
                "key": key, "kind": "event", "title": f"Observation {index}", "description": quote,
                "commitment": "asserted", "evidence": [{"id": f"E{index}", "source_id": "source",
                    "start": index * 100, "end": index * 100 + len(quote), "quote": quote,
                    "relation": "supports", "support_id": f"S{index}"}],
            }))
        reading_map = {row["key"]: {anchor["id"] for anchor in row["evidence"]} for row in readings}
        item = feedback(reading_ids=["R1", "R2"])
        result = {"records": self.records, "feedback": [item], "unresolved": [], "limitations": []}
        run = SimpleNamespace(id=uuid4(), source_ids=["source"])
        previous, old_report = grounded_synthesis(run, json.dumps(result), readings, [])
        additions, outcomes = materialize_author_questions(self.records, [item], reading_map)
        self.assertEqual(outcomes[0]["status"], "created")
        expanded, new_report = grounded_synthesis(run, json.dumps({**result, "records": [*self.records, *additions]}),
                                                 readings, [])
        by_id = {proposal["record_id"]: proposal for proposal in expanded}
        self.assertEqual([by_id[proposal["record_id"]] for proposal in previous], previous)
        self.assertEqual(new_report, old_report)
        self.assertEqual(new_report["unmapped_readings"], ["R3"])
        question = next(proposal for proposal in expanded if proposal["kind"] == "question")
        self.assertEqual(question["payload"]["commitment"], "open")
        self.assertEqual(question["evidence"], [readings[0]["evidence"][0], readings[1]["evidence"][0]])
