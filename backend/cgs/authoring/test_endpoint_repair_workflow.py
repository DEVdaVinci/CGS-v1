import json
from unittest.mock import patch

from django.test import TestCase, override_settings

from . import test_workflow
from .compact_output import compact_reading, compact_record
from .models import AuthoringRecord
from .test_contracts import content


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1",
                          "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard",
                          "CGS_AUTHORING_SCOPED_RESYNTHESIS_ENABLED": "1",
                          "CGS_AUTHORING_ENDPOINT_NARROW_CONTEXT_ENABLED": "1",
                          "CGS_AUTHORING_SUPPORT_AWARE_BATCHING_ENABLED": "1"})
class EndpointRepairWorkflowTests(TestCase):
    setUp = test_workflow.AuthoringWorkflowTests.setUp
    post = test_workflow.AuthoringWorkflowTests.post
    session = test_workflow.AuthoringWorkflowTests.session
    start = test_workflow.AuthoringWorkflowTests.start
    drain = test_workflow.AuthoringWorkflowTests.drain
    complete = test_workflow.AuthoringWorkflowTests.complete
    earlier_rows = staticmethod(test_workflow.AuthoringWorkflowTests.earlier_rows)
    evidence_handles = staticmethod(test_workflow.AuthoringWorkflowTests.evidence_handles)

    def endpoint_case(self, *, repair):
        session, _ = self.session(self.world_id)
        path = f"/sessions/{session}"
        relation_quote = "Rin promised to help someone whose name was not given."
        observations = {
            "Dock bell": "The Dock bell sounded.", "Cedar gate": "The Cedar gate opened.",
            "River boat": "The River boat departed.", "Golden lamp": "The Golden lamp burned.",
            "Blue tower": "The Blue tower closed.", "Silver clock": "The Silver clock stopped.",
            "Marble hall": "The Marble hall emptied.", "Iron bridge": "The Iron bridge shook.",
        }
        source = self.post(path + "/sources", {"label": "Fixture", "kind": "transcript",
                                               "text": " ".join([relation_quote, *observations.values()])})
        self.assertEqual(source.status_code, 201, source.data)
        requests = []

        def model(token, name, instructions, data, **kwargs):
            submitted = json.loads(data)
            if "original" in submitted:
                rows = [(title, "event", quote) for title, quote in observations.items()
                        if quote in submitted["original"]]
                if relation_quote in submitted["original"]:
                    rows.extend([("Rin", "person", relation_quote), ("Promise of help", "relationship", relation_quote)])
                output = {"readings": [compact_reading({
                    "key": str(index), **content(title, kind=kind), "description": quote,
                    "evidence": [{"quote": quote, "relation": "supports"}],
                }) for index, (title, kind, quote) in enumerate(rows)],
                          "coverage": "checked", "unresolved": [], "limits": []}
            elif "proposals" in submitted:
                requests.append("reconcile")
                output = {"identity_merges": [], "additional_links": [], "joint_groups": [],
                          "feedback": [], "unresolved": [], "limitations": [],
                          "resynthesis_required": False, "resynthesis_reason": "",
                          "resynthesis_scope": {"mode": "none", "origin_reading_ids": [],
                                                "reading_ids": [], "candidate_ids": []}}
            elif instructions.startswith("Derive ideas and context"):
                output = {"connections": [], "feedback": [], "unresolved": [], "limitations": []}
            else:
                by_title = {}
                for row in submitted["readings"]:
                    by_title.setdefault(row["title"], []).append(row)
                output = {"records": [], "feedback": [], "unresolved": [], "limitations": []}
                if "earlier_proposals" not in submitted:
                    requests.append("synthesize")
                    keys = {title: f"c{index}" for index, title in enumerate(by_title)}
                    for title, readings in by_title.items():
                        first = readings[0]
                        output["records"].append(compact_record({
                            "key": keys[title], **content(title, kind=first["kind"]),
                            "description": first["description"], "operation": "create",
                            "reading_ids": [row["key"] for row in readings],
                            "evidence_ids": self.evidence_handles(readings, submitted),
                            "links": [{"relation": "subject", "target": keys["Rin"], "role": "promisor",
                                       "qualifier": "Named party"}] if title == "Promise of help" else [],
                        }))
                else:
                    requests.append("partition")
                    output.update(revisions=[], augmentations=[])
                    self.assertEqual(set(by_title), {"Promise of help"})
                    question = submitted["prior_open_questions"][0]
                    self.assertIn("has no linked object", question["reason"])
                    self.assertIn("represent the open referent", question["reason"])
                    self.assertIn("Do not invent an identity", question["reason"])
                    readings = by_title["Promise of help"]
                    grounding = {"reading_ids": [row["key"] for row in readings],
                                 "evidence_ids": self.evidence_handles(readings, submitted)}
                    self.assertEqual(set(question["reading_ids"]), set(grounding["reading_ids"]))
                    supplied_details = {row["title"] for row in submitted["earlier_proposals"]["details"]}
                    self.assertTrue({"Rin", "Promise of help"} <= supplied_details)
                    self.assertEqual(len(submitted["earlier_proposals"]["index"]["rows"]), len(observations) + 2)
                    if repair:
                        earlier = {row["title"]: row for row in self.earlier_rows(submitted)}
                        output["records"].append(compact_record({
                            "key": "open-recipient", **content("Unidentified recipient", kind="person"),
                            "description": "The recipient is mentioned but unnamed.", "operation": "create",
                            "commitment": "open", "qualifiers": ["Identity not stated."], **grounding,
                        }))
                        output["revisions"].append({
                            "target": earlier["Promise of help"]["key"], "kind": "relationship", **grounding,
                            "reason": "Link the explicitly unnamed recipient without inventing identity.",
                            "changes": {"links": [
                                {"relation": "subject", "target": earlier["Rin"]["key"],
                                 "role": "promisor", "qualifier": "Named party"},
                                {"relation": "object", "target": "open-recipient",
                                 "role": "recipient", "qualifier": "Identity not stated."},
                            ]},
                        })
            return json.dumps(output), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        run_id = self.start(session, source.data["id"])
        with patch.dict("os.environ", {"CGS_AUTHORING_ENDPOINT_NARROW_CONTEXT_ENABLED": "0",
                                      "CGS_AUTHORING_SUPPORT_AWARE_BATCHING_ENABLED": "0"}):
            run = self.complete(run_id, model)
        self.assertEqual(run.report["scoped_resynthesis_contract"], 2)
        self.assertTrue(run.report["endpoint_narrow_context"])
        self.assertTrue(run.report["support_aware_batching"])
        self.assertEqual(requests, ["synthesize", "partition", "reconcile"])
        self.assertEqual([row["mode"] for row in run.report["scope_history"]], ["full", "incremental"])
        initial = run.regions.get(stage="synthesize").result["candidate_checkpoint"]
        final = run.regions.get(stage="reconcile").result["candidate_checkpoint"]
        old = {row["title"]: row for row in initial["records"]}
        new = {row["title"]: row for row in final["records"]}
        for title in observations.keys() | {"Rin"}:
            self.assertEqual(old[title], new[title])
        relationship = run.proposals.get(kind="relationship")
        first_request = run.report["endpoint_repair_requests"][0]
        self.assertEqual(len(run.report["endpoint_repair_requests"]), 1)
        self.assertEqual(set(first_request["reading_ids"]), set(old["Promise of help"]["reading_ids"]))
        delivered = run.regions.get(stage="synthesize").result["context_delivery"]
        self.assertTrue(set(first_request["reading_ids"]) <= set(delivered["reading_ids"]))
        trace = run.report["context_followup_trace"]
        self.assertEqual(trace[0]["decision"], "targeted")
        self.assertEqual(trace[0]["scheduled"], [first_request])
        self.assertEqual(run.proposals.get(payload__title="Rin").record_id.hex,
                         relationship.payload["links"][0]["target"].replace("-", ""))
        if repair:
            self.assertEqual(len(trace), 1)
            self.assertFalse(run.report.get("endpoint_review_findings"))
            self.assertFalse(run.report.get("remaining_context_requests"))
            recipient = run.proposals.get(payload__title="Unidentified recipient")
            self.assertEqual(recipient.payload["commitment"], "open")
            self.assertEqual(recipient.payload["qualifiers"], ["Identity not stated."])
            self.assertEqual({anchor["quote"] for anchor in recipient.evidence}, {relation_quote})
            self.assertEqual(relationship.payload["links"][1], {
                "relation": "object", "target": str(recipient.record_id), "role": "recipient",
                "qualifier": "Identity not stated.",
            })
            self.assertEqual(run.proposals.count(), len(old) + 1)
        else:
            self.assertEqual(len(trace), 2)
            self.assertEqual(trace[-1]["decision"], "held")
            self.assertEqual(trace[-1]["held"][0]["status"], "repeated_request")
            self.assertEqual(trace[-1]["scheduled"], [])
            self.assertEqual(run.report["endpoint_review_findings"][0]["missing_role"], "object")
            self.assertEqual(run.report["remaining_context_requests"], [first_request])
            self.assertEqual(run.report["mapping_coverage_status"], "requires_review")
            self.assertEqual(len(relationship.payload["links"]), 1)
            self.assertEqual(run.proposals.count(), len(old))
        reopened = self.client.get(f"/api/v1/authoring{path}/runs/{run.pk}")
        self.assertEqual(reopened.status_code, 200, reopened.data)
        self.assertEqual(reopened.data["report"]["endpoint_repair_requests"], [first_request])
        self.assertTrue(all(proposal.decision == "pending" for proposal in run.proposals.all()))
        self.assertFalse(AuthoringRecord.objects.exists())

    def test_grounded_open_endpoint_or_single_held_repair_without_broad_regeneration(self):
        for repair in (True, False):
            with self.subTest(repair=repair):
                self.endpoint_case(repair=repair)
