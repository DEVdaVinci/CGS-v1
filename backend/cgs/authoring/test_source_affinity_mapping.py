import json
from unittest.mock import patch

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from types import SimpleNamespace

from .analysis import reading_references, region_request, run_readings, synthesis_readings
from .compact_output import compact_reading, compact_record
from .compact_transport import pack_output, unpack_partition_context
from .contracts import ContractError
from .models import AuthoringRun
from .test_contracts import content
from .test_inference_budget import BudgetFixture


class SourceAffinityOrderTests(SimpleTestCase):
    def test_pinned_order_preserves_scope_and_rejects_stale_membership(self):
        readings = [{"key": "a"}, {"key": "b"}, {"key": "c"}]
        run = SimpleNamespace(report={"incremental_active": True, "synthesis_scope_ids": ["a", "c"],
                                      "source_affinity_order": ["c", "a"]})
        self.assertEqual([r["key"] for r in synthesis_readings(run, readings)], ["c", "a"])
        run.report["source_affinity_order"] = ["b", "a"]
        with self.assertRaises(ContractError):
            synthesis_readings(run, readings)


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED": "1", "CGS_AUTHORING_SOURCE_WORKERS": "1"})
class SourceAffinityWorkflowTests(BudgetFixture, TransactionTestCase):
    def test_affinity_initial_partition_order_retains_ordinary_prior_candidates(self):
        session, source = self.session(self.world_id)
        path = f"/sessions/{session}"
        options = {"model": "test-model", "method": "selective", "source_ids": [source], "include_workspace": False,
                   "include_wiki": False, "synthesis_transport": "packed", "experimental_optimizations": True,
                   "source_affinity_mapping": True}
        self.assertEqual(self.post(path + "/analysis-preflight", {**options, "seeded_parallel_mapping": True}).status_code, 400)
        preview = self.post(path + "/analysis-preflight", options)
        self.assertEqual(preview.status_code, 200, preview.data)
        response = self.post(path + "/runs", {**options, "connection_id": str(self.connection.pk), "allow_provider": True,
            "preflight_token": preview.data["token"], "token_budget": 1000000})
        self.assertEqual(response.status_code, 202, response.data)
        run = AuthoringRun.objects.get(pk=response.data["run_id"])
        self.assertTrue(run.report["source_affinity_mapping"])

        def source_reader(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            records = [compact_reading({"key": f"visit{n}", **content(f"Visit {n}", kind="event"),
                "description": "Ada visits Jo.", "evidence": [{"quote": "Ada visits Jo.", "relation": "supports"}]})
                for n in range(18)]
            return json.dumps({"readings": records, "coverage": "partial", "unresolved": [], "limits": ["Open arrangement."]}), {
                "input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        for _ in range(6):
            if run.regions.filter(stage="partition").exists():
                break
            self.one_step(run, source_reader)
            self.assertEqual(run.state, "queued", run.error_code)
        layout = run.report["source_affinity_layout"]
        raw = run_readings(run)
        self.assertGreater(len(layout), 1)
        self.assertEqual(set(k for batch in layout for k in batch), {row["key"] for row in raw})
        self.assertEqual(sum(map(len, layout)), len(raw))
        _, handles, _, _ = reading_references(raw)
        first, second = list(run.regions.filter(stage="partition").order_by("ordinal")[:2])
        context = unpack_partition_context(json.loads(region_request(first, run)[1]))
        self.assertEqual([row["key"] for row in context["readings"]], [handles[key] for key in layout[0]])

        def map_first(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            context = unpack_partition_context(json.loads(data))
            draft = compact_record({"key": "visit", **content("Visit", kind="event"), "description": "Ada visits Jo.",
                "reading_ids": [row["key"] for row in context["readings"]], "evidence_ids": [],
                "operation": "create", "target": "", "group": "", "requires": []})
            return json.dumps(pack_output({"records": [draft], "augmentations": [], "revisions": [], "confirmations": [],
                "feedback": [], "unresolved": [], "limitations": [], "context_requests": []}, support_kinds={})), {
                "input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        self.one_step(run, map_first).assert_called_once()
        self.assertEqual(run.state, "queued", run.error_code)
        context = unpack_partition_context(json.loads(region_request(second, run)[1]))
        self.assertEqual([row["key"] for row in context["readings"]], [handles[key] for key in layout[1]])
        self.assertTrue(context["earlier_proposals"]["index"]["rows"])
