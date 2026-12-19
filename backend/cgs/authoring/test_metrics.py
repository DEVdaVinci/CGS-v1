import json
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from .metrics import elapsed_ms, request_metrics
from .provider import ProviderError, completed_output, infer, RESOURCE


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def stream(*events):
    return BytesIO(b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events))


def completed_response(**fields):
    return {"type": "response.completed", "response": {"status": "completed", "output": [
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "complete"}]},
    ], **fields}}


class RequestMetricsTests(TestCase):
    def test_component_measurements_add_to_exact_utf8_sizes_without_retaining_content(self):
        instructions = "Read this source ☀."
        source = {"original": "private passage café", "readings": [{"id": "private-id", "label": "名"}],
                  "evidence_table": [{"quote": "private quote"}], "owner's private key": {"secret": "private value"}}
        input_text = canonical_json(source)
        measured = request_metrics(instructions, input_text)

        self.assertEqual(measured["provider_attempts"], 1)
        self.assertEqual(measured["instruction_bytes"], len(instructions.encode("utf-8")))
        self.assertEqual(measured["input_bytes"], len(input_text.encode("utf-8")))
        self.assertEqual(measured["request_text_bytes"], len((instructions + input_text).encode("utf-8")))
        expected_components = ("original", "readings", "evidence_table")
        for component in expected_components:
            self.assertEqual(measured[f"input_{component}_bytes"], len(canonical_json(source[component]).encode("utf-8")))
        self.assertEqual(measured["input_other_bytes"] + sum(measured[f"input_{key}_bytes"] for key in expected_components),
                         measured["input_bytes"])
        self.assertEqual(set(measured), {"provider_attempts", "instruction_bytes", "input_bytes", "request_text_bytes",
                                         "input_other_bytes", *[f"input_{key}_bytes" for key in expected_components]})
        self.assertTrue(all(type(value) is int and value >= 0 for value in measured.values()))

    def test_unattributable_input_retains_exact_overall_size(self):
        for text in ('non-json café', '["名"]', '{ "readings" : [] }', '{"readings":1e9}'):
            with self.subTest(text=text):
                metrics = request_metrics("", text)
                self.assertEqual(metrics, {"provider_attempts": 1, "instruction_bytes": 0,
                                           "request_text_bytes": len(text.encode("utf-8")),
                                           "input_bytes": len(text.encode("utf-8")), "input_other_bytes": len(text.encode("utf-8"))})

    def test_elapsed_milliseconds_use_monotonic_time(self):
        self.assertEqual(elapsed_ms(100, 100.125), 125)
        self.assertEqual(elapsed_ms(100, 100), 0)
        with patch("cgs.authoring.metrics.monotonic", return_value=100.25):
            self.assertEqual(elapsed_ms(100), 250)


class ProviderUsageMetricsTests(TestCase):
    def test_completed_response_returns_only_explicit_safe_usage(self):
        response = completed_response(usage={"input_tokens": 75, "output_tokens": 1186, "total_tokens": 1261,
                                             "input_tokens_details": {"cached_tokens": 0, "untrusted": "private"},
                                             "output_tokens_details": {"reasoning_tokens": 1024}, "other": {"secret": "private"}})
        text, usage = completed_output(stream({"type": "response.output_text.delta", "delta": "partial"}, response))
        self.assertEqual(text, "complete")
        self.assertEqual(usage, {"input_tokens": 75, "output_tokens": 1186, "total_tokens": 1261,
                                 "cached_input_tokens": 0, "reasoning_tokens": 1024})

    def test_missing_and_invalid_provider_usage_stays_unavailable(self):
        for malformed in (None, [], False, "text", 3):
            with self.subTest(malformed=malformed):
                self.assertEqual(completed_output(stream(completed_response(usage=malformed))), ("complete", {}))
        self.assertEqual(completed_output(stream(completed_response())), ("complete", {}))
        for invalid in (None, -1, 1.5, True, "1", {"invalid": 1}):
            with self.subTest(invalid=invalid):
                usage = {"input_tokens": 10, "output_tokens": invalid, "total_tokens": 10,
                         "input_tokens_details": {"cached_tokens": invalid},
                         "output_tokens_details": {"reasoning_tokens": invalid}}
                self.assertEqual(completed_output(stream(completed_response(usage=usage))),
                                 ("complete", {"input_tokens": 10, "total_tokens": 10}))
        flat_only = {"input_tokens": 10, "cached_input_tokens": 5, "reasoning_tokens": 3,
                     "input_tokens_details": [], "output_tokens_details": "unknown"}
        self.assertEqual(completed_output(stream(completed_response(usage=flat_only))), ("complete", {"input_tokens": 10}))

    def test_inference_keeps_the_provider_request_and_terminal_stream_contract(self):
        response = stream({"type": "response.output_text.delta", "delta": "partial"},
                          completed_response(usage={"input_tokens": 10, "output_tokens_details": {"reasoning_tokens": 0}}))
        beats = []
        with patch("cgs.authoring.provider.open_request", return_value=response) as request:
            result = infer("fake-token", "fake-model", "instruction", "input text", heartbeat=lambda: beats.append(True))
        request.assert_called_once_with(RESOURCE + "/responses", token="fake-token", timeout=120, payload={
            "model": "fake-model", "input": [{"role": "developer", "content": "instruction"},
                                              {"role": "user", "content": "input text"}],
            "store": False, "stream": True,
        })
        self.assertEqual(result, ("complete", {"input_tokens": 10, "reasoning_tokens": 0}))
        self.assertEqual(beats, [True, True])
        self.assertTrue(response.closed)

        with self.assertRaisesRegex(ProviderError, "interrupted_provider_stream"):
            completed_output(stream({"type": "response.output_text.delta", "delta": "partial"}))
        with self.assertRaisesRegex(ProviderError, "subscription_sharing_usage_limit_exceeded"):
            completed_output(stream({"type": "response.failed", "response": {"error": {
                "code": "subscription_sharing_usage_limit_exceeded"}, "usage": {"input_tokens": 999}}}))
