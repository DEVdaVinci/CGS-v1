import json
from unittest.mock import patch

from django.test import TestCase, override_settings

from . import test_workflow
from .compact_output import compact_reading, compact_record
from .contracts import ContractError, validate_graph
from .models import AuthoringRun
from .test_contracts import content


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1", "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard",
                          "CGS_AUTHORING_SCOPED_RESYNTHESIS_ENABLED": "1"})
class StructuralReconciliationWorkflowTests(TestCase):
    setUp = test_workflow.AuthoringWorkflowTests.setUp
    post = test_workflow.AuthoringWorkflowTests.post
    session = test_workflow.AuthoringWorkflowTests.session
    start = test_workflow.AuthoringWorkflowTests.start
    drain = test_workflow.AuthoringWorkflowTests.drain
    complete = test_workflow.AuthoringWorkflowTests.complete
    earlier_rows = staticmethod(test_workflow.AuthoringWorkflowTests.earlier_rows)
    evidence_handles = staticmethod(test_workflow.AuthoringWorkflowTests.evidence_handles)

    def structural_case(self, repair):
        session, _ = self.session(self.world_id)
        quote = "In the presentation, the audience expects the bell to ring before its depicted ringing."
        observations = {f"Event {index}": f"The tower bell sounded {index}." for index in range(8)}
        source = self.post(f"/sessions/{session}/sources", {"label": "Synthetic structure", "kind": "transcript",
            "text": " ".join([quote, *observations.values()])})
        self.assertEqual(source.status_code, 201, source.data)
        stages = []

        def model(token, name, instructions, data, **kwargs):
            submitted = json.loads(data)
            if "original" in submitted:
                rows = [("Bell event", "event", quote, "world"), ("Audience expectation", "audience", quote, "presentation")]
                rows.extend((title, "event", text, "world") for title, text in observations.items())
                result = {"readings": [compact_reading({"key": str(index), **content(title, kind=kind),
                    "description": text, "time": {**content(title, kind=kind)["time"], "domain": domain},
                    "evidence": [{"quote": text, "relation": "supports"}]})
                    for index, (title, kind, text, domain) in enumerate(rows)],
                    "coverage": "checked", "unresolved": [], "limits": []}
            elif "proposals" in submitted:
                stages.append("reconcile")
                if repair:
                    self.assertNotIn("structural_review", submitted)
                else:
                    self.assertEqual(len(submitted["structural_review"]["findings"]), 1)
                    self.assertIn("incompatible_order_domains", submitted["structural_review"]["findings"][0]["contract_errors"])
                result = {"identity_merges": [], "additional_links": [], "joint_groups": [], "feedback": [],
                    "unresolved": [], "limitations": [], "resynthesis_required": False, "resynthesis_reason": "",
                    "resynthesis_scope": {"mode": "none", "origin_reading_ids": [], "reading_ids": [], "candidate_ids": []}}
            else:
                by_title = {}
                for row in submitted["readings"]:
                    by_title.setdefault(row["title"], []).append(row)
                result = {"records": [], "feedback": [], "unresolved": [], "limitations": []}
                if "earlier_proposals" not in submitted:
                    stages.append("synthesize")
                    keys = {title: f"c{index}" for index, title in enumerate(by_title)}
                    for title, readings in by_title.items():
                        first = readings[0]
                        links = [{"relation": "before", "target": keys["Bell event"], "role": "expectation", "qualifier": ""}] if title == "Audience expectation" else []
                        result["records"].append(compact_record({"key": keys[title], **content(title, kind=first["kind"]),
                            "description": first["description"], "time": first["time"], "operation": "create", "links": links,
                            "reading_ids": [row["key"] for row in readings], "evidence_ids": self.evidence_handles(readings, submitted)}))
                else:
                    stages.append("targeted")
                    self.assertEqual(set(by_title), {"Audience expectation", "Bell event"})
                    self.assertIn("incompatible_order_domains", submitted["prior_open_questions"][0]["reason"])
                    result.update(augmentations=[], revisions=[])
                    if repair:
                        earlier = {row["title"]: row for row in self.earlier_rows(submitted)}
                        support = by_title["Audience expectation"]
                        result["revisions"].append({"target": earlier["Audience expectation"]["key"], "kind": "audience",
                            "reading_ids": [row["key"] for row in support], "evidence_ids": self.evidence_handles(support, submitted),
                            "reason": "Preserve presentation timing without imposing a world-time ordering.",
                            "changes": {"links": [{"relation": "related_to", "target": earlier["Bell event"]["key"],
                                "role": "presentation expectation", "qualifier": "Expect the depicted ringing before its presentation."}]}})
            return json.dumps(result), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        run_id = self.start(session, source.data["id"])
        run = AuthoringRun.objects.get(pk=run_id)
        run.report["structural_reconciliation_precheck"] = True
        run.save(update_fields=["report"])
        run = self.complete(run_id, model)
        self.assertEqual(stages, ["synthesize", "targeted", "reconcile"])
        self.assertEqual(len(run.report["structural_repair_requests"]), 1)
        self.assertNotIn("endpoint_repair_requests", run.report)
        proposals = {p.payload["title"]: p for p in run.proposals.all()}
        self.assertEqual(set(proposals), {"Bell event", "Audience expectation", *observations})
        graph = {str(p.record_id): (p.kind, p.payload) for p in proposals.values()}
        self.assertTrue(all(p.payload["description"] == text for title, text in observations.items() for p in [proposals[title]]))
        if repair:
            self.assertNotIn("structural_review", run.report)
            validate_graph(graph)
            self.assertEqual(proposals["Audience expectation"].payload["links"][0]["relation"], "related_to")
        else:
            self.assertEqual(run.report["mapping_coverage_status"], "requires_review")
            self.assertEqual(run.report["context_followup_trace"][-1]["held"][0]["status"], "repeated_request")
            with self.assertRaisesRegex(ContractError, "incompatible_order_domains"):
                validate_graph(graph)

    def test_structural_link_receives_one_targeted_repair_without_global_replanning(self):
        self.structural_case(True)

    def test_unrepaired_structural_link_stays_visible_after_bounded_pass(self):
        self.structural_case(False)
