import json
from unittest.mock import patch

from django.test import TestCase, override_settings

from .compact_output import compact_reading, compact_record
from .models import AuthoringRecord
from .test_contracts import content
from . import test_workflow


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1",
                          "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard"})
class IncrementalReconciliationWorkflowTests(TestCase):
    setUp = test_workflow.AuthoringWorkflowTests.setUp
    post = test_workflow.AuthoringWorkflowTests.post
    session = test_workflow.AuthoringWorkflowTests.session
    start = test_workflow.AuthoringWorkflowTests.start
    drain = test_workflow.AuthoringWorkflowTests.drain
    complete = test_workflow.AuthoringWorkflowTests.complete
    earlier_rows = staticmethod(test_workflow.AuthoringWorkflowTests.earlier_rows)
    evidence_handles = staticmethod(test_workflow.AuthoringWorkflowTests.evidence_handles)

    def test_incremental_reconciliation_holds_frozen_changes_but_keeps_independent_grounded_work(self):
        session, _ = self.session(self.world_id)
        path = f"/sessions/{session}"
        observations = {
            "Dock bell": "The Dock bell sounded.", "Cedar gate": "The Cedar gate opened.",
            "River boat": "The River boat departed.", "Golden lamp": "The Golden lamp burned.",
            "Blue tower": "The Blue tower closed.", "Silver clock": "The Silver clock stopped.",
            "Marble hall": "The Marble hall emptied.", "Iron bridge": "The Iron bridge shook.",
        }
        corrections = {"Dock bell": "The Dock bell sounded twice.",
                       "Cedar gate": "The Cedar gate opened after the bell sounded twice."}
        first_source = self.post(path + "/sources", {
            "label": "Observations", "kind": "transcript", "text": " ".join(observations.values()),
        })
        self.assertEqual(first_source.status_code, 201)
        source = first_source.data["id"]
        reconciliation_requests = []
        attempted = {}

        def model(token, name, instructions, data, **kwargs):
            supplied = json.loads(data)
            self.assertNotIn("reading_basis", supplied)
            if "original" in supplied:
                texts = {title: quote for title, quote in {**observations, **corrections}.items()
                         if quote in supplied["original"]}
                # The clarification can coexist with earlier observations of
                # the same exact IDs. Extract only passages in this input.
                texts.update({title: quote for title, quote in observations.items()
                              if quote in supplied["original"]})
                output = {"readings": [compact_reading({
                    "key": str(index), **content(title, kind="event"), "description": quote,
                    "evidence": [{"quote": quote, "relation": "supports"}],
                }) for index, (title, quote) in enumerate(texts.items())],
                          "coverage": "checked", "unresolved": [], "limits": []}
            elif instructions.startswith("Derive ideas and context"):
                output = {"connections": [], "feedback": [], "unresolved": [], "limitations": []}
            elif "proposals" in supplied:
                self.assertTrue(supplied["incremental_scope"]["active"])
                reconciliation_requests.append(supplied["incremental_scope"])
                keys = {row["title"]: row["key"] for row in supplied["proposals"]}
                attempted["allowed"] = {"from": keys["Dock bell"], "link": {
                    "relation": "before", "target": keys["Cedar gate"], "role": "", "qualifier": ""}}
                attempted["merge"] = {"from": keys["Blue tower"], "to": keys["Silver clock"],
                                      "reason": "Try to combine unrelated earlier proposals."}
                attempted["link"] = {"from": keys["Marble hall"], "link": {
                    "relation": "related_to", "target": keys["Iron bridge"], "role": "", "qualifier": ""}}
                output = {"identity_merges": [attempted["merge"]],
                          "additional_links": [attempted["allowed"], attempted["link"]],
                          "joint_groups": [], "feedback": [], "unresolved": [], "limitations": [],
                          "resynthesis_required": False, "resynthesis_reason": ""}
            else:
                by_title = {}
                for reading in supplied["readings"]:
                    by_title.setdefault(reading["title"], []).append(reading)
                earlier = {row["title"]: row for row in self.earlier_rows(supplied)}
                output = {"records": [], "feedback": [], "unresolved": [], "limitations": []}
                if "earlier_proposals" in supplied:
                    output.update(revisions=[], augmentations=[])
                for index, (title, rows) in enumerate(by_title.items()):
                    grounding = {"reading_ids": [row["key"] for row in rows],
                                 "evidence_ids": self.evidence_handles(rows, supplied)}
                    if title in earlier:
                        self.assertIn(title, corrections)
                        output["revisions"].append({
                            "target": earlier[title]["key"], "kind": "event", **grounding,
                            "reason": "The clarification gives more precise occurrence details.",
                            "changes": {"description": corrections[title]},
                        })
                    else:
                        output["records"].append(compact_record({
                            "key": f"candidate-{index}", **content(title, kind="event"),
                            "description": rows[0]["description"], "operation": "create", **grounding,
                        }))
            return json.dumps(output), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        first = self.complete(self.start(session, source), model)
        basis = first.regions.get(stage="synthesize").result["candidate_checkpoint"]
        self.assertEqual(len(basis["records"]), 8)
        self.assertEqual(set(basis["reading_basis"]), set(basis["reading_ids"]))
        correction_source = self.post(path + "/sources", {
            "label": "Clarification", "kind": "clarification", "text": " ".join(corrections.values()),
        })
        self.assertEqual(correction_source.status_code, 201)
        response = self.post(path + "/runs", {
            "connection_id": str(self.connection.pk), "model": "test-model", "method": "selective",
            "source_ids": [source, correction_source.data["id"]], "allow_provider": True,
            "include_workspace": True, "include_wiki": True, "reuse_completed_reads": True,
        })
        self.assertEqual(response.status_code, 202, response.data)
        second = self.complete(response.data["run_id"], model)
        self.assertEqual(len(reconciliation_requests), 1)
        self.assertEqual(second.report["scope_history"][-1]["mode"], "incremental")
        self.assertEqual(second.report["mapping_coverage_status"], "requires_review")
        final = second.regions.get(stage="reconcile").result["candidate_checkpoint"]
        self.assertEqual(set(final["reading_basis"]), set(final["reading_ids"]))
        self.assertEqual(second.proposals.count(), 8)
        self.assertEqual(second.report["unmapped_readings"], [])
        self.assertEqual(first.regions.get(stage="synthesize").result["candidate_checkpoint"], basis)
        old = {row["title"]: row for row in basis["records"]}
        current = {row["title"]: row for row in final["records"]}
        self.assertEqual(set(current), set(old))
        for title in old.keys() - corrections.keys():
            self.assertEqual(current[title], old[title])
        for title, quote in corrections.items():
            self.assertEqual(current[title]["description"], quote)
            self.assertEqual(current[title]["key"], old[title]["key"])
            self.assertTrue(set(old[title]["evidence_ids"]) < set(current[title]["evidence_ids"]))
            proposal = second.proposals.get(payload__title=title)
            self.assertEqual({anchor["quote"] for anchor in proposal.evidence}, {observations[title], quote})
        self.assertIn(attempted["allowed"]["link"], current["Dock bell"]["links"])
        held = {row["code"]: row for row in second.report["recovery_reconciliation_held"]}
        self.assertEqual(set(held), {"checkpoint_merge_outside_scope", "checkpoint_link_outside_scope"})
        self.assertEqual(held["checkpoint_merge_outside_scope"]["request"], attempted["merge"])
        self.assertEqual(held["checkpoint_link_outside_scope"]["request"], attempted["link"])
        self.assertEqual(set(held["checkpoint_merge_outside_scope"]["reference_titles"].values()),
                         {"Blue tower", "Silver clock"})
        self.assertEqual(final["recovery_reconciliation_held"], second.report["recovery_reconciliation_held"])
        reopened = self.client.get("/api/v1/authoring" + path + "/runs/" + str(second.pk))
        self.assertEqual(reopened.status_code, 200, reopened.data)
        self.assertEqual(reopened.data["report"]["recovery_reconciliation_held"],
                         second.report["recovery_reconciliation_held"])
        self.assertFalse(AuthoringRecord.objects.exists())
