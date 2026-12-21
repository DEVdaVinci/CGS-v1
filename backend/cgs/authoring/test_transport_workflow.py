import json
from unittest.mock import patch

from django.test import TestCase, override_settings

from . import analysis, test_workflow
from .candidate_references import CandidateReferences
from .incremental import reading_basis
from .models import AuthoringRun
from .resynthesis_scope import scoped_reconciliation_schema
from .compact_transport import (
    PROMPT_SCHEMA_INSTRUCTIONS, TRANSPORT_ROW_INSTRUCTIONS,
    expand_prompt_schema, pack_output, transport_output_schema,
    unpack_partition_context,
)


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1"})
class TransportWorkflowTests(TestCase):
    # Share the normal API fixture and mock model without inheriting its tests.
    setUp = test_workflow.AuthoringWorkflowTests.setUp
    post = test_workflow.AuthoringWorkflowTests.post
    session = test_workflow.AuthoringWorkflowTests.session
    start = test_workflow.AuthoringWorkflowTests.start
    drain = test_workflow.AuthoringWorkflowTests.drain
    synthetic_model = staticmethod(test_workflow.AuthoringWorkflowTests.synthetic_model)

    @staticmethod
    def split(readings, source_manifest, **kwargs):
        middle = len(readings) // 2
        return [(0, middle), (middle, len(readings))]

    def run_with_transport(self, session, source, mode, *, invalid_record=None, support_tuples=False,
                           profile=False, feedback_tuples=False, feedback_case=False):
        requests = []
        mock_errors = []

        def model_impl(token, name, instructions, data, **kwargs):
            context = json.loads(data)
            if "original" in context:
                stage = "source"
            elif instructions.startswith("Derive ideas and context"):
                stage = "interpret"
            elif "proposals" in context:
                stage = "reconcile"
            elif "earlier_proposals" in context:
                stage = "partition"
            else:
                stage = "synthesize"
            mapping = stage in ("synthesize", "partition", "reconcile")
            if mapping:
                self.assertIn("Do not interpret or challenge those literal handles as current references", instructions)
            elif stage == "source":
                self.assertNotIn("Earlier prose may contain request-local handles", instructions)
            alternative = mapping and mode != "standard"
            packed = mapping and mode == "packed"
            requests.append({"stage": stage, "instructions": instructions, "input": context})
            if alternative:
                schema = json.loads(instructions.split(PROMPT_SCHEMA_INSTRUCTIONS)[1].split(
                    "\nA preceding attempt", 1)[0])
                ordinary = {"synthesize": analysis.SYNTHESIS_V5, "partition": analysis.COMPACT_PARTITION_V5,
                            "reconcile": analysis.RECONCILIATION_V5}[stage]
                if profile and stage == "reconcile":
                    ordinary = scoped_reconciliation_schema(ordinary)
                expected = transport_output_schema(ordinary, support_tuples=support_tuples and stage == "partition",
                                                   feedback_tuples=feedback_tuples) if packed else ordinary
                self.assertEqual(expand_prompt_schema(schema), json.loads(json.dumps(expected)))
                self.assertEqual(TRANSPORT_ROW_INSTRUCTIONS in instructions, packed)
            else:
                self.assertNotIn(PROMPT_SCHEMA_INSTRUCTIONS, instructions)
                self.assertNotIn(TRANSPORT_ROW_INSTRUCTIONS, instructions)
            if packed:
                if context.get("readings"):
                    self.assertIn("id", context["readings"][0])
                    self.assertNotIn("key", context["readings"][0])
                context = unpack_partition_context(context)
            if packed and stage in ("partition", "reconcile"):
                current = AuthoringRun.objects.get(pk=run_id)
                references = CandidateReferences(analysis.fold_partition_records(analysis.current_parts(current)))
                requests[-1]["decoded"] = references.decode_context(context)
            else:
                requests[-1]["decoded"] = context
            if profile:
                self.assertGreater(kwargs.pop("max_output_tokens"), 0)
            response, usage = self.synthetic_model(token, name, instructions, json.dumps(context), **kwargs)
            if packed:
                output = json.loads(response)
                if profile and stage == "reconcile":
                    output["resynthesis_scope"] = {"mode": "none", "origin_reading_ids": [], "reading_ids": [], "candidate_ids": []}
                if invalid_record and output.get("records"):
                    invalid_record(output["records"][0])
                if feedback_case and stage in ("partition", "reconcile"):
                    _, reading_keys, _, _ = analysis.reading_references(analysis.run_readings(current))
                    output["feedback"].append({"route": "P3→P1", "trigger": "Compare the grounded meaning.",
                        "reading_ids": [next(iter(reading_keys.values()))], "resolution": "Meaning retained.",
                        "requires_recheck": False, "action": "resolved", "reread_reading_ids": [],
                        "reread_question": "", "reread_reason": "none"})
                support_kinds = None
                if support_tuples and stage == "partition":
                    prior_rows = analysis.fold_partition_records(analysis.current_parts(current))
                    support_kinds = dict(zip(references.encode_targets([row["key"] for row in prior_rows]),
                        [row["kind"] for row in prior_rows]))
                    for row in output.get("augmentations", []):
                        if not set(row) - {"target", "kind", "reading_ids", "reason", "evidence_ids"}:
                            row.update(links=[], requires=[])
                            row.setdefault("evidence_ids", [])
                encoded = pack_output(output, support_kinds=support_kinds, feedback_tuples=feedback_tuples)
                requests[-1]["support_tuple_count"] = sum(isinstance(row, list) for row in encoded.get("augmentations", []))
                requests[-1]["feedback_tuple_count"] = sum(isinstance(row, list) for row in encoded.get("feedback", []))
                response = json.dumps(encoded)
            return response, usage

        def model(*args, **kwargs):
            try:
                return model_impl(*args, **kwargs)
            except Exception as error:
                mock_errors.append(error)
                raise

        with patch.dict("os.environ", {"CGS_AUTHORING_SYNTHESIS_TRANSPORT": mode,
                                       "CGS_AUTHORING_SUPPORT_TUPLES_ENABLED": "1" if support_tuples else "0"}):
            if profile:
                options = {"model": "test-model", "method": "selective", "source_ids": [source],
                           "include_workspace": True, "include_wiki": True, "synthesis_transport": "packed",
                           "experimental_optimizations": True}
                if feedback_tuples:
                    options["compact_feedback_responses"] = True
                with patch.dict("os.environ", {"CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED": "1"}):
                    preview = self.post(f"/sessions/{session}/analysis-preflight", options)
                    self.assertEqual(preview.status_code, 200, preview.data)
                    response = self.post(f"/sessions/{session}/runs", {**options, "connection_id": str(self.connection.pk),
                        "allow_provider": True, "preflight_token": preview.data["token"], "token_budget": 2_000_000})
                    self.assertEqual(response.status_code, 202, response.data)
                    run_id = response.data["run_id"]
            else:
                run_id = self.start(session, source)
        # The worker environment has a different transport than the one used at
        # submission. Source reading and mapping must use the pinned contract.
        changed_mode = "packed" if mode != "packed" else "schema"
        with patch.dict("os.environ", {"CGS_AUTHORING_SYNTHESIS_TRANSPORT": changed_mode,
                                       "CGS_AUTHORING_SUPPORT_TUPLES_ENABLED": "0"}), \
                patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model):
            run = self.drain(run_id)
        # Preserve the original diagnostic when a worker catches a mock error.
        if mock_errors:
            raise mock_errors[0]
        self.assertNotEqual(run.error_code, "analysis_worker_failed", requests[-1]["stage"] if requests else "no request")
        self.assertEqual(run.report.get("synthesis_transport", "standard"), mode)
        if mode == "standard":
            self.assertNotIn("synthesis_transport", run.report)
        else:
            self.assertEqual(run.report["synthesis_transport"], mode)
        return run, requests

    def test_packed_support_tuples_preserve_partitioned_mapping(self):
        session, source = self.session(self.world_id)
        with patch("cgs.authoring.analysis.plan_compact_batches", side_effect=self.split):
            ordinary, _ = self.run_with_transport(session, source, "packed")
            compact, requests = self.run_with_transport(session, source, "packed", support_tuples=True)
        self.assertEqual(compact.state, "complete", compact.error_code)
        self.assertTrue(compact.report["support_augmentation_tuples"])
        self.assertTrue(any(request.get("support_tuple_count") for request in requests))
        self.assertEqual(self.persisted_meaning(compact), self.persisted_meaning(ordinary))

    def test_packed_feedback_tuples_preserve_partition_and_global_meaning(self):
        session, source = self.session(self.world_id)
        with patch("cgs.authoring.analysis.plan_compact_batches", side_effect=self.split):
            baseline, _ = self.run_with_transport(session, source, "packed", support_tuples=True,
                                                  profile=True, feedback_case=True)
            compact, requests = self.run_with_transport(session, source, "packed", support_tuples=True,
                profile=True, feedback_tuples=True, feedback_case=True)
        self.assertEqual(compact.state, "complete", compact.error_code)
        self.assertTrue(compact.report["compact_feedback_responses"])
        self.assertNotIn("compact_feedback_responses", baseline.report)
        self.assertTrue(all(request["feedback_tuple_count"] > 0 for request in requests
                            if request["stage"] in ("partition", "reconcile")))
        self.assertEqual(self.persisted_meaning(compact), self.persisted_meaning(baseline))
        self.assertEqual([item["resolution"] for item in compact.report["feedback"]],
                         [item["resolution"] for item in baseline.report["feedback"]])

    def test_compact_incremental_global_reuses_ordinary_checkpoint_and_preserves_unchanged_candidates(self):
        session, source = self.session(self.world_id)
        with patch("cgs.authoring.analysis.plan_compact_batches", side_effect=self.split):
            baseline, _ = self.run_with_transport(session, source, "packed", support_tuples=True, profile=True)
        base = baseline.regions.get(stage="reconcile").result["candidate_checkpoint"]
        path = f"/sessions/{session}"
        options = {"model": "test-model", "method": "selective", "source_ids": [source],
                   "include_workspace": True, "include_wiki": True, "synthesis_transport": "packed",
                   "experimental_optimizations": True, "reuse_completed_reads": True,
                   "compact_incremental_global_context": True}
        with patch.dict("os.environ", {"CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED": "1"}):
            preview = self.post(path + "/analysis-preflight", options)
            self.assertEqual(preview.status_code, 200, preview.data)
            self.assertEqual(preview.data["base"]["run_id"], str(baseline.id))
            result = self.post(path + "/runs", {**options, "connection_id": str(self.connection.pk),
                "allow_provider": True, "preflight_token": preview.data["token"], "token_budget": 2_000_000})
            self.assertEqual(result.status_code, 202, result.data)
        calls = []

        def model(token, name, instructions, data, **kwargs):
            context = unpack_partition_context(json.loads(data))
            references = CandidateReferences(base["records"])
            context = references.decode_context(context)
            calls.append(context)
            self.assertEqual(context["proposals"], [])
            self.assertEqual({row[0] for row in context["earlier_proposals"]["index"]["rows"]},
                             {row["key"] for row in base["records"]})
            self.assertEqual(context["earlier_proposals"]["omitted_detail_count"], len(base["records"]))
            self.assertIn("Do not infer a missing detail", instructions)
            response = {"identity_merges": [], "additional_links": [], "joint_groups": [], "feedback": [],
                "unresolved": [], "limitations": [], "confirmations": [], "context_requests": [],
                "resynthesis_required": False, "resynthesis_reason": "",
                "resynthesis_scope": {"mode": "none", "origin_reading_ids": [], "reading_ids": [], "candidate_ids": []}}
            return json.dumps(pack_output(response)), {"total_tokens": 100, "input_tokens": 70, "output_tokens": 30}

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model):
            run = self.drain(result.data["run_id"])
        self.assertEqual(run.state, "complete", run.error_code)
        self.assertEqual(len(calls), 1)
        self.assertTrue(run.report["compact_incremental_global_context"])
        checkpoint = run.regions.get(stage="reconcile").result["candidate_checkpoint"]
        self.assertEqual(checkpoint["records"], base["records"])

    def test_opt_in_profile_pins_combined_worker_and_preflight(self):
        session, source = self.session(self.world_id)
        path = f"/sessions/{session}"
        options = {"model": "test-model", "method": "selective", "source_ids": [source],
                   "include_workspace": True, "include_wiki": True, "synthesis_transport": "packed",
                   "experimental_optimizations": True}
        with patch.dict("os.environ", {"CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED": "0"}):
            self.assertEqual(self.post(path + "/analysis-preflight", options).status_code, 409)
        with patch.dict("os.environ", {"CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED": "1"}):
            preview = self.post(path + "/analysis-preflight", options)
            self.assertEqual(preview.status_code, 200, preview.data)
            start = {**options, "connection_id": str(self.connection.pk), "allow_provider": True,
                     "preflight_token": preview.data["token"]}
            self.assertEqual(self.post(path + "/runs", start).status_code, 400)
            self.assertEqual(self.post(path + "/analysis-preflight", {**options, "synthesis_transport": "standard"}).status_code, 400)
            for invalid_feedback in ({"compact_feedback_responses": True, "experimental_optimizations": False},
                                     {"compact_feedback_responses": True, "seeded_parallel_mapping": True},
                                     {"compact_feedback_responses": "true"}):
                self.assertEqual(self.post(path + "/analysis-preflight", {**options, **invalid_feedback}).status_code, 400)
            changed_wire = self.post(path + "/runs", {**start, "compact_feedback_responses": True,
                                                       "token_budget": 2_000_000})
            self.assertEqual(changed_wire.status_code, 409, changed_wire.data)
            stale = self.post(path + "/runs", {**start, "experimental_optimizations": False, "token_budget": 2_000_000})
            self.assertEqual(stale.status_code, 409, stale.data)
            self.assertFalse(AuthoringRun.objects.filter(session_id=session).exists())

        with patch("cgs.authoring.analysis.plan_compact_batches", side_effect=self.split):
            baseline, _ = self.run_with_transport(session, source, "packed")
            optimized, requests = self.run_with_transport(session, source, "packed", support_tuples=True, profile=True)
        self.assertEqual(optimized.state, "complete", optimized.error_code)
        self.assertEqual(optimized.report["optimization_profile"], "packed-v1")
        self.assertEqual(optimized.report["source_worker_limit"], 2)
        for flag in ("endpoint_narrow_context", "support_aware_batching", "materialize_feedback_questions", "support_augmentation_tuples",
                     "structural_reconciliation_precheck"):
            self.assertTrue(optimized.report[flag])
        self.assertEqual(optimized.report["scoped_resynthesis_contract"], 2)
        self.assertTrue(any(request.get("support_tuple_count") for request in requests))
        optimized_meaning = self.persisted_meaning(optimized)
        baseline_meaning = self.persisted_meaning(baseline)
        self.assertEqual(optimized_meaning["readings"], baseline_meaning["readings"])
        self.assertEqual(optimized_meaning["proposals"], baseline_meaning["proposals"])
        self.assertFalse(optimized.report.get("resynthesis_scope_trace"))
        self.assertEqual(optimized_meaning["checkpoint"], baseline_meaning["checkpoint"])
        with patch.dict("os.environ", {"CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED": "1"}):
            same = self.post(path + "/analysis-preflight", {**options, "reuse_completed_reads": True}).data
            other = self.post(path + "/analysis-preflight", {**options, "experimental_optimizations": False,
                                                                  "reuse_completed_reads": True}).data
            self.assertEqual(same["base"]["run_id"], str(optimized.pk))
            self.assertEqual(other["base"]["run_id"], str(baseline.pk))
            self.assertIn("mapping optimizations", other["reviews"][0]["differences"])
            self.assertGreater(other["eligible"]["extract"], 0)

    def normalized(self, run, value):
        identities = {str(p.record_id): p.payload["title"] for p in run.proposals.all()}
        identities.update({reading["key"]: f"reading:{reading['source_region']}:{reading['title']}"
                           for reading in analysis.run_readings(run)})

        def replace(item):
            if isinstance(item, str):
                return identities.get(item, item.replace(run.id.hex[:12] + "-", "partition-"))
            if isinstance(item, dict):
                return {key: replace(cell) for key, cell in item.items()}
            if isinstance(item, list):
                return [replace(cell) for cell in item]
            return item

        return replace(value)

    def persisted_meaning(self, run):
        proposals = list(run.proposals.order_by("kind").values(
            "kind", "operation", "payload", "original", "evidence", "dependencies", "explicit_dependencies",
            "group", "expected_revision", "before", "canonical_id", "canonical_kind", "decision"))
        final = run.regions.filter(stage__in=("synthesize", "reconcile"), completed_at__isnull=False).get()
        readings = analysis.run_readings(run)
        checkpoint = final.result["candidate_checkpoint"]
        # Fingerprints deliberately include exact run-local reading identities.
        # Verify the persisted basis before translating identities for comparison
        # across independent transport runs.
        self.assertEqual(checkpoint["reading_basis"], reading_basis(readings))
        meaning = self.normalized(run, {"readings": readings, "proposals": proposals,
                                        "checkpoint": checkpoint})
        meaning["checkpoint"]["reading_basis"] = reading_basis(meaning["readings"])
        return meaning

    def comparable_requests(self, run, requests):
        return self.normalized(run, [{"stage": request["stage"], "input": request["decoded"],
            **({"instructions": request["instructions"]} if request["stage"] in ("source", "interpret") else {})}
            for request in requests])

    def assert_equivalent_modes(self, *, partitioned):
        session, source = self.session(self.world_id)
        baseline = baseline_requests = None
        for mode in ("standard", "schema", "packed"):
            with self.subTest(mode=mode, partitioned=partitioned):
                run, requests = self.run_with_transport(session, source, mode)
                self.assertEqual(run.state, "complete", run.error_code)
                self.assertFalse(run.report.get("unmapped_readings"))
                self.assertFalse(run.report.get("failed_attempts"))
                self.assertEqual(run.proposals.count(), 2)
                self.assertTrue(all(p.evidence for p in run.proposals.all()))
                event = run.proposals.get(kind="event")
                scene = run.proposals.get(kind="scene")
                self.assertEqual(scene.payload["links"], [{"relation": "depicts", "target": str(event.record_id),
                                                           "role": "", "qualifier": ""}])
                self.assertEqual(scene.dependencies, [str(event.record_id)])
                self.assertEqual(run.regions.filter(stage="partition").count(), 2 if partitioned else 0)
                self.assertEqual(run.regions.filter(stage="reconcile").count(), 1 if partitioned else 0)
                self.assertEqual(run.regions.filter(stage="synthesize").count(), 0 if partitioned else 1)
                meaning = self.persisted_meaning(run)
                request_meaning = self.comparable_requests(run, requests)
                if mode == "standard":
                    baseline, baseline_requests = meaning, request_meaning
                else:
                    self.assertEqual(meaning, baseline)
                    self.assertEqual(request_meaning, baseline_requests)

    def test_direct_mapping_transports_preserve_meaning(self):
        self.assert_equivalent_modes(partitioned=False)

    def test_explicit_transport_is_pinned_and_invalid_choice_is_rejected(self):
        session, source = self.session(self.world_id)
        data = {"connection_id": str(self.connection.pk), "model": "test-model", "method": "selective",
                "source_ids": [source], "allow_provider": True, "include_workspace": False, "include_wiki": False}
        path = f"/sessions/{session}/runs"
        with patch.dict("os.environ", {"CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard"}):
            response = self.post(path, {**data, "synthesis_transport": "packed"})
            self.assertEqual(response.status_code, 202, response.data)
            run = AuthoringRun.objects.get(pk=response.data["run_id"])
            self.assertEqual(run.report["synthesis_transport"], "packed")
            invalid = self.post(path, {**data, "synthesis_transport": "unrecognized"})
            self.assertEqual(invalid.status_code, 400)
            self.assertEqual(AuthoringRun.objects.filter(session_id=session).count(), 1)
        with patch.dict("os.environ", {"CGS_AUTHORING_SYNTHESIS_TRANSPORT": "packed"}):
            response = self.post(path, {**data, "synthesis_transport": "standard"})
            self.assertEqual(response.status_code, 202, response.data)
            self.assertEqual(AuthoringRun.objects.get(pk=response.data["run_id"]).report.get("synthesis_transport", "standard"), "standard")

    def test_partition_and_reconciliation_transports_preserve_meaning(self):
        with patch("cgs.authoring.analysis.plan_compact_batches", side_effect=self.split):
            self.assert_equivalent_modes(partitioned=True)

    def assert_rejected_mapping(self, malformed, error_code):
        session, source = self.session(self.world_id)
        with patch("cgs.authoring.analysis.plan_compact_batches", side_effect=self.split):
            run, _ = self.run_with_transport(session, source, "packed", invalid_record=malformed)
        self.assertEqual(run.state, "paused")
        self.assertEqual(run.error_code, error_code)
        self.assertEqual(run.proposals.count(), 0)
        self.assertTrue(run.regions.filter(stage="extract", completed_at__isnull=False).exists())
        first = run.regions.filter(stage="partition").order_by("ordinal").first()
        self.assertIsNone(first.completed_at)
        self.assertEqual(first.attempts, 2)
        self.assertEqual([attempt["code"] for attempt in run.report["failed_attempts"]], [error_code, error_code])
        self.assertFalse(run.regions.filter(stage="reconcile", completed_at__isnull=False).exists())

    def test_packed_unknown_evidence_still_fails_source_grounding(self):
        self.assert_rejected_mapping(lambda record: record.update(evidence_ids=["E999999"]), "invalid_partition_evidence")

    def test_packed_invalid_typed_attribute_still_fails_content_validation(self):
        def malformed(record):
            record["attributes"] = [{"field": "visited", "value_kind": "boolean", "value": "not a boolean",
                "unit": "", "polarity": "affirmed", "commitment": "asserted", "qualifier": "", "holder": "",
                "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None}}]

        self.assert_rejected_mapping(malformed, "invalid_typed_attribute_value")
