from __future__ import annotations

import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOT = REPO_ROOT / "dev-integration/profiles/governed-ai-gateway/runtime"
sys.path.insert(0, str(RUNTIME_ROOT))

from gateway_app import GatewayRuntime, prepare_audit_ledger  # noqa: E402
from model_profile_resolver import resolve_model_profile_registry  # noqa: E402
from governed_ai_test_support import fixture_selections
from ollama_adapter import ProviderResult, ProviderIntegrityError, ProviderUnavailable  # noqa: E402


def selections() -> dict:
    return fixture_selections()


def caller(profile_id: str, caller_id: str) -> dict:
    return {
        "caller_id": caller_id,
        "caller_repo": caller_id.split("/", 1)[0],
        "caller_workflow": caller_id.split("/", 1)[1],
        "decision_or_correlation_id": "correlation-1",
        "requested_profile_id": profile_id,
    }


class FakeAdapter:
    def __init__(self, output: dict) -> None:
        self.output = output
        self.calls: list[dict] = []

    def verify_binding(self):
        return {"runtime_version": "0.40.5", "model_digest": "verified-test-binding"}

    def invoke(self, **kwargs) -> ProviderResult:
        self.calls.append(kwargs)
        return ProviderResult(
            output=self.output,
            model_digest=(
                "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41"
            ),
            runtime_version="0.32.15",
            latency_ms=4,
            usage={"prompt_tokens": 20, "completion_tokens": 8},
            prompt_version=kwargs["prompt_version"],
        )


class GatewayRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="governed-ai-runtime-")
        self.addCleanup(self.temp_dir.cleanup)
        self.audit_root = Path(self.temp_dir.name)

    def test_startup_preserves_history_and_requires_private_append_storage(self):
        history = b'{"historic":"one"}\n{"historic":"two"}\n'
        ledger = self.audit_root / "audit-ledger.jsonl"
        ledger.write_bytes(history)
        ledger.chmod(0o644)
        self.assertEqual(prepare_audit_ledger(self.audit_root).read_bytes(), history)
        self.assertEqual(ledger.stat().st_mode & 0o777, 0o600)
        adapter = FakeAdapter({"suggested_decision": "proposed", "confidence": "low"})
        runtime = GatewayRuntime(selections=selections(), audit_root=self.audit_root,
            compatibility_profile_id="intake-classifier-v1", adapters={"intake-classifier-v1": adapter})
        self.assertTrue(runtime.audit_storage_ready())
        runtime.append_audit({"synthetic_event": "append after startup"})
        appended = ledger.read_bytes()
        self.assertTrue(appended.startswith(history))
        self.assertEqual(prepare_audit_ledger(self.audit_root).read_bytes(), appended)
        ledger.unlink()
        self.assertFalse(runtime.readiness()["ready"])
        self.assertEqual(runtime.invoke({})[0], 503)
        self.assertFalse(adapter.calls, "Missing audit storage must stop before provider dispatch.")
        os.mkfifo(ledger)
        self.assertFalse(runtime.audit_storage_ready(), "A FIFO must fail without waiting for a reader.")

    def test_startup_denies_symlink_or_nonregular_audit_storage(self):
        target = self.audit_root / "unrelated"
        target.write_text("Must remain unchanged")
        ledger = self.audit_root / "audit-ledger.jsonl"
        ledger.symlink_to(target)
        with self.assertRaisesRegex(OSError, "regular file"):
            prepare_audit_ledger(self.audit_root)
        self.assertEqual(target.read_text(), "Must remain unchanged")
        ledger.unlink()
        ledger.mkdir()
        with self.assertRaisesRegex(OSError, "regular file"):
            prepare_audit_ledger(self.audit_root)

    def test_standalone_launch_cannot_replace_console_when_overlay_is_missing(self):
        import json
        for name, value in (("GOVERNED_AI_ROUTING_MODE", "managed"), ("GOVERNED_AI_ROUTING_MODE", "disabled"),
                            ("GOVERNED_AI_MODEL_MANAGEMENT_POLICY_PATH", "/app/owner.json")):
            current = {"spec": {"template": {"spec": {"containers": [
                {"name": "gateway", "env": [{"name": name, "value": value}]}]}}}}
            result = subprocess.run(["bash", "-c", """
source dev-integration/profiles/governed-ai-gateway/scripts/common.sh
kubectl_cmd() { echo "$*" >&2; echo "$CURRENT"; }
apply_runtime_manifest
"""], cwd=REPO_ROOT, capture_output=True, text=True,
                env={**os.environ, "CURRENT": json.dumps(current), "DEVINT_GAI_MODEL_MANAGEMENT_OVERLAY": "",
                     "DEVINT_STATE_ROOT": str(self.audit_root)})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("belongs to the Console", result.stderr)
            self.assertNotIn("apply -f", result.stderr)

    def test_rendered_gateway_admits_only_probe_and_composed_oos(self) -> None:
        state_root = self.audit_root / "profile-state"
        trusted_namespace = "runner-bounded-oos-namespace"
        environment = {
            **os.environ,
            "DEVINT_PROFILE_LIFECYCLE": "active",
            "DEVINT_STATE_ROOT": str(state_root),
            "DEVINT_GAI_PROVIDER_HOST_IP": "127.0.0.1",
            "DEVINT_GAI_TRUSTED_CONSUMER_NAMESPACE": trusted_namespace,
        }
        subprocess.run(
            [
                "bash",
                "-c",
                "source dev-integration/profiles/governed-ai-gateway/scripts/common.sh; "
                "ensure_state_dirs; render_runtime_manifest",
            ],
            cwd=REPO_ROOT,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        documents = list(
            yaml.safe_load_all(
                (
                    state_root
                    / "rendered/governed-ai-gateway-runtime.yaml"
                ).read_text(encoding="utf-8")
            )
        )
        app_data = next(doc["data"] for doc in documents if doc.get("kind") == "ConfigMap" and doc["metadata"]["name"] == "governed-ai-gateway-app")
        materialized = self.audit_root / "materialized-runtime"
        materialized.mkdir()
        for name, content in app_data.items():
            (materialized / name).write_text(content)
        # Exercise imports from the rendered ConfigMap, not the source checkout.
        # A new local dependency must be present in the actual packaged runtime.
        subprocess.run([sys.executable, "-I", "-c", "import sys;sys.path.insert(0,sys.argv[1]);import gateway_app;from profile_request_setup import profile_request_options", str(materialized)], check=True, capture_output=True, text=True)
        policies = {
            document["metadata"]["name"]: document
            for document in documents
            if document.get("kind") == "NetworkPolicy"
        }
        self.assertEqual(
            policies["governed-ai-gateway-default-deny-ingress"]["spec"][
                "ingress"
            ],
            [],
        )
        peers = policies["governed-ai-gateway-admitted-callers"]["spec"][
            "ingress"
        ][0]["from"]
        self.assertEqual(len(peers), 2)
        self.assertIn(
            {
                "namespaceSelector": {
                    "matchLabels": {
                        "kubernetes.io/metadata.name": trusted_namespace
                    }
                },
                "podSelector": {
                    "matchLabels": {
                        "app.kubernetes.io/name": "operator-orchestration-service"
                    }
                },
            },
            peers,
        )

    def test_suspended_work_design_is_denied_before_provider_access(self) -> None:
        resolved = copy.deepcopy(selections())
        profile = resolved["profiles"]["delivery-work-design-advisor-v1"]
        profile["profile_status"] = "suspended"
        profile["profile_activation_allowed"] = False
        profile["activation_eligible"] = False
        adapter = FakeAdapter({"text": "must not be returned"})
        runtime = GatewayRuntime(
            selections=resolved,
            audit_root=self.audit_root,
            compatibility_profile_id="intake-classifier-v1",
            adapters={"delivery-work-design-advisor-v1": adapter},
        )

        status, payload = runtime.invoke(self.work_design_request())

        self.assertEqual(status, 403)
        self.assertEqual(payload["policy_decision"], "deny")
        self.assertIn("profile-not-active", payload["reasons"])
        self.assertEqual(adapter.calls, [])
        event = runtime.latest_audit_event()["latest"]
        self.assertEqual(event["task_kind"], "tree_advice")
        self.assertEqual(event["task_contract_ref"], "oos.delivery-work-design.v1")
        self.assertEqual(event["task_contract_version"], "1.0")

    def test_legacy_intake_response_shape_is_preserved(self) -> None:
        adapter = FakeAdapter(
            {"suggested_decision": "proposed", "confidence": "medium"}
        )
        runtime = GatewayRuntime(
            selections=selections(),
            audit_root=self.audit_root,
            compatibility_profile_id="intake-classifier-v1",
            adapters={"intake-classifier-v1": adapter},
        )

        status, payload = runtime.invoke(self.intake_request())

        self.assertEqual(status, 200)
        self.assertEqual(
            set(payload),
            {
                "profile_id",
                "policy_status",
                "policy_decision",
                "decision_id",
                "generated_at",
                "confidence",
                "caller_id",
                "invocation_path",
                "binding_selection_ref",
                "suggested_decision",
                "audit_ref",
            },
        )
        self.assertEqual(payload["suggested_decision"], "proposed")
        self.assertEqual(payload["confidence"], "medium")
        self.assertEqual(len(adapter.calls), 1)

    def test_independently_activated_work_design_returns_typed_result(self) -> None:
        resolved = copy.deepcopy(selections())
        profile = resolved["profiles"]["delivery-work-design-advisor-v1"]
        profile["profile_status"] = "active"
        profile["binding_status"] = "active"
        profile["profile_activation_allowed"] = True
        profile["activation_eligible"] = True
        adapter = FakeAdapter(
            {
                "confidence": "high",
                "required_operator_action": "review",
                "text": "Keep one outcome per Feature.",
                "draft_reply": {"intent": "answer", "message": "Keep one outcome per Feature.", "edits": []},
                "affected_node_id": "feature-1",
                "patch_proposal": None,
            }
        )
        runtime = GatewayRuntime(
            selections=resolved,
            audit_root=self.audit_root,
            compatibility_profile_id="intake-classifier-v1",
            adapters={"delivery-work-design-advisor-v1": adapter},
        )

        status, payload = runtime.invoke(self.work_design_request())

        self.assertEqual(status, 200)
        self.assertEqual(
            payload["task"],
            {
                "kind": "tree_advice",
                "contract_ref": "oos.delivery-work-design.v1",
                "version": "1.0",
            },
        )
        self.assertEqual(payload["output"]["affected_node_id"], "feature-1")
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(
            adapter.calls[0]["system_prompt"],
            "Review the tree without applying changes.",
        )

    def test_active_refinement_profile_returns_typed_result(self) -> None:
        adapter = FakeAdapter(
            {
                "confidence": "high",
                "required_operator_action": "review",
                "field_key": "definition_of_ready",
                "value": "Repository readiness is current and receipt-bound.",
                "summary": "Use the current readiness receipt.",
                "rationale": "The proposal is specific and independently reviewable.",
            }
        )
        runtime = GatewayRuntime(
            selections=selections(),
            audit_root=self.audit_root,
            compatibility_profile_id="intake-classifier-v1",
            adapters={"delivery-refinement-advisor-v1": adapter},
        )

        status, payload = runtime.invoke(self.refinement_request())

        self.assertEqual(status, 200)
        self.assertEqual(
            payload["task"],
            {
                "kind": "metadata_advice",
                "contract_ref": "oos.delivery-refinement.v1",
                "version": "1.0",
            },
        )
        self.assertEqual(payload["output"]["field_key"], "definition_of_ready")
        self.assertEqual(len(adapter.calls), 1)

    def test_suspended_refinement_is_denied_before_provider_access(self) -> None:
        resolved = copy.deepcopy(selections())
        profile = resolved["profiles"]["delivery-refinement-advisor-v1"]
        profile["profile_status"] = "suspended"
        profile["binding_status"] = "suspended"
        profile["profile_activation_allowed"] = False
        profile["activation_eligible"] = False
        adapter = FakeAdapter({"field_key": "must-not-run"})
        runtime = GatewayRuntime(
            selections=resolved,
            audit_root=self.audit_root,
            compatibility_profile_id="intake-classifier-v1",
            adapters={"delivery-refinement-advisor-v1": adapter},
        )

        status, payload = runtime.invoke(self.refinement_request())

        self.assertEqual(status, 403)
        self.assertEqual(payload["policy_decision"], "deny")
        self.assertIn("profile-not-active", payload["reasons"])
        self.assertEqual(adapter.calls, [])

    def test_readiness_stays_available_when_compatibility_profile_is_suspended(self) -> None:
        resolved = copy.deepcopy(selections())
        intake = resolved["profiles"]["intake-classifier-v1"]
        intake["profile_status"] = "suspended"
        intake["binding_status"] = "suspended"
        intake["profile_activation_allowed"] = False
        intake["activation_eligible"] = False
        work_design = resolved["profiles"]["delivery-work-design-advisor-v1"]
        work_design["profile_status"] = "active"
        work_design["binding_status"] = "active"
        work_design["profile_activation_allowed"] = True
        work_design["activation_eligible"] = True
        runtime = GatewayRuntime(
            selections=resolved,
            audit_root=self.audit_root,
            compatibility_profile_id="intake-classifier-v1",
            adapters={name: FakeAdapter({}) for name in resolved["profiles"]},
        )

        readiness = runtime.readiness()

        self.assertTrue(readiness["ready"])
        self.assertFalse(readiness["compatibility_profile_ready"])
        self.assertEqual(
            readiness["ready_profile_ids"],
            [
                "agent-console-assistant-v1",
                "delivery-refinement-advisor-v1",
                "delivery-work-design-advisor-v1",
                "prototype-source-authoring-v1",
                "source-realization-v1",
            ],
        )
        self.assertFalse(readiness["profiles"]["intake-classifier-v1"]["ready"])
        self.assertTrue(
            readiness["profiles"]["delivery-work-design-advisor-v1"]["ready"]
        )

    def test_readiness_fails_when_no_profile_is_activation_eligible(self) -> None:
        resolved = copy.deepcopy(selections())
        for profile in resolved["profiles"].values():
            profile["profile_status"] = "suspended"
            profile["binding_status"] = "suspended"
            profile["profile_activation_allowed"] = False
            profile["activation_eligible"] = False
        runtime = GatewayRuntime(
            selections=resolved,
            audit_root=self.audit_root,
            compatibility_profile_id="intake-classifier-v1",
            adapters={},
        )

        readiness = runtime.readiness()

        self.assertFalse(readiness["ready"])
        self.assertEqual(readiness["ready_profile_ids"], [])

    def test_only_explicit_standalone_startup_can_build_direct_adapters(self):
        import json
        from unittest.mock import patch
        path = self.audit_root / "profiles.json"
        path.write_text(json.dumps(selections()))
        with patch.dict(os.environ, {"GOVERNED_AI_PROFILE_SELECTIONS_PATH": str(path),
                                    "GOVERNED_AI_AUDIT_ROOT": str(self.audit_root)}, clear=True):
            with self.assertRaises(ValueError):
                GatewayRuntime.from_environment()
            os.environ["GOVERNED_AI_ROUTING_MODE"] = "disabled"
            disabled = GatewayRuntime.from_environment()
            self.assertFalse(disabled.adapters)
            self.assertFalse(disabled.readiness()["ready"])
            self.assertEqual(disabled.invoke({})[1]["reasons"], ["routing-disabled"])
            os.environ["GOVERNED_AI_ROUTING_MODE"] = "standalone"
            self.assertTrue(GatewayRuntime.from_environment().adapters)
            with patch("gateway_app.ModelManagement.from_environment", return_value=object()):
                with self.assertRaises(ValueError):
                    GatewayRuntime.from_environment()

    def test_policy_readiness_follows_each_effective_route_without_claiming_inference(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from model_configuration import ConfigurationError

        resolved = selections()
        adapter = FakeAdapter({})
        adapter.verify_binding = Mock(side_effect=ProviderIntegrityError("old direct binding"))
        runtime = GatewayRuntime(selections=resolved, audit_root=self.audit_root,
            compatibility_profile_id="intake-classifier-v1",
            adapters={name: adapter for name in resolved["profiles"]})
        name = next(k for k, v in runtime.profiles.items() if v["activation_eligible"])
        token = self.audit_root / "management-token"
        token.write_text("test-only")
        config = Mock()
        config.snapshot.return_value = {"revision": 28}
        runtime.management = SimpleNamespace(configuration=config, authority={"token_file": str(token)})
        runtime.profiles["another-preset"] = dict(runtime.profiles[name], capability_id=name)
        config.selection.return_value = {"route": {"primary": {"model_id": "registered"}}}
        observed = runtime.readiness()
        self.assertTrue(observed["profiles"][name]["policy_ready"])
        self.assertTrue(observed["profiles"]["another-preset"]["policy_ready"])
        self.assertFalse(any(call.args[1].startswith("another-preset/") for call in config.selection.call_args_list))
        self.assertTrue(observed["profiles"][name]["ready"])
        self.assertIsNone(observed["profiles"][name]["failure"])
        self.assertIn(name, observed["ready_profile_ids"])
        self.assertNotIn("upstream_model", observed)
        self.assertNotIn("provider_runtime_version", observed["selected_binding"])
        self.assertIn("profile_registry_digest", observed["selected_binding"])
        adapter.verify_binding.assert_not_called()
        self.assertEqual(adapter.calls, [])
        config.selection.return_value = None
        self.assertFalse(runtime.readiness()["profiles"][name]["policy_ready"])
        adapter.verify_binding.side_effect = None
        self.assertEqual(runtime.readiness()["profiles"][name]["failure"], "model-not-configured")
        adapter.verify_binding.assert_not_called()
        config.selection.side_effect = ConfigurationError("invalid-selection", "unsupported effort")
        self.assertFalse(runtime.readiness()["profiles"][name]["policy_ready"])
        token.unlink()
        self.assertFalse(runtime.readiness()["profiles"][name]["policy_ready"])

    def test_readiness_observes_actual_provider_and_deduplicates_binding_without_inference(self):
        from unittest.mock import Mock
        resolved = selections()
        adapter = FakeAdapter({})
        adapter.verify_binding = Mock(return_value={})
        runtime = GatewayRuntime(selections=resolved, audit_root=self.audit_root,
            compatibility_profile_id="intake-classifier-v1",
            adapters={name: adapter for name in resolved["profiles"]})
        self.assertTrue(runtime.readiness()["ready"])
        self.assertEqual(adapter.verify_binding.call_count, 1)
        self.assertEqual(adapter.calls, [])
        for error, code in [(ProviderIntegrityError("version mismatch"), "provider-integrity-failed"),
                            (ProviderUnavailable("unreachable"), "provider-unavailable")]:
            adapter.verify_binding.side_effect = error
            result = runtime.readiness()
            self.assertFalse(result["ready"])
            self.assertEqual(result["ready_profile_ids"], [])
            for name, observed in result["profiles"].items():
                eligible = resolved["profiles"][name]["activation_eligible"]
                self.assertEqual(observed["activation_eligible"], eligible)
                self.assertFalse(observed["ready"])
                if eligible:
                    self.assertEqual(observed["failure"], code)
            self.assertTrue(result["profiles"]["prototype-source-authoring-v1"]["activation_eligible"])


    @staticmethod
    def intake_request() -> dict:
        profile_id = "intake-classifier-v1"
        return {
            "profile_id": profile_id,
            "caller_identity": caller(
                profile_id, "workspace-governance/intake-assist"
            ),
            "operator_identity": {"operator_id": "operator:test"},
            "provider_output_schema_ref": (
                "platform-engineering/security/schemas/"
                "intake-classification-result.schema.json"
            ),
            "input": {"operator_supplied_intake_notes": "Review this entrant."},
        }

    @staticmethod
    def work_design_request() -> dict:
        profile_id = "delivery-work-design-advisor-v1"
        return {
            "profile_id": profile_id,
            "caller_identity": caller(
                profile_id, "operator-orchestration-service/work-design-assist"
            ),
            "operator_identity": {"operator_id": "operator:test"},
            "task": {
                "kind": "tree_advice",
                "contract_ref": "oos.delivery-work-design.v1",
                "version": "1.0",
            },
            "provider_output_schema_ref": (
                "platform-engineering/security/schemas/"
                "delivery-work-design-advice.schema.json"
            ),
            "input": {
                "task_instruction": "Review the tree without applying changes.",
                "operator_prompt": "Check package boundaries.",
                "model_safe_packet": {
                    "packet_ref": "/v1/context/packets/work-design-1",
                    "redaction_receipt_ref": "/v1/context/receipts/work-design-1",
                    "projection_receipt_ref": (
                        "/v1/context/work-design/projections/work-design-1"
                    ),
                    "content": "A bounded model-safe package projection.",
                },
            },
        }

    @staticmethod
    def refinement_request() -> dict:
        profile_id = "delivery-refinement-advisor-v1"
        return {
            "profile_id": profile_id,
            "caller_identity": caller(
                profile_id, "operator-orchestration-service/refinement-assist"
            ),
            "operator_identity": {"operator_id": "operator:test"},
            "task": {
                "kind": "metadata_advice",
                "contract_ref": "oos.delivery-refinement.v1",
                "version": "1.0",
            },
            "provider_output_schema_ref": (
                "platform-engineering/security/schemas/"
                "delivery-refinement-advice.schema.json"
            ),
            "input": {
                "task_instruction": "Suggest a value without applying it.",
                "operator_prompt": "Make the readiness field verifiable.",
                "model_safe_packet": {
                    "packet_ref": "/v1/context/packets/refinement-1",
                    "redaction_receipt_ref": "/v1/context/receipts/refinement-1",
                    "projection_receipt_ref": (
                        "/v1/context/refinement/projections/refinement-1"
                    ),
                    "content": "A bounded model-safe Refinement projection.",
                },
            },
        }


if __name__ == "__main__":
    unittest.main()
