from __future__ import annotations

import json
from pathlib import Path
import socket
import sys
import unittest
import urllib.error


REPO_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOT = (
    REPO_ROOT
    / "dev-integration/profiles/governed-ai-gateway/runtime"
)
sys.path.insert(0, str(RUNTIME_ROOT))

from ollama_adapter import (  # noqa: E402
    OllamaAdapter,
    ProviderIntegrityError,
    ProviderOutputInvalid,
    ProviderTimeout,
    ProviderUnavailable,
    ProviderContextExceeded,
)


DIGEST = "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41"


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        raw = json.dumps(self.payload).encode("utf-8")
        return raw if size < 0 else raw[:size]


def valid_opener(request, **_kwargs):
    if request.full_url.endswith("/api/version"):
        return FakeResponse({"version": "0.32.15"})
    if request.full_url.endswith("/api/tags"):
        return FakeResponse({"models": [{"name": "qwen3:8b", "digest": DIGEST}]})
    request_body = json.loads(request.data)
    assert request_body["think"] is False
    assert "tools" not in request_body
    assert request_body["format"]["additionalProperties"] is False
    return FakeResponse(
        {
            "message": {
                "role": "assistant",
                "content": json.dumps(
                    {"suggested_decision": "proposed", "confidence": "medium"}
                ),
            },
            "prompt_eval_count": 30,
            "eval_count": 12,
        }
    )


def adapter(opener=valid_opener, **overrides) -> OllamaAdapter:
    values = {
        "base_url": "http://ollama.test",
        "model": "qwen3:8b",
        "expected_digest": DIGEST,
        "expected_runtime_version": "0.32.15",
        "retry_count": 0,
        "opener": opener,
    }
    values.update(overrides)
    return OllamaAdapter(**values)


class OllamaAdapterTests(unittest.TestCase):
    def test_oversized_context_is_rejected_before_any_provider_access(self):
        calls = []
        def opener(request, **kwargs):
            calls.append(request.full_url)
            return valid_opener(request, **kwargs)
        instance = adapter(opener)
        with self.assertRaises(ProviderContextExceeded) as failure:
            instance.classify({"operator_supplied_intake_notes": "architecture " * 3000})
        self.assertEqual(failure.exception.code, "provider-context-exceeded")
        self.assertEqual(calls, [])
        # Refusal releases no inference slot and does not change the local RAM
        # budget. A later small request still uses the existing context window.
        def small_opener(request, **kwargs):
            if request.full_url.endswith("/api/chat"):
                self.assertEqual(json.loads(request.data)["options"]["num_ctx"], 4096)
            return valid_opener(request, **kwargs)
        self.assertEqual(adapter(small_opener).classify({"operator_supplied_intake_notes": "small"}).output["confidence"], "medium")

    def test_context_estimate_uses_the_same_utf8_as_the_message(self):
        packet = {"notes": "用" * 1450, "label": "café"}
        sent = []
        def capture(request, **kwargs):
            if request.full_url.endswith("/api/chat"):
                sent.append(json.loads(request.data)["messages"][1]["content"])
            return valid_opener(request, **kwargs)
        adapter(capture).classify(packet)
        self.assertEqual(sent, [json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":"))])
        self.assertEqual(json.loads(sent[0]), packet)

    def test_real_http_metadata_integrity_without_model_invocation(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        state = {"version": "0.32.15", "digest": DIGEST, "paths": []}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass
            def do_GET(self):
                state["paths"].append(self.path)
                payload = {"version": state["version"]} if self.path == "/api/version" else {
                    "models": [{"name": "qwen3:8b", "digest": state["digest"]}]}
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            native = adapter(opener=__import__("urllib.request", fromlist=["urlopen"]).urlopen,
                base_url=f"http://127.0.0.1:{server.server_port}")
            self.assertEqual(native.verify_binding()["model_digest"], DIGEST)
            state["version"] = "unapproved"
            with self.assertRaises(ProviderIntegrityError):
                native.verify_binding()
            state["version"] = "0.32.15"
            state["digest"] = "0" * 64
            with self.assertRaises(ProviderIntegrityError):
                native.verify_binding()
            self.assertTrue(set(state["paths"]) <= {"/api/version", "/api/tags"})
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        with self.assertRaises(ProviderUnavailable):
            native.verify_binding()

    def test_readiness_checks_actual_version_and_digest_with_short_timeout_without_chat(self):
        calls = []
        def opener(request, **kwargs):
            calls.append((request.full_url, kwargs["timeout"]))
            self.assertNotIn("/api/chat", request.full_url)
            return valid_opener(request, **kwargs)
        result = adapter(opener).verify_binding()
        self.assertEqual(result, {"runtime_version": "0.32.15", "model_digest": DIGEST})
        self.assertEqual([timeout for _, timeout in calls], [1, 1])
        with self.assertRaises(ProviderIntegrityError):
            adapter(opener, expected_runtime_version="unapproved-version").verify_binding()
        with self.assertRaises(ProviderIntegrityError):
            adapter(opener, expected_digest="0" * 64).verify_binding()
        with self.assertRaises(ProviderUnavailable):
            adapter(lambda *_a, **_kw: (_ for _ in ()).throw(urllib.error.URLError("offline"))).verify_binding()

    def test_valid_result_is_bounded_and_structured(self) -> None:
        result = adapter().classify({"operator_supplied_intake_notes": "A new component."})

        self.assertEqual(result.output["suggested_decision"], "proposed")
        self.assertEqual(result.output["confidence"], "medium")
        self.assertEqual(result.model_digest, DIGEST)
        self.assertEqual(result.runtime_version, "0.32.15")
        self.assertEqual(result.usage, {"prompt_tokens": 30, "completion_tokens": 12})
        self.assertEqual(result.prompt_version, "intake-classifier-v1.0")

    def test_generic_task_uses_the_supplied_prompt_and_strict_schema(self) -> None:
        schema = json.loads(
            (REPO_ROOT / "security/schemas/delivery-work-design-advice.schema.json").read_text(
                encoding="utf-8"
            )
        )

        def opener(request, **_kwargs):
            if request.full_url.endswith("/api/version"):
                return FakeResponse({"version": "0.32.15"})
            if request.full_url.endswith("/api/tags"):
                return FakeResponse({"models": [{"name": "qwen3:8b", "digest": DIGEST}]})
            body = json.loads(request.data)
            self.assertEqual(body["messages"][0]["content"], "Review the Work Design tree.")
            self.assertEqual(body["format"], schema)
            return FakeResponse(
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "confidence": "high",
                                "required_operator_action": "review",
                                "text": "Split the package into two bounded Features.",
                                "draft_reply": {
                                    "intent": "answer",
                                    "message": "Keep one outcome per Feature.",
                                    "edits": [],
                                },
                                "affected_node_id": "feature-1",
                                "patch_proposal": {
                                    "patch_type": "tree_shape",
                                    "summary": "Keep one outcome per Feature.",
                                },
                            }
                        )
                    }
                }
            )

        result = adapter(opener).invoke(
            input_payload={"content": "model-safe packet"},
            output_schema=schema,
            prompt_version="oos.delivery-work-design.tree-advice.v1",
            system_prompt="Review the Work Design tree.",
        )

        self.assertEqual(result.output["affected_node_id"], "feature-1")
        self.assertEqual(result.output["draft_reply"]["intent"], "answer")
        self.assertEqual(result.prompt_version, "oos.delivery-work-design.tree-advice.v1")

    def test_model_digest_drift_fails_closed(self) -> None:
        def opener(request, **_kwargs):
            if request.full_url.endswith("/api/version"):
                return FakeResponse({"version": "0.32.15"})
            return FakeResponse({"models": [{"name": "qwen3:8b", "digest": "wrong"}]})

        with self.assertRaises(ProviderIntegrityError):
            adapter(opener).classify({"operator_supplied_intake_notes": "test"})

    def test_extra_output_field_fails_closed(self) -> None:
        def opener(request, **_kwargs):
            if request.full_url.endswith("/api/version"):
                return FakeResponse({"version": "0.32.15"})
            if request.full_url.endswith("/api/tags"):
                return FakeResponse({"models": [{"name": "qwen3:8b", "digest": DIGEST}]})
            return FakeResponse(
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "suggested_decision": "admitted",
                                "confidence": "high",
                                "explanation": "not allowed",
                            }
                        )
                    }
                }
            )

        with self.assertRaises(ProviderOutputInvalid):
            adapter(opener).classify({"operator_supplied_intake_notes": "test"})

    def test_thinking_output_fails_closed(self) -> None:
        def opener(request, **_kwargs):
            if request.full_url.endswith("/api/version"):
                return FakeResponse({"version": "0.32.15"})
            if request.full_url.endswith("/api/tags"):
                return FakeResponse({"models": [{"name": "qwen3:8b", "digest": DIGEST}]})
            return FakeResponse(
                {
                    "message": {
                        "content": '{"suggested_decision":"proposed","confidence":"low"}',
                        "thinking": "hidden reasoning",
                    }
                }
            )

        with self.assertRaises(ProviderOutputInvalid):
            adapter(opener).classify({"operator_supplied_intake_notes": "test"})

    def test_unavailable_provider_fails_closed(self) -> None:
        def opener(_request, **_kwargs):
            raise urllib.error.URLError("offline")

        with self.assertRaises(ProviderUnavailable):
            adapter(opener).classify({"operator_supplied_intake_notes": "test"})

    def test_timeout_fails_closed(self) -> None:
        def opener(_request, **_kwargs):
            raise urllib.error.URLError(socket.timeout("slow"))

        with self.assertRaises(ProviderTimeout):
            adapter(opener).classify({"operator_supplied_intake_notes": "test"})

    def test_concurrency_exhaustion_fails_closed(self) -> None:
        instance = adapter(max_concurrency=1)
        self.assertTrue(instance._slots.acquire(blocking=False))
        try:
            with self.assertRaisesRegex(RuntimeError, "concurrency limit"):
                instance.classify({"operator_supplied_intake_notes": "test"})
        finally:
            instance._slots.release()


if __name__ == "__main__":
    unittest.main()
