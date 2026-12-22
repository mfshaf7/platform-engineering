#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import base64
import fcntl
from hashlib import sha256
import io
import json
import os
import signal
import time
from pathlib import Path
import tempfile
import threading
import test_console_observation_refresh as observation_tests
from test_console_backend_connection import BackendConnectionTests
from datetime import timedelta
from contextlib import ExitStack, nullcontext
import unittest
import uuid
from unittest.mock import patch
from unittest.mock import Mock
from types import SimpleNamespace
import yaml


SCRIPT = Path(__file__).with_name("console_complete_runtime.py")
SPEC = importlib.util.spec_from_file_location("console_complete_runtime", SCRIPT)
assert SPEC and SPEC.loader
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)
import console_project_runtime_publication as publication


class CompleteRuntimeTests(unittest.TestCase):
    def test_reviewed_project_publication_uses_one_admission_in_broker_and_platform(self):
        decision = {"reviewed_revisions": {"platform-engineering": "a" * 40},
                    "reviewed_trees": {"platform-engineering": "b" * 40}}
        decision_digest = "sha256:" + "c" * 64
        scope = {"installation_id": "local:publication", "project_custody_ref": "project:release",
                 "repository_id": 42, "app_root": "app", "dependency_paths": [], "environment_ref": "devint:release"}
        admission = {"scope": scope, "subject": {"kind": "delivery", "ref": "work-item-42"},
                     "project_ref": "project:release", "data_mib": 32}
        resource = {"cpu_millis": 100, "memory_mib": 128, "temporary_mib": 128, "deadline_seconds": 60}
        aggregate = {**resource, "cpu_millis": 300, "memory_mib": 384, "temporary_mib": 384}
        image = "example.invalid/node@sha256:" + "d" * 64
        settings = {
            "recipe": {"image": image, "transfer_image": image, "build": resource, "serve": resource,
                       "aggregate": aggregate, "storage_mib": 512, "output_mib": 64, "run_port": 3000},
            "source_limits": {"max_files": 32, "max_bytes": 65536, "max_manifest_bytes": 65536},
            "input_mib": 64, "cache_mib": 64, "cache_bytes": 65536, "cache_expanded_bytes": 65536,
        }
        raw = json.dumps({"settings": settings, "admissions": [admission]}).encode()
        acceptance = {"status": "accepted", "gate_id": publication.GATE,
                      "reviewed_revisions": decision["reviewed_revisions"],
                      "reviewed_platform_tree": decision["reviewed_trees"]["platform-engineering"],
                      "configuration_digest": "sha256:" + sha256(raw).hexdigest()}

        def review(values):
            return "---\n" + yaml.safe_dump({"project_runtime_activation": values}) + "---\n"

        with tempfile.TemporaryDirectory() as private:
            root = Path(private)
            source = root / publication.CONFIGURATION_FILE
            source.write_bytes(raw)
            source.chmod(0o600)
            configured = publication.resolve(review(acceptance), decision, decision_digest, root)
            binding = json.loads(publication.broker_environment(configured).partition("=")[2])
            self.assertEqual(binding, [{key: admission[key] for key in ("scope", "subject", "project_ref")}])
            provider = runtime.provider.ProjectRuntimeProvider.from_policy({
                "runtime_state_root": str(root), "security": {"decision_digest": decision_digest},
                "project_runtime": configured,
            }, runtime.provider.OperationStore(root / "operations"))
            self.assertEqual(provider.admit(scope), {**admission, "security_decision_digest": decision_digest,
                                                    "visibility": "internal", "lane": "local-dev-integration"})
            with self.assertRaisesRegex(runtime.provider.ProjectRuntimeError, "does not match"):
                provider.admit({**scope, "repository_id": 43})
            with self.assertRaisesRegex(RuntimeError, "does not cover"):
                publication.resolve(review({**acceptance, "reviewed_platform_tree": "e" * 40}),
                                    decision, decision_digest, root)
            source.write_bytes(raw + b" ")
            with self.assertRaisesRegex(RuntimeError, "reviewed private"):
                publication.resolve(review(acceptance), decision, decision_digest, root)
            self.assertIsNone(publication.resolve(review({**acceptance, "status": "revoked"}),
                                                  decision, decision_digest, root))
            self.assertEqual(publication.broker_environment(None), publication.BINDINGS_ENV + "-")
            self.assertIsNone(publication.resolve("# Existing review", decision, decision_digest, root))

    def test_connection_refresh_requires_accepted_source_and_preserves_owner_runtime(self):
        policy = self.accepted_policy()
        with (
            patch.object(runtime, "resolve_security_decision", return_value=(policy, {})) as resolve,
            patch.object(runtime, "require_activation_allowed") as allowed,
            patch.object(runtime, "write_resolved_policies") as policies,
            patch.object(runtime, "run") as run,
            patch.object(runtime, "receipt", return_value=Path("receipt")),
            patch.object(runtime, "deliver_repository_provisioning_identity") as credentials,
            patch.object(runtime, "composition_command") as composition,
        ):
            runtime.refresh_connections(policy)
            resolve.assert_called_once_with(policy)
            allowed.assert_called_once_with(policy)
            policies.assert_called_once_with(policy, {})
            commands = [call.args[0] for call in run.call_args_list if call.args[0][0] != "git"]
            self.assertEqual(len(commands), 1)
            self.assertIn("refresh-connections", commands[0])
            credentials.assert_not_called()
            composition.assert_not_called()

    def test_provider_checks_require_same_boot_successful_core_signal(self):
        policy = self.accepted_policy()
        policy["model_management"] = {"enabled": True}
        with tempfile.TemporaryDirectory() as directory, patch.object(runtime, "STATE_ROOT", Path(directory)), patch.object(runtime.model_management, "refresh_health") as probe:
            self.assertIsNone(runtime.refresh_provider_health(policy)); probe.assert_not_called()
            marker = {"boot_id": "previous-boot", "security_decision_digest": policy["security"]["decision_digest"]}
            (Path(directory) / "core-online.json").write_text(json.dumps(marker))
            self.assertIsNone(runtime.refresh_provider_health(policy)); probe.assert_not_called()
            marker["boot_id"] = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            (Path(directory) / "core-online.json").write_text(json.dumps(marker))
            runtime.refresh_provider_health(policy); probe.assert_called_once()

    def test_core_status_does_not_require_unused_legacy_provider(self):
        policy = self.accepted_policy()
        policy["model_management"] = {"enabled": True}
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            stack.enter_context(patch.object(runtime, "STATE_ROOT", Path(directory)))
            stack.enter_context(patch.object(runtime, "resolve_security_decision", return_value=(policy, {})))
            for name in ["require_materialized_policy", "require_activation_allowed"]:
                stack.enter_context(patch.object(runtime, name))
            stack.enter_context(patch.object(runtime, "run", return_value=SimpleNamespace(returncode=0)))
            stack.enter_context(patch.object(runtime, "composition_command", return_value=[]))
            stack.enter_context(patch.object(runtime, "cross_domain_command", return_value=[]))
            stack.enter_context(patch.object(runtime, "repo_path", side_effect=lambda name: Path("/synthetic") / name))
            stack.enter_context(patch.object(runtime, "require_current_provider", return_value={"catalog_id": "synthetic", "source_version": "synthetic", "subjects": []}))
            stack.enter_context(patch.object(runtime, "console_operations", return_value={"mode": "live", "status": "ready"}))
            for name in ["repository_provisioning_status", "record_binding_status", "require_console_primary_records", "require_console_operator_bindings", "require_publication_owner_bindings", "require_console_publication_mode", "require_model_management_runtime"]:
                stack.enter_context(patch.object(runtime, name, return_value={}))
            stack.enter_context(patch.object(runtime, "workflow_credential_manager", return_value=SimpleNamespace(status=lambda: {})))
            for owner in [runtime.profile_requests, runtime.observation_refresh, runtime.durable_composition]:
                stack.enter_context(patch.object(owner, "status", return_value={}))
            legacy = stack.enter_context(patch.object(runtime, "require_source_realization_profile", side_effect=RuntimeError("unused provider offline")))
            result = runtime.status(policy)
            self.assertTrue(json.loads(result.read_text())["proof"]["core_online"])
            legacy.assert_not_called()

    def test_composition_output_survives_controller_termination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            child = root / "dev_integration.py"
            child.write_text("import time\nprint('worker preparation still running', flush=True)\ntime.sleep(30)\n")
            driver = (
                "import sys; from pathlib import Path; "
                "sys.path.insert(0, str(Path(sys.argv[1]).parent)); "
                "import console_complete_runtime as r; "
                "r.PRIVATE_ROOT=Path(sys.argv[2]); "
                "r.run([sys.executable,sys.argv[3],'up','--composition','test'])"
            )
            process = runtime.subprocess.Popen(
                [runtime.sys.executable, "-c", driver, str(SCRIPT), str(root / "private"), str(child)],
                stdout=runtime.subprocess.PIPE, stderr=runtime.subprocess.PIPE,
                start_new_session=True,
            )
            try:
                deadline = time.monotonic() + 10
                logs = []
                while time.monotonic() < deadline:
                    logs = list((root / "private/startup-logs").glob("composition-*.log"))
                    if logs and "worker preparation still running" in logs[0].read_text():
                        break
                    time.sleep(0.02)
                self.assertTrue(logs, "startup output must exist before the controller exits")
                self.assertIn("worker preparation still running", logs[0].read_text())
                self.assertEqual(logs[0].stat().st_mode & 0o777, 0o600)
                os.killpg(process.pid, signal.SIGTERM)
                process.communicate(timeout=5)
                self.assertNotEqual(process.returncode, 0)
                self.assertIn("worker preparation still running", logs[0].read_text())
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.communicate(timeout=5)

    def setUp(self):
        # The evidence executor intentionally removes ambient USER/DEVINT
        # identity. Unit tests bind their fixture principal explicitly instead
        # of depending on the developer terminal or a CI runner account.
        identity = runtime.validate_policy()["platform_operation_provider"]["operator_id"]
        environment = patch.dict(os.environ, {"DEVINT_OPERATOR": identity.removeprefix("operator:")})
        environment.start()
        self.addCleanup(environment.stop)
        self.dependency_wait = runtime.wait_runtime_dependencies
        readiness = patch.object(runtime, "wait_runtime_dependencies")
        readiness.start()
        self.addCleanup(readiness.stop)
        receipts = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='console-runtime-unit-receipts-')))
        self.enterContext(patch.object(runtime, 'RECEIPT_ROOT', receipts))
        # Even precondition-failure tests invalidate a core signal. Keep those
        # effects inside the unit sandbox, never the operator's live state.
        self.enterContext(patch.object(runtime, 'STATE_ROOT', receipts / 'state'))
        for name, value in [('startup', {'checked_images': 1}), ('confirmed', {}), ('maintenance', False)]:
            boundary = patch.object(runtime.artifact_recovery, name, return_value=value)
            boundary.start(); self.addCleanup(boundary.stop)

    def test_cold_dependencies_wait_until_both_real_prerequisites_are_ready(self):
        def probe(command, **kwargs):
            self.assertLessEqual(kwargs["timeout"], 5)
            self.assertEqual(command[0], "/controlled/" + ("docker" if "info" in command else "k3s"))
            if "info" in command:
                return runtime.subprocess.CompletedProcess(command, next(docker_codes), "29.8.2", "")
            return runtime.subprocess.CompletedProcess(command, 0, "ok", "")
        docker_codes = iter([1, 0])
        with (patch.object(runtime.shutil, "which", side_effect=lambda name, **kw: "/controlled/" + name),
              patch.object(runtime.subprocess, "run", side_effect=probe) as commands,
              patch.object(runtime.time, "sleep") as sleep):
            self.dependency_wait(runtime.validate_policy())
        self.assertEqual(commands.call_count, 4)
        sleep.assert_called_once()

    def test_docker_integration_arrives_after_old_deadline_then_daemon_starts(self):
        clock = [0]
        def lookup(name, *, path):
            self.assertEqual(path, runtime.provider_service_path())
            return None if name == "docker" and clock[0] < 140 else "/controlled/" + name
        def probe(command, **kwargs):
            if command[0] == "/controlled/docker":
                return runtime.subprocess.CompletedProcess(command, int(clock[0] < 150), "29", "")
            return runtime.subprocess.CompletedProcess(command, 0, "ok", "")
        def tick(seconds):
            clock[0] += seconds
        with (patch.object(runtime.shutil, "which", side_effect=lookup),
              patch.object(runtime.time, "monotonic", side_effect=lambda: clock[0]),
              patch.object(runtime.time, "sleep", side_effect=tick),
              patch.object(runtime.subprocess, "run", side_effect=probe)):
            policy = runtime.validate_policy()
            runtime.require_provider_tools(policy, defer_docker=True)
            self.dependency_wait(policy)
            runtime.require_provider_tools(policy)
        self.assertEqual(clock[0], 150)

    def test_missing_docker_cli_stays_bounded(self):
        with (patch.object(runtime.shutil, "which", return_value=None),
              patch.object(runtime.subprocess, "run") as probe):
            with self.assertRaisesRegex(runtime.RuntimeError, "docker unavailable"):
                self.dependency_wait(runtime.validate_policy(), timeout_seconds=0)
            probe.assert_not_called()

    def test_scheduled_renewal_cannot_race_supervisor_retry_or_disable_latched_recovery(self):
        policy = self.accepted_policy()
        with (tempfile.TemporaryDirectory() as root,
              patch.object(runtime, "STATE_ROOT", Path(root)),
              patch.object(runtime, "resolve_maintenance", return_value=policy),
              patch.object(runtime.scheduled_release, "profile_workspace", return_value=nullcontext(Path(root))),

              patch.object(runtime.artifact_recovery, "journal", return_value={"state": "healthy"}) as journal,
              patch.object(runtime.artifact_recovery, "maintenance", return_value=True) as maintenance,
              patch.object(runtime, "receipt")):
            marker = Path(root) / "core-online.json"
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            digest = policy["security"]["decision_digest"]
            for value in (None, {}, {"boot_id":"old", "security_decision_digest":digest},
                          {"boot_id":boot, "security_decision_digest":"old"}):
                if value is not None:
                    marker.write_text(json.dumps(value))
                with self.assertRaises(runtime.LifecycleBusy):
                    runtime.refresh_repository_credentials(policy, scheduled=True)
            maintenance.assert_not_called()
            marker.write_text(json.dumps({"boot_id":boot, "security_decision_digest":digest}))
            runtime.refresh_repository_credentials(policy, scheduled=True)
            marker.unlink()
            journal.return_value = {"state": "operator-required"}
            runtime.refresh_repository_credentials(policy, scheduled=True)
            self.assertEqual(maintenance.call_count, 2)
            maintenance.return_value = False
            with patch.object(runtime, "maintain_credentials") as renew:
                with self.assertRaises(runtime.LifecycleBusy):
                    runtime.refresh_repository_credentials(policy, scheduled=True)
                renew.assert_not_called()

    def test_dependency_failure_is_bounded_and_does_not_emit_raw_errors(self):
        with (patch.object(runtime.shutil, "which", side_effect=lambda name, **kw: "/controlled/" + name),
              patch.object(runtime.subprocess, "run", return_value=runtime.subprocess.CompletedProcess([], 1, "", "private diagnostic"))):
            with self.assertRaisesRegex(runtime.RuntimeError, "prerequisites unavailable: Docker daemon, Kubernetes API"):
                self.dependency_wait(runtime.validate_policy(), timeout_seconds=0)

    def test_dependency_probe_handles_timeout_and_rejects_foreign_ready_body(self):
        with (patch.object(runtime.shutil, "which", side_effect=lambda name, **kw: "/controlled/" + name),
              patch.object(runtime.subprocess, "run", side_effect=[
                  runtime.subprocess.TimeoutExpired("docker", 1),
                  runtime.subprocess.CompletedProcess([], 0, "not-ready", "")])):
            with self.assertRaisesRegex(runtime.RuntimeError, "Docker daemon, Kubernetes API"):
                self.dependency_wait(runtime.validate_policy(), timeout_seconds=0)

    def test_unready_boot_dependencies_fail_before_configuration_or_credentials(self):
        policy = self.accepted_policy()
        with ExitStack() as stack:
            stack.enter_context(patch.object(runtime, "resolve_security_decision", return_value=(policy, {})))
            stack.enter_context(patch.object(runtime, "require_activation_allowed"))
            stack.enter_context(patch.object(runtime, "require_provider_tools"))
            stack.enter_context(patch.object(runtime, "wait_runtime_dependencies",
                side_effect=runtime.RuntimeError("startup prerequisites unavailable")))
            effects = [stack.enter_context(patch.object(runtime, name)) for name in
                ("write_resolved_policies", "write_composition_supervisor", "refresh_record_authorities",
                 "deliver_repository_provisioning_identity", "credential", "write_provider_unit", "run")]
            image = stack.enter_context(patch.object(runtime.model_management, "prepare"))
            with self.assertRaisesRegex(runtime.RuntimeError, "startup prerequisites unavailable"):
                runtime.activate(policy)
            for effect in [*effects, image]:
                effect.assert_not_called()

    def test_model_management_status_uses_authenticated_console_read_and_no_previous_request(self):
        policy = runtime.validate_policy()
        config = {"backends": {}, "models": {}, "default": None, "overrides": {}}
        value = {"schema_version": 1, "backends": [{"backend_id": "local-ollama", "provider": "ollama"},
                                                  {"backend_id": "managed-codex", "provider": "codex-app-server"}],
                 "configuration": {"revision": 0, "current_revision": 0, "digest": runtime.provider.canonical_digest(config), "configuration": config}}
        with patch.object(runtime, "urlopen", return_value=io.BytesIO(json.dumps(value).encode())) as read:
            result = runtime.require_model_management_runtime(policy)
        self.assertTrue(result["management_api_current"])
        self.assertEqual(result["verified_registration_count"], 0)
        self.assertEqual(result["provider_health"], "not-probed")
        request = read.call_args.args[0]
        self.assertEqual(request.get_header("Origin"), "http://127.0.0.1:3317")
        self.assertEqual(request.get_method(), "GET")
        self.assertFalse(result["registered_routing_confirmed"])
        value["routing"] = {"configuration_revision": 0, "configuration_digest": value["configuration"]["digest"],
                            "unassigned_behavior": "block"}
        standard = value["backends"]
        optional = [{"backend_id": f"api-{index:032x}", "provider": provider, "experimental": True}
                    for index, provider in enumerate(("claude-api", "deepseek-api", "glm-api"))]
        value["backends"] = standard + optional
        with patch.object(runtime, "urlopen", return_value=io.BytesIO(json.dumps(value).encode())):
            self.assertTrue(runtime.require_model_management_runtime(policy)["registered_routing_confirmed"])
        for bad in (standard[:1], standard + standard, standard + [dict(optional[0], provider="unreviewed")],
                    standard + [dict(optional[0], experimental=False)], standard + [dict(optional[0], backend_id="unknown")]):
            with patch.object(runtime, "urlopen", return_value=io.BytesIO(json.dumps(dict(value, backends=bad)).encode())):
                with self.assertRaises(runtime.RuntimeError): runtime.require_model_management_runtime(policy)
        value["configuration"]["digest"] = "sha256:" + "0" * 64
        with patch.object(runtime, "urlopen", return_value=io.BytesIO(json.dumps(value).encode())):
            with self.assertRaises(runtime.RuntimeError): runtime.require_model_management_runtime(policy)

    def test_provider_tools_use_only_the_controlled_service_path(self):
        with patch.object(runtime.Path, "home", return_value=Path("/operator")), patch.dict(os.environ, {"PATH": "/untrusted"}):
            path = runtime.provider_service_path()
            self.assertEqual(path, "/operator/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
            with patch.object(runtime.shutil, "which", return_value="/resolved/tool") as which:
                runtime.require_provider_tools()
            self.assertEqual(which.call_args_list, [unittest.mock.call(name, path=path) for name in ("vault", "openssl", "git", "k3s", "docker")])

    def test_native_lifecycle_checks_service_node_without_requiring_optional_tooling_for_core(self):
        with patch.object(runtime.shutil,'which',side_effect=lambda name,**kwargs:None if name=='node' else '/resolved/tool'):
            runtime.require_provider_tools({'purpose_profiles':{'lifecycle':{'enabled':False}}})
            with self.assertRaisesRegex(runtime.RuntimeError,'required tools unavailable: node'):
                runtime.require_provider_tools({'purpose_profiles':{'lifecycle':{'enabled':True}}})

    def test_missing_provider_tools_deny_activation_before_runtime_effects(self):
        policy = self.accepted_policy()
        with ExitStack() as stack:
            stack.enter_context(patch.object(runtime, "resolve_security_decision", return_value=(policy, {})))
            admission = stack.enter_context(patch.object(runtime, "require_activation_allowed"))
            effects = [stack.enter_context(patch.object(runtime, name)) for name in
                       ("write_resolved_policies", "write_composition_supervisor", "refresh_record_authorities", "run", "credential", "deliver_repository_provisioning_identity", "write_provider_unit")]
            stack.enter_context(patch.object(runtime.shutil, "which", side_effect=lambda name, **kwargs: None if name == "vault" else "/resolved/tool"))
            with self.assertRaisesRegex(runtime.RuntimeError, "required tools unavailable: vault"):
                runtime.activate(policy)
            admission.assert_called_once_with(policy)
            for effect in effects:
                effect.assert_not_called()

    def test_missing_provider_tools_deny_normal_activation_before_supervisor_restart(self):
        policy = self.accepted_policy()
        with (patch.object(runtime.sys, "argv", ["complete-runtime", "activate"]),
              patch.object(runtime, "validate_policy", return_value=policy),
              patch.object(runtime, "resolve_security_decision", return_value=(policy, {})),
              patch.object(runtime, "require_activation_allowed"),
              patch.object(runtime, "inside_composition_supervisor", return_value=False),
              patch.object(runtime.shutil, "which", return_value=None),
              patch.object(runtime, "write_composition_supervisor") as supervisor,
              patch.object(runtime, "run") as commands,
              patch.object(runtime.sys, "stderr", io.StringIO()) as errors):
            self.assertEqual(runtime.main(), 1)
            self.assertIn("required tools unavailable", errors.getvalue())
            supervisor.assert_not_called()
            commands.assert_not_called()

    def test_current_provider_is_not_restarted_during_same_source_callback(self):
        policy = self.accepted_policy()
        catalog = runtime.provider.capability_catalog(policy, policy["security"]["platform_revision"], activated=True)
        with patch.object(runtime, "credential", return_value="synthetic-secret"), patch.object(runtime, "provider_catalog", return_value=catalog), patch.object(runtime, "run") as commands:
            self.assertEqual(runtime.require_current_provider(policy), catalog)
            runtime.refresh_stale_provider(policy)
            commands.assert_not_called()

    def test_self_declared_current_catalog_does_not_hide_wrong_source_or_unavailable_capabilities(self):
        policy = self.accepted_policy()
        current = runtime.provider.capability_catalog(policy, policy["security"]["platform_revision"], activated=True)
        stale = runtime.provider.capability_catalog(policy, "9" * 40, activated=True)
        unavailable = runtime.provider.capability_catalog(policy, policy["security"]["platform_revision"], activated=False)
        missing = json.loads(json.dumps(current)); missing["subjects"][0]["capabilities"].pop()
        malformed = json.loads(json.dumps(current)); malformed["subjects"][0]["capabilities"] = None
        for catalog in (stale, unavailable, missing, malformed):
            with self.subTest(catalog=catalog), patch.object(runtime, "credential", return_value="synthetic-secret"), patch.object(runtime, "provider_catalog", return_value=catalog):
                with self.assertRaises(runtime.RuntimeError):
                    runtime.require_current_provider(policy)

    def test_stale_provider_refreshes_once_and_waits_for_real_ready_readback(self):
        policy = self.accepted_policy()
        current = runtime.provider.capability_catalog(policy, policy["security"]["platform_revision"], activated=True)
        stale = runtime.provider.capability_catalog(policy, "9" * 40, activated=True)
        with (patch.object(runtime, "credential", return_value="synthetic-secret"),
              patch.object(runtime, "provider_catalog", side_effect=[stale, runtime.RuntimeError("starting"), current]) as read_catalog,
              patch.object(runtime, "run") as commands,
              patch.object(runtime.time, "monotonic", side_effect=[0, 1, 2]),
              patch.object(runtime.time, "sleep")):
            runtime.refresh_stale_provider(policy)
            commands.assert_called_once_with(["systemctl", "--user", "restart", runtime.UNIT_NAME])
            self.assertEqual(read_catalog.call_count, 3)

    def test_persistent_stale_provider_is_bounded_failure_not_an_endless_restart_loop(self):
        policy = self.accepted_policy()
        stale = runtime.provider.capability_catalog(policy, "9" * 40, activated=True)
        with (patch.object(runtime, "credential", return_value="synthetic-secret"),
              patch.object(runtime, "provider_catalog", return_value=stale),
              patch.object(runtime, "run") as commands,
              patch.object(runtime.time, "monotonic", side_effect=[0, 1, 31]),
              patch.object(runtime.time, "sleep")):
            with self.assertRaisesRegex(runtime.RuntimeError, "bounded refresh"):
                runtime.refresh_stale_provider(policy)
            commands.assert_called_once_with(["systemctl", "--user", "restart", runtime.UNIT_NAME])

    def test_activation_refreshes_after_current_marker_and_before_success_status(self):
        for frontend_seconds, finishing_seconds, source_available in ((0, 0, True), (360, 0, True), (0, 360, True), (360, 360, True), (360, 360, False)):
            with self.subTest(frontend_seconds=frontend_seconds, finishing_seconds=finishing_seconds, source_available=source_available), ExitStack() as stack:
                policy = self.accepted_policy(); events = []
                policy["instance_records"] = {"enabled": True}
                clock = {"now": 0, "valid_until": 300}
                ignored = ("write_resolved_policies", "require_activation_allowed", "require_provider_tools", "require_publication_owner_bindings", "write_composition_supervisor", "write_provider_unit", "apply_kubernetes_binding", "apply_record_authority_binding")
                root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='console-recovery-order-')))
                policy['runtime_state_root'] = str(root)
                stack.enter_context(patch.object(runtime, 'STATE_ROOT', root))
                runtime.artifact_recovery.save(root, {'state': 'restored-awaiting-readiness'})
                before = runtime.provider.capability_catalog(policy, 'c'*40, activated=True)
                self.assertTrue(any(not item['available'] for item in before['subjects'][0]['capabilities']))
                def confirmed(value):
                    runtime.artifact_recovery.save(value, {'state': 'healthy'})
                    events.append('artifact-consumers-ready')
                def run(command, **kwargs):
                    if command == []:
                        events.append('composition-up')
                    if command == ['frontend-activate']:
                        clock['now'] += frontend_seconds
                        events.append('frontend-ready')
                    return SimpleNamespace(returncode=0)
                def refresh_sources(value):
                    if clock['now'] >= 360 and not source_available:
                        raise runtime.record_authority.RecordAuthorityError('provider unavailable')
                    clock['valid_until'] = clock['now'] + 300
                def status(value, **kwargs):
                    if clock['now'] >= clock['valid_until']:
                        raise runtime.record_authority.RecordAuthorityError('source expired during frontend preparation')
                    events.append('status')
                    (root / 'core-online.json').write_text('{}')
                def finish(*args, _name, **kwargs):
                    events.append(_name)
                    if _name == 'write_repository_refresh_units':
                        clock['now'] += finishing_seconds
                        return root / 'scheduled' / ('a' * 40)
                stack.enter_context(patch.object(runtime.artifact_recovery, 'confirmed', side_effect=confirmed))
                for name in ignored: stack.enter_context(patch.object(runtime, name))
                stack.enter_context(patch.object(runtime, 'run', side_effect=run))
                stack.enter_context(patch.object(runtime, 'refresh_record_authorities', side_effect=refresh_sources))
                check_status = stack.enter_context(patch.object(runtime, 'status', side_effect=status))
                stack.enter_context(patch.object(runtime, "resolve_security_decision", return_value=(policy, {})))
                stack.enter_context(patch.object(runtime, "repo_path", return_value=runtime.REPO_ROOT))
                stack.enter_context(patch.object(runtime, "composition_command", return_value=[]))
                stack.enter_context(patch.object(runtime.instance_records, "prepare", side_effect=lambda *a, **kw: events.append('private-records-prepared')))
                stack.enter_context(patch.object(runtime.instance_records, "bind", side_effect=lambda *a, **kw: events.append('private-records-bound')))
                stack.enter_context(patch.object(runtime, "cross_domain_command", return_value=['frontend-activate']))
                stack.enter_context(patch.object(runtime, "deliver_repository_provisioning_identity", return_value={"token_expires_at": "synthetic-expiry"}))
                stack.enter_context(patch.object(runtime, "workflow_credential_manager"))
                stack.enter_context(patch.object(runtime, "credential", return_value="synthetic-secret"))
                stack.enter_context(patch.object(runtime, "cni_gateway", return_value="127.0.0.1"))
                for name in ("write_active_marker", "refresh_stale_provider", "write_repository_refresh_units"):
                    stack.enter_context(patch.object(runtime, name, side_effect=lambda *args, _name=name, **kwargs: finish(*args, _name=_name, **kwargs)))
                if source_available:
                    runtime.activate(policy)
                    catalog = runtime.provider.capability_catalog(policy, 'c'*40, activated=True)
                    self.assertTrue(all(item['available'] for item in catalog['subjects'][0]['capabilities']))
                    self.assertEqual(events, ['private-records-prepared', 'composition-up', 'private-records-bound', 'frontend-ready', 'artifact-consumers-ready', "write_active_marker", "refresh_stale_provider", "write_repository_refresh_units", "status"])
                    self.assertTrue((root / 'core-online.json').is_file())
                else:
                    with self.assertRaisesRegex(runtime.record_authority.RecordAuthorityError, 'provider unavailable'):
                        runtime.activate(policy)
                    check_status.assert_not_called()
                    self.assertFalse((root / 'core-online.json').exists())

    def test_publication_projection_uses_the_existing_decision_and_reviewed_authority(self):
        policy = self.accepted_policy()
        binding = runtime.publication_console_binding(policy)
        self.assertEqual(binding["authority_revision"], policy["security"]["reviewed_revisions"]["workspace-governance"])
        decision = runtime.yaml.safe_load((runtime.PRODUCT_ROOT / "product-publication-commissioning-policy.yaml").read_text())["product_publication"]["security_decision"]
        self.assertEqual(binding["security_decision_uri"], decision["uri"])
        self.assertEqual(binding["security_decision_digest"], decision["digest"])
        self.assertEqual(binding["security_decision_revision"], decision["revision"])
        self.assertEqual(runtime.resolved_activation_policy(policy)["console_publication"], binding)
        changed = {"product_publication": {"security_decision": {**decision, "approved_target_postures": ["public"]}}}
        with patch.object(runtime.yaml, "safe_load", return_value=changed):
            with self.assertRaisesRegex(runtime.RuntimeError, "target boundary"):
                runtime.publication_console_binding(policy)

    @patch.object(runtime, "repo_path", return_value=Path("/synthetic/oos"))
    def test_publication_readback_requires_both_existing_gates_and_exact_source_decision(self, _repo):
        policy = self.accepted_policy()
        binding = runtime.publication_console_binding(policy)
        source = {"runtime_activation": True, "allowed_target_postures": ["unlisted", "internal", "archived"],
                  "security_authority": {"decision_uri": binding["security_decision_uri"],
                    "decision_digest": binding["security_decision_digest"], "decision_revision": binding["security_decision_revision"]}}
        with patch.object(runtime, "_git_file", return_value=json.dumps(source)) as git_read:
            for oos, wgcf in ((True, True), (False, True), (True, False)):
                with self.subTest(oos=oos, wgcf=wgcf), patch.object(runtime, "run", side_effect=[
                    SimpleNamespace(stdout=json.dumps({"matched": oos})), SimpleNamespace(stdout=json.dumps({"enabled": wgcf}))]) as commands:
                    if oos and wgcf:
                        self.assertEqual(runtime.require_publication_owner_bindings(policy), {"oos_enabled_and_bound": True, "wgcf_enabled": True})
                    else:
                        with self.assertRaisesRegex(runtime.RuntimeError, "enablement or exact Security binding"):
                            runtime.require_publication_owner_bindings(policy)
                    for call in commands.call_args_list:
                        self.assertIn("exec", call.args[0])
                        self.assertNotIn("apply", call.args[0])
                        self.assertNotIn("patch", call.args[0])
            self.assertEqual(git_read.call_args.args[1:], (policy["security"]["reviewed_revisions"]["operator-orchestration-service"], "contracts/product-publication/manifest.json"))
        for changed in ({**source, "runtime_activation": False}, {**source, "allowed_target_postures": ["public"]},
                        {**source, "security_authority": {**source["security_authority"], "decision_digest": "sha256:" + "0" * 64}}):
            with self.subTest(changed=changed), patch.object(runtime, "_git_file", return_value=json.dumps(changed)), patch.object(runtime, "run") as commands:
                with self.assertRaisesRegex(runtime.RuntimeError, "reviewed OOS Publication source"):
                    runtime.require_publication_owner_bindings(policy)
                commands.assert_not_called()

    def test_publication_mode_cannot_certify_preview_or_malformed_state(self):
        policy = self.accepted_policy()
        for value in ({"mode": "live", "reason_code": None}, {"mode": "disconnected-preview", "reason_code": "console_product_publication_not_selected"},
                      {"mode": "live"}, {"mode": "live", "reason_code": "invalid"}, {}):
            response = unittest.mock.MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(value).encode()
            with self.subTest(value=value), patch.object(runtime, "urlopen", return_value=response):
                if value == {"mode": "live", "reason_code": None}:
                    self.assertEqual(runtime.require_console_publication_mode(policy), {"console_mode": "live"})
                else:
                    with self.assertRaisesRegex(runtime.RuntimeError, "preview is not readiness"):
                        runtime.require_console_publication_mode(policy)
        with patch.object(runtime, "urlopen", side_effect=runtime.URLError("unavailable")):
            with self.assertRaisesRegex(runtime.RuntimeError, "route is unavailable"):
                runtime.require_console_publication_mode(policy)

    def test_current_operator_policies_match_native_source_identity_without_aliases(self):
        policy = runtime.validate_policy()
        identity = runtime.require_operator_policy(policy)
        principals = runtime.session_projection.load_policy().principals
        self.assertEqual([p.operator for p in principals.values() if p.reference == identity], ["mfshaf7"])
        self.assertEqual(identity, "operator:mfshaf7")
        wrong = json.loads(json.dumps(policy))
        wrong["platform_operation_provider"]["operator_id"] = "operator:workspace-owner"
        with self.assertRaisesRegex(runtime.RuntimeError, "bindings disagree"):
            runtime.require_operator_policy(wrong)
        with patch.object(runtime.provider, "require_security_activation"), patch.object(runtime.provider, "git_head", return_value="a" * 40):
            with patch.object(runtime, "operator", return_value="mfshaf7"):
                runtime.require_activation_allowed(policy)
            with patch.object(runtime, "operator", return_value="someone-else"):
                with self.assertRaisesRegex(runtime.RuntimeError, "selected dev-integration operator"):
                    runtime.require_activation_allowed(policy)

    def test_each_commissioned_operator_policy_is_checked_against_the_principal(self):
        policy = runtime.validate_policy()
        files = ("session-projection-policy.yaml", "product-publication-commissioning-policy.yaml",
                 "proposal-target-commissioning-policy.yaml", "repository-catalog-commissioning-policy.yaml")
        for changed in files:
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for filename in files:
                    runtime.shutil.copyfile(runtime.PRODUCT_ROOT / filename, root / filename)
                path = root / changed
                value = runtime.yaml.safe_load(path.read_text())
                if changed == "session-projection-policy.yaml":
                    value["principals"]["mfshaf7"]["reference"] = "operator:workspace-owner"
                else:
                    value["session"]["operator_id"] = "operator:workspace-owner"
                path.write_text(runtime.yaml.safe_dump(value))
                with patch.object(runtime, "PRODUCT_ROOT", root):
                    with self.assertRaisesRegex(runtime.RuntimeError, "disagree"):
                        runtime.require_operator_policy(policy)

    def test_actual_node_readback_checks_every_operator_family_without_environment_values(self):
        policy = runtime.validate_policy()
        identity = runtime.require_operator_policy(policy)
        maps = {name: json.dumps({runtime.CONSOLE_CALLER: identity}) for name in runtime.CONSOLE_OPERATOR_FAMILIES}
        def execute_node(args, **kwargs):
            self.assertEqual(args[:2], ["k3s", "kubectl"])
            self.assertIn("exec", args)
            self.assertNotIn("caller-secret", args[-1])
            return runtime.subprocess.run(["node", "-e", args[-1]], env={"PATH": os.environ["PATH"], **maps}, capture_output=True, text=True, check=True)
        with patch.object(runtime, "run", side_effect=execute_node):
            proof = runtime.require_console_operator_bindings(policy)
            self.assertTrue(proof["consistent"])
            self.assertEqual(set(proof["families"]), set(runtime.CONSOLE_OPERATOR_FAMILIES))
            for name in runtime.CONSOLE_OPERATOR_FAMILIES:
                original = maps[name]
                for invalid in (json.dumps({runtime.CONSOLE_CALLER: "operator:workspace-owner"}), "{", "{}"):
                    with self.subTest(name=name, invalid=invalid):
                        maps[name] = invalid
                        with self.assertRaisesRegex(runtime.RuntimeError, "live Console workflow operator bindings disagree"):
                            runtime.require_console_operator_bindings(policy)
                maps[name] = original

    def test_record_group_keeps_unchanged_checkpoints_and_invalidates_peers_on_change_or_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            owners = sorted(runtime.record_authority.OWNERS)
            files = {owner: root / owner / ".git" / runtime.record_authority.CHECKPOINT for owner in owners}
            for file in files.values():
                file.parent.mkdir(parents=True)
                file.write_text("prior accepted checkpoint")
            policy = {"security": {"reviewed_revisions": {owner: "a" * 40 for owner in owners}}}
            calls = []
            change = False
            fail = False
            def refresh(cache, source, owner, reviewed, *, before_change):
                calls.append(owner)
                if fail:
                    raise runtime.record_authority.RecordAuthorityError("offline")
                if change and owner == owners[-1]:
                    before_change()
                    self.assertTrue(all(not file.exists() for file in files.values()))
                elif not change:
                    self.assertTrue(all(file.exists() for file in files.values()))
                files[owner].write_text("fresh accepted checkpoint")
                return {"record_revision": reviewed}
            with (patch.object(runtime, "RECORD_AUTHORITY_ROOT", root),
                  patch.object(runtime, "repo_path", side_effect=lambda owner: root / owner),
                  patch.object(runtime.record_authority, "refresh_intake_owner_sources", return_value={}) as source_refresh,
                  patch.object(runtime.record_authority, "public_owner_main", return_value="b" * 40) as observe,
                  patch.object(runtime.record_authority, "refresh_snapshot", side_effect=refresh)):
                runtime.refresh_record_authorities(policy)
                source_refresh.assert_called_once()
                self.assertEqual(source_refresh.call_args.args, (root, runtime.WORKSPACE_ROOT, "a" * 40))
                binding = {"provider": "github", "full_name": "test-owner/product", "provider_repository_id": 42}
                self.assertEqual(source_refresh.call_args.kwargs["observe_main"](binding), "b" * 40)
                observe.assert_called_once_with(binding, key_reader=runtime.publication_source_key)
                self.assertEqual(calls, owners)
                change = True
                calls.clear()
                runtime.refresh_record_authorities(policy)
                self.assertEqual(calls, owners + [owners[0]])
                self.assertTrue(all(file.exists() for file in files.values()))
                fail = True
                with self.assertRaises(runtime.record_authority.RecordAuthorityError):
                    runtime.refresh_record_authorities(policy)
                self.assertTrue(all(not file.exists() for file in files.values()))

    def test_security_anchor_tracks_relevant_decisions_not_unrelated_index_commits(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args):
                return runtime.subprocess.run(["git", "-C", str(root), *args], check=True,
                    text=True, capture_output=True).stdout.strip()
            git("init", "-b", "main")
            git("config", "user.name", "Synthetic security owner")
            git("config", "user.email", "test@example.invalid")
            (root / "decision.yaml").write_text("status: accepted\n")
            (root / "review.md").write_text("Exact source acceptance\n")
            git("add", "."); git("commit", "-m", "accept reviewed source")
            accepted = git("rev-parse", "HEAD")
            (root / "generated-index.yaml").write_text("records: []\n")
            git("add", "."); git("commit", "-m", "update unrelated record index")
            current = git("rev-parse", "HEAD")
            self.assertNotEqual(current, accepted)
            self.assertEqual(runtime.security_acceptance_anchor(root, current, ["decision.yaml", "review.md"]), accepted)
            (root / "decision.yaml").write_text("status: revoked\n")
            git("add", "."); git("commit", "-m", "revoke decision")
            revoked = git("rev-parse", "HEAD")
            self.assertEqual(runtime.security_acceptance_anchor(root, revoked, ["decision.yaml", "review.md"]), revoked)

    def test_retained_supervision_is_required_before_uncached_live_proof(self) -> None:
        policy = self.accepted_policy()
        with (
            patch.object(runtime, "resolve_security_decision", return_value=(policy, {})),
            patch.object(runtime, "reusable_operating_receipt", return_value=None),
            patch.object(runtime, "operating_proof_lock"),
            patch.object(runtime, "require_retained_supervision", side_effect=runtime.RuntimeError("retained supervisor required")),
            patch.object(runtime, "activate") as activate,
        ):
            with self.assertRaisesRegex(runtime.RuntimeError, "retained supervisor"):
                runtime.verify_operating(policy)
            activate.assert_not_called()

    def test_normal_activation_delegates_before_lifecycle_lock_to_avoid_self_deadlock(self) -> None:
        policy = self.accepted_policy()
        with (
            patch.object(runtime.sys, "argv", ["console_complete_runtime.py", "activate"]),
            patch.object(runtime, "validate_policy", return_value=policy),
            patch.object(runtime, "inside_composition_supervisor", return_value=False),
            patch.object(runtime, "resolve_security_decision", return_value=(policy, {})),
            patch.object(runtime, "require_activation_allowed"),
            patch.object(runtime, "require_provider_tools") as tools,
            patch.object(runtime, "write_composition_supervisor") as install,
            patch.object(runtime, "composition_supervisor_unit", return_value="workspace-devint-accepted-idea-delivery-synthetic.service"),
            patch.object(runtime, "run") as commands,
            patch.object(runtime, "status", return_value=Path("/private/result.json")),
            patch.object(runtime, "operating_proof_lock", side_effect=AssertionError("outer delegate must not hold the inner unit's lock")),
        ):
            self.assertEqual(runtime.main(), 0)
            tools.assert_called_once_with(policy, defer_docker=False)
            install.assert_called_once_with(policy)
            commands.assert_called_once_with(["systemctl", "--user", "restart", "workspace-devint-accepted-idea-delivery-synthetic.service"])

    def test_fixed_profile_supervisor_reuses_the_existing_unit_and_survives_generic_base_refresh(self) -> None:
        sys_scripts = str(runtime.REPO_ROOT / "scripts")
        import sys
        sys.path.insert(0, sys_scripts)
        try:
            import dev_integration_auto_resume as resume
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            owner = root / "operator-orchestration-service"
            profile = owner / "dev-integration/profiles/accepted-idea-delivery/profile.yaml"
            profile.parent.mkdir(parents=True)
            profile.write_text("runtime:\n  state_model: persistent\n  resume_policy: operator-login\n")
            with (
                patch.dict(os.environ, {"XDG_CONFIG_HOME": str(root / "config")}),
                patch.object(runtime, "operator", return_value="synthetic"),
                patch.object(runtime, "repo_path", side_effect=lambda name: owner if name == "operator-orchestration-service" else runtime.REPO_ROOT),
                patch.object(runtime, "selected_repo_paths", return_value={"platform-engineering": runtime.REPO_ROOT}),
                patch.object(resume, "_run_systemctl", return_value=runtime.subprocess.CompletedProcess([], 0, "enabled\n", "")),
                patch.object(runtime, "run"),
            ):
                runtime.write_composition_supervisor(self.accepted_policy())
            units = root / "config/systemd/user"
            unit = units / "workspace-devint-accepted-idea-delivery-synthetic.service"
            dropin = units / f"{unit.name}.d/console-runtime.conf"
            self.assertIn("RemainAfterExit=yes", unit.read_text())
            self.assertIn("DEVINT_AUTO_RESUME=1", unit.read_text())
            self.assertIn("--composition", unit.read_text())
            self.assertIn("refinement-catalog", unit.read_text())
            self.assertIn("ExecStart=\nExecStart=", dropin.read_text())
            self.assertIn("console_complete_runtime.py", dropin.read_text())
            self.assertIn("TimeoutStartSec=45min", dropin.read_text())
            self.assertIn('"activate"', dropin.read_text())
            self.assertEqual(len(list(units.glob("*.service"))), 1)

    def test_repository_route_probe_uses_public_console_error_contract(self) -> None:
        policy = runtime.validate_policy()
        body = {"code": "repository_custody_request_not_found", "error": "Repository custody request was not found.", "mode": "live", "status": "offline", "retryable": False}
        error = runtime.HTTPError("http://127.0.0.1/test", 404, "Not Found", {}, io.BytesIO(json.dumps(body).encode()))
        with patch.object(runtime, "urlopen", side_effect=error) as fetch:
            runtime.require_repository_projection_route(policy)
        self.assertIn("/api/repositories/provisioning/requests/", fetch.call_args.args[0].full_url)

    def test_repository_route_probe_recovers_tunnel_restart_but_rejects_false_readiness(self) -> None:
        policy = runtime.validate_policy()
        body = {"code": "repository_custody_request_not_found", "error": "Repository custody request was not found.", "mode": "live", "status": "offline"}
        def failure(code, value):
            return runtime.HTTPError("http://127.0.0.1/test", code, "probe", {}, io.BytesIO(json.dumps(value).encode()))
        with (
            patch.object(runtime, "urlopen", side_effect=[runtime.URLError("tunnel restarting"), failure(404, body)]) as fetch,
            patch.object(runtime.time, "sleep"),
        ):
            runtime.require_repository_projection_route(policy)
            self.assertEqual(fetch.call_count, 2)
        for code, value in ((401, body), (404, {**body, "code": "repository_custody_oos_rejected"}), (404, {**body, "error": "Route not found."}), (404, {**body, "mode": "disconnected-preview"}), (404, [])):
            with self.subTest(code=code, value=value), patch.object(runtime, "urlopen", side_effect=failure(code, value)):
                with self.assertRaisesRegex(runtime.RuntimeError, "route is not active"):
                    runtime.require_repository_projection_route(policy)
        with (
            patch.object(runtime, "urlopen", side_effect=runtime.URLError("unavailable")),
            patch.object(runtime.time, "monotonic", side_effect=[0, 31]),
        ):
            with self.assertRaisesRegex(runtime.RuntimeError, "route is unavailable"):
                runtime.require_repository_projection_route(policy)

    def accepted_policy(self) -> dict:
        policy = runtime.validate_policy()
        # Synthetic catalogs must not inherit a real operator's recovery latch.
        policy["runtime_state_root"] = str(runtime.STATE_ROOT)
        # These tests isolate the pre-existing complete-runtime controls. The
        # managed-provider extension has its own admitted composition tests.
        policy.pop("model_management")
        policy.pop("purpose_profiles")  # Tested through its own composition boundary.
        policy.pop("runtime_observations")  # Dedicated filesystem/timer composition witnesses.
        policy.pop("durable_orchestration")  # Dedicated exact-bundle composition witnesses.
        policy["instance_records"] = {"enabled": False}  # Native binding is exercised explicitly in the startup ordering witness.
        revisions = {
            "context-governance-gateway": "3" * 40,
            "governance-operations-console": "a" * 40,
            "operator-orchestration-service": "b" * 40,
            "platform-engineering": "c" * 40,
            "workspace-governance": "d" * 40,
            "workspace-governance-control-fabric": "e" * 40,
            "workspace-prototype-studio": "1" * 40,
        }
        policy["security"].update({
            "status": "accepted",
            "decision_uri": "security-architecture://git/" + "f" * 40 + "/decision.yaml",
            "decision_digest": "sha256:" + "1" * 64,
            "platform_revision": revisions["platform-engineering"],
            "platform_tree": "2" * 40,
            "reviewed_revisions": revisions,
            "security_revision": "f" * 40,
        })
        return policy

    def test_case_1291_positive_source_contract_is_one_existing_composition(self) -> None:
        policy = runtime.validate_policy()
        provider = policy["platform_operation_provider"]
        self.assertEqual(provider["composition_id"], "refinement-catalog")
        self.assertEqual(provider["profile_id"], "accepted-idea-delivery")
        self.assertEqual(provider["operator_id"], runtime.require_operator_policy(policy))
        self.assertEqual(policy["delivery"]["work_item_ref"], "openproject://work_packages/1320")
        self.assertEqual(policy["security"]["status"], "pending")
        self.assertTrue(policy["repository_provisioning"]["enabled"])
        self.assertEqual(
            policy["repository_provisioning"]["security_gate_id"],
            "gate:repository-custody-runtime-activation",
        )

    def test_case_1291_negative_pending_security_blocks_activation(self) -> None:
        policy = runtime.validate_policy()
        with self.assertRaisesRegex(runtime.RuntimeError, "not accepted"):
            runtime.require_activation_allowed(policy)

    def test_complete_runtime_commands_select_the_current_platform_checkout(self) -> None:
        policy = self.accepted_policy()
        reviewed_checkout = Path("/tmp/reviewed-platform-worktree")
        with (
            patch.object(runtime, "REPO_ROOT", reviewed_checkout),
            patch.object(runtime, "REPO_PATH_OVERRIDES", {}),
        ):
            self.assertEqual(runtime.repo_path("platform-engineering"), reviewed_checkout)
            for command in (
                runtime.composition_command(policy, "up"),
                runtime.cross_domain_command("activate"),
            ):
                self.assertIn(
                    f"platform-engineering={reviewed_checkout}",
                    command,
                )

        explicit_checkout = Path("/tmp/explicit-platform-worktree")
        with (
            patch.object(runtime, "REPO_ROOT", reviewed_checkout),
            patch.object(
                runtime,
                "REPO_PATH_OVERRIDES",
                {"platform-engineering": explicit_checkout},
            ),
        ):
            self.assertEqual(runtime.repo_path("platform-engineering"), explicit_checkout)

    def test_security_decision_materializes_exact_runtime_without_source_pin_update(self) -> None:
        policy = runtime.validate_policy()
        revisions = {
            "context-governance-gateway": "3" * 40,
            "governance-operations-console": "a" * 40,
            "operator-orchestration-service": "b" * 40,
            "platform-engineering": "c" * 40,
            "workspace-governance": "d" * 40,
            "workspace-governance-control-fabric": "e" * 40,
            "workspace-prototype-studio": "1" * 40,
        }
        policy["security"].update({
            "status": "accepted",
            "decision_uri": "security-architecture://git/" + "f" * 40 + "/decision.yaml",
            "decision_digest": "sha256:" + "1" * 64,
            "platform_revision": revisions["platform-engineering"],
            "platform_tree": "2" * 40,
            "reviewed_revisions": revisions,
            "security_revision": "f" * 40,
        })
        activation = runtime.resolved_activation_policy(policy)
        self.assertEqual(activation["console"]["revision"], revisions["governance-operations-console"])
        self.assertEqual(activation["owners"]["oos"]["revision"], revisions["operator-orchestration-service"])
        self.assertTrue(activation["owners"]["wgcf"]["workspace_continuity_projection_enabled"])
        self.assertTrue(activation["repository_custody"]["wgcf_readiness_enabled"])
        self.assertEqual(
            activation["repository_custody"]["provisioning_credential_binding_ref"],
            policy["repository_provisioning"]["credential_binding_ref"],
        )
        self.assertEqual(activation["authority"]["security_revision"], "f" * 40)
        self.assertEqual(activation["repository_custody"]["credential_binding_ref"],
                         policy["repository_custody"]["credential_binding_ref"])
        self.assertNotEqual(activation["repository_custody"]["credential_binding_ref"],
                            activation["repository_custody"]["provisioning_credential_binding_ref"])
        self.assertEqual(activation["authority"]["workspace_governance_binding"], "reviewed-record-only")
        self.assertEqual(set(activation["architecture"]["security_review_revisions"]), set(revisions.values()))
        self.assertFalse((runtime.PRODUCT_ROOT / "complete-runtime-activation-policy.yaml").exists())

    def test_custody_binding_rejects_creation_identity_and_invalid_digest(self) -> None:
        policy = runtime.validate_policy()
        for reference in (policy["repository_provisioning"]["credential_binding_ref"],
                          {**policy["repository_custody"]["credential_binding_ref"], "digest": "invalid"}):
            with self.subTest(reference=reference), tempfile.TemporaryDirectory() as directory:
                changed = json.loads(json.dumps(policy))
                changed["repository_custody"]["credential_binding_ref"] = reference
                path = Path(directory) / "policy.yaml"
                path.write_text(runtime.yaml.safe_dump(changed))
                with self.assertRaisesRegex(RuntimeError, "repository custody binding"):
                    runtime.validate_policy(path)

    def test_real_git_squash_acceptance_binds_runtime_without_rewriting_review_provenance(self) -> None:
        policy = runtime.validate_policy()
        contract_path = policy["repository_provisioning"]["identity"]["contract"]
        contract_bytes = (runtime.REPO_ROOT / contract_path).read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            policy["runtime_state_root"] = str(workspace / "private-state")
            def git(repo, *args):
                return runtime.subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                               "-C", str(repo), *args], check=True,
                                              capture_output=True, text=True).stdout.strip()
            def commit(repo, message):
                git(repo, "add", ".")
                git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", message)
                return git(repo, "rev-parse", "HEAD")
            revisions = {}
            for name in policy["security"]["required_reviewed_repos"]:
                repo = workspace / name; repo.mkdir()
                git(repo, "init", "-b", "main")
                (repo / "README.md").write_text(name + "\n")
                if name == "platform-engineering":
                    target = repo / contract_path; target.parent.mkdir(parents=True)
                    target.write_bytes(contract_bytes)
                if name == "operator-orchestration-service":
                    repository = policy["repository_provisioning"]
                    target = repo / "contracts/repository-custody/manifest.json"; target.parent.mkdir(parents=True)
                    target.write_text(json.dumps({
                        "authority": {"uri": repository["policy_profile_ref"]["uri"],
                                      "sha256": repository["policy_profile_ref"]["digest"].removeprefix("sha256:")},
                        "runtime_activation": {"enabled": True, "active_capabilities": ["provision-new"],
                                               "allowed_runtime_profile": "dev-integration",
                                               "security_review": {"path": repository["security_review_ref"]}},
                    }))
                revisions[name] = commit(repo, "base " + name)
                git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
            main = workspace / "platform-engineering"
            git(main, "switch", "-c", "candidate")
            (main / "accepted-control").write_text("reviewed content\n")
            candidate = commit(main, "reviewed candidate")
            git(main, "switch", "main")
            git(main, "merge", "--squash", "candidate")
            merged = commit(main, "actual squash merge")
            git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
            tree = git(main, "rev-parse", "HEAD^{tree}")
            self.assertNotEqual(candidate, merged)
            self.assertEqual(tree, git(main, "rev-parse", candidate + "^{tree}"))
            revisions["platform-engineering"] = candidate
            security = policy["security"]
            decision = {"schema_version": 1, "decision_id": "delivery-1313-ai-routing",
                        "gate_id": security["gate_id"], "status": "accepted", "delivery_id": "delivery-1313",
                        "work_item_ref": "openproject://work_packages/1319", "architecture": policy["delivery"]["architecture"],
                        "review_ref": security["review_ref"], "reviewed_revisions": revisions,
                        "reviewed_trees": {"platform-engineering": tree},
                        "durable_orchestration": {"manifest_path": runtime.durable_composition.BUNDLE_SOURCE_ROOT + "/manifest.json",
                                                  "manifest_digest": "sha256:" + "7" * 64,
                                                  "wgcf_worker_image": "ghcr.io/mfshaf7/workspace-governance-control-fabric-worker@sha256:" + "8" * 64}}
            authority = workspace / "security-architecture"; authority.mkdir()
            git(authority, "init", "-b", "main")
            review = "\n".join([policy["delivery"]["architecture"]["uri"], policy["delivery"]["architecture"]["digest"],
                                *(name + "@" + revision for name, revision in revisions.items()), "platform-engineering-tree@" + tree])
            evidence = {security["decision_ref"]: runtime.yaml.safe_dump(decision), security["review_ref"]: review,
                        policy["repository_provisioning"]["security_review_ref"]:
                            policy["repository_provisioning"]["security_gate_id"] + "\n- decision: `approved-with-findings`\n",
                        policy["source_realization"]["security_review_ref"]: "existing source review\n"}
            for name, content in evidence.items():
                target = authority / name; target.parent.mkdir(parents=True, exist_ok=True); target.write_text(content)
            commit(authority, "accept exact candidate tree")
            git(authority, "update-ref", "refs/remotes/origin/main", "HEAD")
            with (patch.object(runtime, "WORKSPACE_ROOT", workspace), patch.object(runtime, "REPO_ROOT", main),
                  patch.object(runtime, "REPO_PATH_OVERRIDES", {}), patch.object(runtime, "STATE_ROOT", workspace / "private-state")):
                resolved, activation = runtime.resolve_security_decision(policy)
                self.assertEqual(resolved["durable_orchestration"]["activation_evidence"], decision["durable_orchestration"])
                self.assertEqual(resolved["security"]["platform_revision"], merged)
                self.assertEqual(resolved["security"]["reviewed_revisions"]["platform-engineering"], candidate)
                self.assertEqual(resolved["security"]["platform_tree"], tree)
                self.assertEqual(resolved["security"]["decision_digest"], runtime.provider.canonical_digest(decision))
                self.assertIn(candidate, activation["architecture"]["security_review_revisions"])
                catalog = runtime.provider.capability_catalog(resolved, merged, activated=True)
                with patch.object(runtime, "credential", return_value="synthetic"), patch.object(runtime, "provider_catalog", return_value=catalog):
                    self.assertEqual(runtime.require_current_provider(resolved), catalog)
                # Runtime maintenance reads committed evidence even if each primary
                # checkout has local edits and a developer switches branches.
                runtime.write_active_marker(resolved)
                with (patch.object(runtime, "RESOLVED_POLICY_PATH", runtime.STATE_ROOT / "provider.yaml"),
                      patch.object(runtime, "RESOLVED_ACTIVATION_POLICY_PATH", runtime.STATE_ROOT / "activation.yaml"),
                      patch.object(runtime, "PRIVATE_ROOT", runtime.STATE_ROOT / "private"),
                      patch.object(runtime.provider, "git_tree", return_value=tree),
                      patch.object(runtime.provider.model_profiles, "admitted_policy_source", return_value=False)):
                    installed = runtime.scheduled_release.install(main, runtime.STATE_ROOT, resolved["security"])
                    policy["workspace_root"] = resolved["workspace_root"] = str(workspace)
                    runtime.write_resolved_policies(resolved, activation)
                    for folder in [workspace / name for name in revisions] + [authority]:
                        (folder / "unpublished").write_text("keep")
                    broker = workspace / "operator-orchestration-service"
                    (broker / "contracts/repository-custody/manifest.json").write_text("invalid draft")
                    decision_file = authority / security["decision_ref"]
                    decision_file.write_text("unpublished draft")
                    with self.assertRaisesRegex(runtime.RuntimeError, "must be clean"):
                        runtime.resolve_security_decision(policy)
                    with patch.object(runtime, "REPO_ROOT", installed):
                        self.assertEqual(runtime.resolve_maintenance(policy), resolved)
                        with (patch.object(runtime, "maintain_credentials", return_value=workspace) as maintain,
                              patch.object(runtime.scheduled_release, "profile_workspace", return_value=nullcontext(workspace)),
                              patch.object(runtime, "core_online", return_value=True)):
                            self.assertEqual(runtime.refresh_repository_credentials(policy, scheduled=True), workspace)
                            maintain.assert_called_once_with(resolved, force=False)
                        with (patch.object(runtime.observation_refresh, "refresh") as refresh,
                              patch.object(runtime, "refresh_provider_health")):
                            runtime.refresh_observations(policy)
                            refresh.assert_called_once()
                        active = runtime.STATE_ROOT / "active.json"
                        original = active.read_bytes()
                        with (patch.object(runtime.model_management, "renew_account_lease") as account,
                              patch.object(runtime, "deliver_repository_provisioning_identity") as deliver):
                            for field in ("security_decision_uri", "security_decision_digest",
                                          "platform_tree", "platform_revision", "activated_at"):
                                active.write_text(json.dumps({**json.loads(original), field: "stale"}))
                                with self.assertRaisesRegex(runtime.RuntimeError, "binding is stale"):
                                    runtime.refresh_repository_credentials(policy, force=True)
                            active.write_bytes(original)
                            current = runtime.RESOLVED_POLICY_PATH.read_bytes()
                            runtime.RESOLVED_POLICY_PATH.write_text("replaced")
                            with self.assertRaisesRegex(runtime.RuntimeError, "does not match"):
                                runtime.refresh_repository_credentials(policy, force=True)
                            runtime.RESOLVED_POLICY_PATH.write_bytes(current)
                            old = git(authority, "rev-parse", "HEAD")
                            decision_file.write_text(yaml.safe_dump({**decision, "status": "revoked"}))
                            revoked = commit(authority, "publish revocation")
                            git(authority, "update-ref", "refs/remotes/origin/main", revoked)
                            git(authority, "switch", "--detach", old)
                            for operation in (runtime.refresh_repository_credentials, runtime.refresh_observations):
                                with self.assertRaisesRegex(runtime.RuntimeError, "revoked"):
                                    operation(policy)
                            git(authority, "update-ref", "-d", "refs/remotes/origin/main")
                            with self.assertRaisesRegex(runtime.RuntimeError, "origin/main is unavailable"):
                                runtime.refresh_repository_credentials(policy)
                            account.assert_not_called()
                            deliver.assert_not_called()
                    git(authority, "switch", "-C", "main", old)
                    git(authority, "update-ref", "refs/remotes/origin/main", old)
                    git(broker, "restore", "contracts/repository-custody/manifest.json")
                    for name in revisions:
                        self.assertEqual((workspace / name / "unpublished").read_text(), "keep")
                        (workspace / name / "unpublished").unlink()
                (main / "unique-pending").write_text("preserve unreviewed work")
                with self.assertRaisesRegex(runtime.RuntimeError, "must be clean"):
                    runtime.resolve_security_decision(policy)
                (main / "unique-pending").unlink()
                (main / "accepted-control").write_text("changed after acceptance\n")
                changed = commit(main, "unreviewed changed tree")
                git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
                runtime.write_active_marker(resolved)
                marker = json.loads((workspace / "private-state/active.json").read_text())
                self.assertEqual((marker["platform_revision"], marker["platform_tree"]), (merged, tree))
                changed_catalog = runtime.provider.capability_catalog(resolved, changed, activated=True)
                with patch.object(runtime, "credential", return_value="synthetic"), patch.object(runtime, "provider_catalog", return_value=changed_catalog):
                    with self.assertRaises(runtime.RuntimeError): runtime.require_current_provider(resolved)
                with self.assertRaisesRegex(runtime.RuntimeError, "not the exact Security-reviewed source tree"):
                    runtime.resolve_security_decision(policy)
                self.assertEqual(runtime.yaml.safe_load((authority / security["decision_ref"]).read_text()), decision)

    def test_current_composed_boundary_requires_the_changed_context_producer(self) -> None:
        policy = runtime.validate_policy()
        self.assertIn("context-governance-gateway", policy["security"]["required_reviewed_repos"])
        policy["security"]["required_reviewed_repos"].remove("context-governance-gateway")
        with patch.object(runtime.provider, "load_policy", return_value=policy):
            with self.assertRaisesRegex(runtime.RuntimeError, "Security decision selector is invalid"):
                runtime.validate_policy()

    def test_merged_identical_source_survives_worktree_retirement(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            main = workspace / "platform-engineering"
            candidate = workspace / "candidate"
            main.mkdir()

            def git(*args):
                return runtime.subprocess.run(
                    ["git", "-C", str(main), *args],
                    check=True, capture_output=True, text=True,
                )

            git("init", "-b", "main")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "--allow-empty", "-m", "base")
            git("update-ref", "refs/remotes/origin/main", "HEAD")
            git("worktree", "add", "--detach", str(candidate), "HEAD")
            with (
                patch.object(runtime, "WORKSPACE_ROOT", workspace),
                patch.object(runtime, "REPO_ROOT", candidate),
                patch.object(runtime, "REPO_PATH_OVERRIDES", {}),
            ):
                self.assertEqual(runtime.persistent_platform_source(), main)
                self.assertEqual(
                    runtime.composition_command(self.accepted_policy(), "up")[1],
                    str(main / "scripts/dev_integration.py"),
                )
                (candidate / "pending-change").write_text("unique work", encoding="utf-8")
                self.assertEqual(runtime.persistent_platform_source(), candidate)
                (candidate / "pending-change").unlink()
                (main / "pending-change").write_text("unique work", encoding="utf-8")
                self.assertEqual(runtime.persistent_platform_source(), candidate)

    def test_only_matching_security_and_two_source_manifests_enable_archive(self):
        revisions = {name: key * 40 for key, name in (
            ("a", "operator-orchestration-service"), ("b", "workspace-governance-control-fabric"),
        )}
        decision = {"reviewed_revisions": revisions, "reviewed_trees": {"platform-engineering": "d" * 40}}
        source = "- decision: `approved-with-findings`"
        ref = {"uri": "repo://test", "digest": "sha256:" + "f" * 64}
        grant = {"status": "accepted", "review_ref": runtime.LIFECYCLE_REVIEW,
                 "reviewed_revisions": revisions, "reviewed_platform_tree": "d" * 40}
        approval = {
            "enabled": True, "allowed_runtime_profile": "dev-integration",
            "active_capabilities": ["archive-provider", "unarchive-provider"],
            "security_review": {"repo": "security-architecture", "path": runtime.LIFECYCLE_REVIEW,
                "commit": "c" * 40, "content_sha256": sha256(source.encode()).hexdigest(),
                "decision": "approved-with-findings"},
        }
        def read(repo, revision, path):
            if path == runtime.LIFECYCLE_REVIEW:
                return source
            field = "runtime_activation" if "repository-lifecycle" in path else "lifecycle_activation"
            return json.dumps({field: approval, "authority": {"uri": ref["uri"], "sha256": "f" * 64}})
        def allowed(**changes):
            header = {"repository_lifecycle_activation": {**grant, **changes}}
            review = "---\n" + json.dumps(header) + "\n---\n"
            return runtime.reviewed_repository_lifecycle(review, decision, ref, Path("security"), "e" * 40)
        with patch.object(runtime, "_git_file", side_effect=read):
            self.assertFalse(runtime.reviewed_repository_lifecycle("", decision, ref, None, None))
            self.assertFalse(allowed(status="revoked"))
            self.assertTrue(allowed())
            with self.assertRaises(RuntimeError):
                allowed(reviewed_platform_tree="8" * 40)
            approval["security_review"]["content_sha256"] = "0" * 64
            with self.assertRaises(RuntimeError):
                allowed()

    def test_approved_lifecycle_binding_is_stable_across_first_start(self):
        repository = runtime.validate_policy()["repository_provisioning"]
        with tempfile.TemporaryDirectory() as root, patch.object(runtime, "REPOSITORY_STATE_ROOT", Path(root)):
            def approved_settings():
                return runtime.repository_lifecycle_environment(
                    repository["oos"], repository["wgcf"], enabled=True)
            before = approved_settings()
            directory = Path(root) / "lifecycle"
            self.assertFalse(directory.exists())
            self.assertFalse(runtime.repository_history_available())
            self.assertEqual(before["OOS_REPOSITORY_LIFECYCLE_ENABLED"], "true")
            self.assertEqual(before["OOS_REPOSITORY_LIFECYCLE_HISTORY_ENABLED"], "true")
            # Only the approved service initializes the journal on the shared mount.
            for child in ("repositories", "requests", "locks", "receipts"):
                (directory / child).mkdir(parents=True)
            self.assertTrue(runtime.repository_history_available())
            self.assertEqual(approved_settings(), before)
            (directory / "requests").rmdir()
            (directory / "requests").symlink_to(directory / "repositories", target_is_directory=True)
            self.assertFalse(runtime.repository_history_available())
            readonly = runtime.repository_lifecycle_environment(repository["oos"], repository["wgcf"])
            self.assertEqual(readonly["OOS_REPOSITORY_LIFECYCLE_HISTORY_ENABLED"], "false")

    def test_repository_history_requires_existing_storage_and_has_no_write_access(self):
        repository = runtime.validate_policy()["repository_provisioning"]
        with tempfile.TemporaryDirectory() as root, patch.object(runtime, "REPOSITORY_STATE_ROOT", Path(root)):
            def settings():
                return runtime.repository_lifecycle_environment(repository["oos"], repository["wgcf"])
            directory = Path(root) / "lifecycle"
            self.assertEqual(settings()["OOS_REPOSITORY_LIFECYCLE_HISTORY_ENABLED"], "false")
            self.assertFalse(directory.exists())
            (directory / "repositories").mkdir(parents=True)
            self.assertEqual(settings()["OOS_REPOSITORY_LIFECYCLE_HISTORY_ENABLED"], "false")
            (directory / "requests").mkdir()
            self.assertEqual(settings()["OOS_REPOSITORY_LIFECYCLE_HISTORY_ENABLED"], "true")
            self.assertEqual(settings()["OOS_REPOSITORY_LIFECYCLE_ENABLED"], "false")

    def test_kubernetes_secret_is_sent_on_stdin_not_process_arguments(self) -> None:
        policy = runtime.validate_policy()
        policy["security"] = {
            "decision_digest": "sha256:" + "a" * 64,
            "decision_uri": "security-architecture://decision/platform-operation-v1",
            "reviewed_revisions": {"operator-orchestration-service": "b" * 40},
        }
        calls = []

        def fake_run(args, **kwargs):
            calls.append((args, kwargs))
            if "-e" in args:
                return runtime.subprocess.CompletedProcess(args, 0, stdout=json.dumps({
                    "enabled": True, "bindings": {runtime.CONSOLE_CALLER: "operator:workspace-owner", "retained-caller": "operator:retained"},
                }), stderr="")
            return runtime.subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as temp_dir:
            state_root = Path(temp_dir) / "oos-platform-operation"
            repository_state_root = Path(temp_dir) / "oos-repository-custody"
            with (
                patch.object(runtime, "run", side_effect=fake_run),
                patch.object(runtime, "namespace", return_value="devint-test"),
                patch.object(runtime, "OOS_STATE_ROOT", state_root),
                patch.object(runtime, "REPOSITORY_STATE_ROOT", repository_state_root),
            ):
                runtime.apply_kubernetes_binding(policy, "10.42.0.1", "secret-value-with-at-least-thirty-two-bytes")
            self.assertEqual(state_root.stat().st_mode & 0o777, 0o700)
        serialized_args = json.dumps([item[0] for item in calls])
        self.assertNotIn("secret-value-with-at-least-thirty-two-bytes", serialized_args)
        manifest = next(kwargs["input_value"] for _args, kwargs in calls if kwargs.get("input_value"))
        self.assertIn("OOS_PLATFORM_OPERATION_PROVIDER_CALLER_SECRET", manifest)
        self.assertIn("secret-value-with-at-least-thirty-two-bytes", manifest)
        document = next(item for item in runtime.yaml.safe_load_all(manifest) if item["kind"] == "Secret")
        publication = json.loads(document["stringData"]["OOS_PRODUCT_PUBLICATION_CALLER_OPERATOR_BINDINGS_JSON"])
        self.assertEqual(publication[runtime.CONSOLE_CALLER], policy["platform_operation_provider"]["operator_id"])
        self.assertEqual(publication["retained-caller"], "operator:retained")
        self.assertNotIn("OOS_PRODUCT_PUBLICATION_ENABLED", document["stringData"])
        patches = [kwargs["input_value"] for args, kwargs in calls if "patch" in args]
        self.assertEqual(len(patches), 1)
        self.assertNotIn("secret-value-with-at-least-thirty-two-bytes", patches[0])
        state_patch = json.loads(patches[0])
        pod = state_patch["spec"]["template"]["spec"]
        self.assertEqual(pod["volumes"], [
            {
                "name": runtime.OOS_STATE_VOLUME_NAME,
                "hostPath": {"path": str(state_root), "type": "Directory"},
            },
            {
                "name": "governance-console-repository-custody-state",
                "hostPath": {"path": str(repository_state_root), "type": "Directory"},
            },
        ])
        self.assertEqual(pod["containers"][0]["volumeMounts"], [
            {
                "name": runtime.OOS_STATE_VOLUME_NAME,
                "mountPath": runtime.OOS_STATE_MOUNT_PATH,
            },
            {
                "name": "governance-console-repository-custody-state",
                "mountPath": "/var/lib/oos/repository-custody",
            },
        ])
        flattened = " ".join(" ".join(call) for call, _kwargs in calls)
        env = {row["name"]: row for row in pod["containers"][0]["env"]}
        self.assertEqual(env["OOS_REPOSITORY_CUSTODY_ENABLED"]["value"], "true")
        self.assertEqual(env["OOS_REPOSITORY_LIFECYCLE_STATE_ROOT"]["value"], "/var/lib/oos/repository-custody/lifecycle")
        self.assertEqual(env["OOS_REPOSITORY_LIFECYCLE_ENABLED"]["value"], "false")
        self.assertEqual(env["OOS_REPOSITORY_LIFECYCLE_HISTORY_ENABLED"]["value"], "false")
        self.assertEqual(env["WGCF_REPOSITORY_LIFECYCLE_BASE_URL"], env["WGCF_REPOSITORY_CUSTODY_BASE_URL"] | {
            "name": "WGCF_REPOSITORY_LIFECYCLE_BASE_URL",
        })
        self.assertEqual(env["OOS_PLATFORM_OPERATION_PROVIDER_CALLER_SECRET"]["valueFrom"]["secretKeyRef"]["name"], runtime.SECRET_NAME)
        self.assertNotIn("rollout restart", flattened)
        self.assertNotIn("--from=secret/operator-orchestration-service-repository-provisioning-provider", flattened)

    def test_combined_rollout_publishes_once_and_rejects_conflicts(self):
        policy = runtime.validate_policy()
        name = policy["runtime"]["oos_deployment"]
        def fragment(key):
            return {"spec": {"template": {"metadata": {"annotations": {key: "bound"}},
                "spec": {"containers": [{"name": name, "env": [{"name": key, "value": "1"}]}]}}}}
        with patch.object(runtime, "run") as execute:
            with self.assertRaisesRegex(RuntimeError, "duplicate"):
                runtime.publish_bindings(policy, [fragment("A"), fragment("A")])
            execute.assert_not_called()
            runtime.publish_bindings(policy, [fragment("A"), fragment("B")])
            self.assertEqual(execute.call_count, 2)
            template = json.loads(execute.call_args_list[0].kwargs["input_value"])["spec"]["template"]
            self.assertEqual(set(template["metadata"]["annotations"]), {"A", "B"})
            self.assertEqual(len(template["spec"]["containers"][0]["env"]), 2)
            self.assertIn("status", execute.call_args.args[0])

    def test_repository_private_key_uses_vault_stdin_and_private_temporary_file(self) -> None:
        policy = runtime.validate_policy()
        calls = []

        def fake_run(args, **kwargs):
            calls.append((args, kwargs))
            return runtime.subprocess.CompletedProcess(
                args,
                0,
                stdout="-----BEGIN PRIVATE KEY-----\nmaterial\n-----END PRIVATE KEY-----\n",
                stderr="",
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            state_root = Path(temp_dir) / "state"
            private_root = state_root / "private"
            with (
                patch.object(runtime, "STATE_ROOT", state_root),
                patch.object(runtime, "PRIVATE_ROOT", private_root),
                patch.object(runtime, "vault_token", return_value="operator-vault-token"),
                patch.object(runtime, "run", side_effect=fake_run),
            ):
                path = runtime.repository_provisioning_private_key(policy)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertIn("BEGIN PRIVATE KEY", path.read_text(encoding="utf-8"))
        serialized_args = json.dumps(calls[0][0])
        self.assertNotIn("operator-vault-token", serialized_args)
        self.assertEqual(calls[0][1]["input_value"], "operator-vault-token\n")

    def test_provider_unit_uses_private_environment_and_no_inline_secret(self) -> None:
        policy = runtime.validate_policy()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with (
                patch.object(runtime, "STATE_ROOT", root / "state"),
                patch.object(runtime, "PRIVATE_ROOT", root / "state" / "private"),
                patch.object(runtime, "UNIT_ROOT", root / "units"),
                patch.object(runtime, "run") as commands,
                patch.object(runtime.shutil, "which", return_value="/usr/bin/python3"),
            ):
                runtime.write_provider_unit(policy, "10.42.0.1", "secret-value-with-at-least-thirty-two-bytes")
                unit = (root / "units" / runtime.UNIT_NAME).read_text(encoding="utf-8")
                env = root / "state" / "private" / "provider.env"
            commands.assert_any_call(["systemctl", "--user", "disable", runtime.UNIT_NAME])
            commands.assert_called_with(["systemctl", "--user", "start", runtime.UNIT_NAME])
            self.assertNotIn("k3s.service", unit)
            self.assertIn("Restart=on-failure", unit)
            self.assertIn(f"EnvironmentFile={env}", unit)
            self.assertIn(f"Environment=PATH={runtime.provider_service_path()}", unit)
            self.assertIn("Environment=VAULT_ADDR=http://127.0.0.1:32200", unit)
            self.assertIn("Environment=XDG_RUNTIME_DIR=%t", unit)
            self.assertNotIn("secret-value-with-at-least-thirty-two-bytes", unit)
            self.assertEqual(env.stat().st_mode & 0o777, 0o600)

    def test_timer_bootstrap_executes_only_the_selected_private_release(self):
        release = runtime.scheduled_release
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "editing"
            source.mkdir()
            release.git(source, "init", "-b", "main")
            launcher = source / release.SCRIPT
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(Path(release.__file__).read_bytes())
            controller = launcher.with_name("console_complete_runtime.py")
            controller.write_text("from pathlib import Path\nimport sys, referencing\n"
                                  "STATE_ROOT = Path(__file__).parents[5]\n"
                                  "def main(): print(sys.argv[1]); return 0\n")
            (source / ".gitignore").write_text("__pycache__/\n*.pyc\n")
            release.git(source, "add", ".")
            release.git(source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "admitted timer")
            revision, tree = release.git(source, "rev-parse", "HEAD", "HEAD^{tree}").decode().split()
            security = dict(platform_revision=revision, platform_tree=tree)
            controller.write_text("raise SystemExit('draft executed')\n")
            (source / "new-draft").touch()
            repo = release.install(source, root, security)
            self.assertEqual(release.install(source, root, security), repo)
            self.assertFalse((repo / "new-draft").exists())
            self.assertFalse(release.git(repo, "remote"))
            for action in release.ACTIONS:
                command = release.command(runtime.sys.executable, repo, action)
                def invoke():
                    return runtime.subprocess.run(command, cwd=source, text=True, capture_output=True,
                                                  env={**os.environ, "PYTHONPATH": str(controller.parent)})
                check = invoke()
                self.assertEqual((check.returncode, check.stdout.strip()), (0, action), check.stderr)
                # Neither ignored bytecode nor a changed controller may be imported.
                ignored = (repo / release.SCRIPT).with_name("console_complete_runtime.pyc")
                ignored.touch()
                self.assertNotEqual(invoke().returncode, 0)
                ignored.unlink()
            extra = []
            for n in range(3):
                (source / "revision").write_text(str(n))
                release.git(source, "add", "revision")
                release.git(source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "commit", "-qm", "update")
                rev, tree = release.git(source, "rev-parse", "HEAD", "HEAD^{tree}").decode().split()
                extra.append(release.install(source, root, dict(platform_revision=rev, platform_tree=tree)))
                os.utime(extra[-1], (2000000000 + n, 2000000000 + n))
            (repo / "unique").touch()
            release.retire_previous(root, extra[-1])
            self.assertEqual([item.exists() for item in extra], [False, True, True])
            self.assertTrue((repo / "unique").exists())
            (repo / "unique").unlink()
            installed = repo / release.SCRIPT
            installed.write_bytes(b"raise SystemExit(0)")
            self.assertIn("launcher changed", invoke().stderr)
            installed.write_bytes(launcher.read_bytes())
            installed.with_name(controller.name).write_text("raise SystemExit(0)")
            self.assertNotEqual(invoke().returncode, 0)
            with self.assertRaises(release.ReleaseError):
                release.install(source, root, security)
            self.assertTrue((source / "new-draft").exists())

    def test_approved_profile_reads_use_commits_and_live_session_but_honor_published_suspension(self):
        release = runtime.scheduled_release
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sessions = root / ".dev-integration"
            sessions.mkdir()
            files = release.PROFILE_FILES
            profile = "accepted-idea-delivery"
            broker = "operator-orchestration-service"
            governance = "workspace-governance"
            entry = dict(lifecycle="active", owner_repo=broker, runtime_owner="platform-engineering",
                         profile_path=files[broker])
            registry = {"profiles": {profile: entry}}
            revisions = {}
            def publish(repo):
                release.git(repo, "add", ".")
                release.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "commit", "-qm", "new admission state")
                release.git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
                return release.git(repo, "rev-parse", "HEAD").decode().strip()
            for owner, relative in files.items():
                path = root / owner / relative
                path.parent.mkdir(parents=True)
                release.git(root / owner, "init", "-b", "main")
                path.write_text(yaml.safe_dump(registry if owner == governance else {"profile_id": profile}))
                revisions[owner] = publish(root / owner)
                path.write_text("corrupt draft")
            with release.profile_workspace(root, revisions) as view:
                self.assertEqual((view / ".dev-integration").resolve(), sessions)
                self.assertEqual(yaml.safe_load((view / governance / files[governance]).read_text()), registry)
                self.assertEqual(yaml.safe_load((view / broker / files[broker]).read_text()), {"profile_id": profile})
            self.assertFalse(view.exists())
            self.assertEqual((root / broker / files[broker]).read_text(), "corrupt draft")
            registry["profiles"]["unrelated"] = {"lifecycle": "inactive"}
            (root / governance / files[governance]).write_text(yaml.safe_dump(registry))
            publish(root / governance)
            with release.profile_workspace(root, revisions):
                pass
            entry["lifecycle"] = "suspended"
            (root / governance / files[governance]).write_text(yaml.safe_dump(registry))
            publish(root / governance)
            with self.assertRaisesRegex(release.ReleaseError, "admission changed"):
                with release.profile_workspace(root, revisions):
                    self.fail("suspended profile admitted")

    def test_repository_refresh_units_use_surviving_source_and_no_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            units = Path(temp_dir) / "units"
            with (
                patch.object(runtime, "UNIT_ROOT", units),
                patch.object(runtime, "repo_path", return_value=Path("/tmp/reviewed-source")),
                patch.object(runtime, "run"),
                patch.object(runtime.shutil, "which", return_value="/usr/bin/python3"),
            ):
                with (patch.object(runtime.scheduled_release, "install", return_value=Path("/tmp/installed")),
                      patch.object(runtime.scheduled_release, "command", return_value=["python3", "refresh-credentials"])):
                    runtime.write_repository_refresh_units(self.accepted_policy())
            service = (units / runtime.REPOSITORY_REFRESH_SERVICE).read_text()
            timer = (units / runtime.REPOSITORY_REFRESH_TIMER).read_text()
            self.assertIn("WorkingDirectory=/tmp/installed", service)
            self.assertIn("refresh-credentials", service)
            self.assertIn("After=network.target workspace-devint-accepted-idea-delivery-", service)
            self.assertIn("SuccessExitStatus=75", service)
            self.assertIn("ConditionPathExists=", service)
            self.assertIn("OnUnitActiveSec=60s", timer)
            self.assertNotIn("VAULT_TOKEN", service)
            self.assertNotIn("privateKey", service)

    def test_repository_refresh_is_early_idempotent_and_recovers_interrupted_consumption(self) -> None:
        policy = self.accepted_policy()
        for minutes, should_deliver in ((50, False), (10, True), (-5, True)):
            with self.subTest(minutes=minutes), tempfile.TemporaryDirectory() as temp_dir:
                state = Path(temp_dir)
                (state / "active.json").write_text(json.dumps({
                    "platform_tree": policy["security"]["platform_tree"],
                    "security_decision_digest": policy["security"]["decision_digest"],
                }))
                delivered = {
                    "token_expires_at": (runtime.datetime.now(runtime.UTC) + timedelta(minutes=minutes)).isoformat(),
                    "credential_binding_digest": policy["repository_provisioning"]["credential_binding_ref"]["digest"],
                }
                delivery_receipt = state / "delivery.json"
                delivery_receipt.write_text(json.dumps(delivered))
                calls = []
                with (
                    patch.object(runtime, "STATE_ROOT", state),
                    patch.object(runtime, "REPOSITORY_PROVISIONING_RECEIPT", delivery_receipt),
                    patch.object(runtime, "resolve_maintenance", return_value=policy),
                    patch.object(runtime.scheduled_release, "profile_workspace", return_value=nullcontext(state)),

                    patch.object(runtime, "deliver_repository_provisioning_identity", return_value=delivered) as deliver,
                    patch.object(runtime, "repository_provisioning_status") as readiness,
                    patch.object(runtime, "namespace", return_value="devint-test"),
                    patch.object(runtime, "receipt", return_value=state / "result.json") as receipt,
                    patch.object(runtime, "run", side_effect=lambda args, **kwargs: calls.append(args)),
                    patch.object(runtime, "workflow_credential_manager") as workflows,
                    patch.object(runtime, "refresh_record_authorities", return_value={"status": "current"}),
                ):
                    workflows.return_value.renew.return_value = {"refreshed": [], "identities": {}}
                    runtime.refresh_repository_credentials(policy)
                self.assertEqual(deliver.called, should_deliver)
                readiness.assert_called_once_with(policy)
                # The same annotation is always reconciled, including after a
                # crash following Secret delivery but preceding pod consumption.
                self.assertEqual(
                    workflows.return_value.renew.call_args.kwargs["extra_annotations"]["workspace-governance/repository-token-expires-at"],
                    delivered["token_expires_at"],
                )
                self.assertFalse(calls)
                self.assertEqual(receipt.call_args.args[2]["refreshed"], should_deliver)

    def test_repository_refresh_denies_stale_runtime_without_minting(self) -> None:
        policy = self.accepted_policy()
        with tempfile.TemporaryDirectory() as temp_dir:
            state = Path(temp_dir)
            (state / "active.json").write_text(json.dumps({"platform_tree": "stale"}))
            with (
                patch.object(runtime, "STATE_ROOT", state),
                patch.object(runtime, "resolve_security_decision", return_value=(policy, {})),
                patch.object(runtime, "require_materialized_policy"),
                patch.object(runtime, "require_activation_allowed"),
                patch.object(runtime, "deliver_repository_provisioning_identity") as deliver,
                patch.object(runtime, "run") as run,
            ):
                with self.assertRaisesRegex(runtime.RuntimeError, "binding is stale"):
                    runtime.refresh_repository_credentials(policy)
                deliver.assert_not_called()
                run.assert_not_called()

    def test_record_refresh_failure_withholds_writes_without_skipping_credential_renewal(self) -> None:
        policy = self.accepted_policy()
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "active.json").write_text(json.dumps({
                "platform_tree": policy["security"]["platform_tree"],
                "security_decision_digest": policy["security"]["decision_digest"],
            }))
            delivered = {"token_expires_at": (runtime.datetime.now(runtime.UTC) + timedelta(minutes=50)).isoformat()}
            with (
                patch.object(runtime, "STATE_ROOT", state),
                patch.object(runtime, "REPOSITORY_PROVISIONING_RECEIPT", state / "missing.json"),
                patch.object(runtime, "resolve_maintenance", return_value=policy),
                patch.object(runtime.scheduled_release, "profile_workspace", return_value=nullcontext(state)),

                patch.object(runtime, "refresh_record_authorities", side_effect=runtime.record_authority.RecordAuthorityError("provider unavailable")),
                patch.object(runtime, "deliver_repository_provisioning_identity", return_value=delivered) as deliver,
                patch.object(runtime, "workflow_credential_manager") as credentials,
                patch.object(runtime, "repository_provisioning_status") as readiness,
                patch.object(runtime, "receipt", return_value=state / "result.json") as receipt,
            ):
                with self.assertRaisesRegex(runtime.RuntimeError, "credentials remain maintained"):
                    runtime.refresh_repository_credentials(policy)
                deliver.assert_called_once_with(policy)
                credentials.return_value.renew.assert_called_once()
                readiness.assert_called_once_with(policy)
                self.assertEqual(receipt.call_args.args[2]["record_authority"], {"status": "unavailable"})

    def record_deployments(self, policy: dict) -> dict:
        """Capture the real producer patches; no cluster or credentials involved."""
        deployments = {}
        def fake_run(args, **kwargs):
            if "patch" in args:
                spec = json.loads(args[args.index("--patch") + 1])["spec"]
                deployments[next(item for item in args if item.startswith("deployment/"))] = {
                    "metadata": {"generation": 4}, "spec": {"replicas": 1, **spec},
                    "status": {"observedGeneration": 4, "updatedReplicas": 1, "availableReplicas": 1},
                }
            return runtime.subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        with patch.object(runtime, "run", side_effect=fake_run):
            runtime.apply_record_authority_binding(policy)
        return deployments

    def test_record_binding_proves_exact_owner_mounts_flags_and_consumed_generation(self) -> None:
        policy = self.accepted_policy()
        deployments = self.record_deployments(policy)
        self.assertEqual(len(deployments), 2)
        original = deployments[f"deployment/{policy['runtime']['oos_deployment']}"]
        environment = {item["name"]: item["value"] for item in original["spec"]["template"]["spec"]["containers"][0]["env"]}
        for name in ("OOS_DEV_INTEGRATION_PROFILES_ENABLED", "OOS_GOVERNED_PRODUCTS_ENABLED"):
            self.assertEqual(environment[name], "true")
        self.assertEqual(len(original["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]), 5)
        wgcf = deployments["deployment/workspace-governance-control-fabric-api"]["spec"]["template"]["spec"]
        source_mount = next(item for item in wgcf["containers"][0]["volumeMounts"] if item["name"] == runtime.INTAKE_OWNER_SOURCE_VOLUME)
        self.assertEqual(source_mount, {"name": runtime.INTAKE_OWNER_SOURCE_VOLUME, "mountPath": "/sources", "readOnly": True})
        def readback(values):
            return lambda args, **kwargs: runtime.subprocess.CompletedProcess(args, 0,
                stdout=json.dumps(values[next(item for item in args if item.startswith("deployment/"))]), stderr="")
        with (
            patch.object(runtime, "run", side_effect=readback(deployments)),
            patch.object(runtime, "record_authority_status", return_value={"status": "current"}),
        ):
            self.assertEqual(runtime.record_binding_status(policy), {"status": "current"})
        for failure in ("missing", "wrong-owner", "writable", "wrong-path", "subpath", "sidecar-only", "guard-off", "wrong-profile", "profiles-off", "products-off", "old-generation", "not-updated", "not-available", "owner-parent-missing", "owner-parent-writable", "owner-parent-wrong-path"):
            with self.subTest(failure=failure):
                values = json.loads(json.dumps(deployments))
                deployment = values[f"deployment/{policy['runtime']['oos_deployment']}"]
                pod = deployment["spec"]["template"]["spec"]
                container = pod["containers"][0]
                if failure == "missing":
                    container["volumeMounts"].pop()
                elif failure == "wrong-owner":
                    pod["volumes"][0]["hostPath"]["path"] = str(runtime.RECORD_AUTHORITY_ROOT / "workspace-prototype-studio")
                elif failure == "writable":
                    container["volumeMounts"][0]["readOnly"] = False
                elif failure == "wrong-path":
                    container["volumeMounts"][0]["mountPath"] = "/wrong-source"
                elif failure == "subpath":
                    container["volumeMounts"][0]["subPath"] = "not-the-owner-root"
                elif failure == "sidecar-only":
                    container["name"] = "unrelated-sidecar"
                elif failure in ("guard-off", "wrong-profile"):
                    key = "OOS_RECORD_AUTHORITY_FRESHNESS_REQUIRED" if failure == "guard-off" else "OOS_SOURCE_REALIZATION_PROFILE_ID"
                    next(item for item in container["env"] if item["name"] == key)["value"] = "wrong"
                elif failure in ("profiles-off", "products-off"):
                    key = "OOS_DEV_INTEGRATION_PROFILES_ENABLED" if failure == "profiles-off" else "OOS_GOVERNED_PRODUCTS_ENABLED"
                    next(item for item in container["env"] if item["name"] == key)["value"] = "false"
                elif failure == "old-generation":
                    deployment["status"]["observedGeneration"] = 3
                elif failure == "not-updated":
                    deployment["status"]["updatedReplicas"] = 0
                elif failure == "not-available":
                    deployment["status"]["availableReplicas"] = 0
                elif failure.startswith("owner-parent-"):
                    source_pod = values["deployment/workspace-governance-control-fabric-api"]["spec"]["template"]["spec"]
                    source_mount = next(item for item in source_pod["containers"][0]["volumeMounts"] if item["name"] == runtime.INTAKE_OWNER_SOURCE_VOLUME)
                    if failure == "owner-parent-missing":
                        source_pod["containers"][0]["volumeMounts"].remove(source_mount)
                    elif failure == "owner-parent-writable":
                        source_mount["readOnly"] = False
                    else:
                        source_pod["volumes"][-1]["hostPath"]["path"] = str(runtime.WORKSPACE_ROOT)
                with (
                    patch.object(runtime, "run", side_effect=readback(values)),
                    patch.object(runtime, "record_authority_status", return_value={"status": "current"}),
                    self.assertRaises(runtime.RuntimeError),
                ):
                    runtime.record_binding_status(policy)

    def test_record_binding_rollback_restores_owner_roots_and_disables_new_guards(self) -> None:
        calls = []
        with patch.object(runtime, "run", side_effect=lambda args, **kwargs: calls.append(args) or runtime.subprocess.CompletedProcess(args, 0, "", "")):
            runtime.apply_record_authority_binding(self.accepted_policy(), enabled=False)
        patches = [json.loads(args[args.index("--patch") + 1])["spec"]["template"]["spec"] for args in calls if "patch" in args]
        self.assertEqual(len(patches), 2)
        for pod in patches:
            for volume in pod["volumes"]:
                if volume.get("$patch") == "delete":
                    self.assertEqual(volume, {"name": runtime.INTAKE_OWNER_SOURCE_VOLUME, "$patch": "delete"})
                    continue
                self.assertIn(volume["hostPath"]["path"], [str(runtime.repo_path(owner)) for owner in runtime.record_authority.OWNERS])
            for item in pod["containers"][0]["env"]:
                if item["name"].endswith("REQUIRED") or item["name"] in {"OOS_SOURCE_REALIZATION_ENABLED", "OOS_DEV_INTEGRATION_PROFILES_ENABLED", "OOS_GOVERNED_PRODUCTS_ENABLED"}:
                    self.assertEqual(item["value"], "false")
            self.assertTrue(all(item.get("readOnly") is True or item == {"name": runtime.INTAKE_OWNER_SOURCE_VOLUME, "mountPath": "/sources", "$patch": "delete"} for item in pod["containers"][0]["volumeMounts"]))
        with patch.object(runtime, "run", return_value=runtime.subprocess.CompletedProcess([], 1, "", "")) as commands:
            runtime.apply_record_authority_binding(self.accepted_policy(), enabled=False)
            self.assertFalse(any("patch" in call.args[0] for call in commands.call_args_list))

    def test_primary_console_records_require_live_models_not_fixture_or_failed_reads(self) -> None:
        policy = self.accepted_policy()
        prototype = {"mode": "live", "projection": {"readModel": {"records": []}}}
        delivery = {"mode": "live", "projection": {"packages": []}}
        def response(value):
            context = Mock()
            context.__enter__ = Mock(return_value=io.BytesIO(json.dumps(value).encode()))
            context.__exit__ = Mock(return_value=False)
            return context
        with patch.object(runtime, "urlopen", side_effect=[response(prototype), response(delivery)]) as reads:
            self.assertEqual(runtime.require_console_primary_records(policy), {"prototype": 0, "delivery": 0})
            self.assertTrue(reads.call_args_list[0].args[0].endswith("/api/prototypes/records"))
            self.assertTrue(reads.call_args_list[1].args[0].endswith("/api/delivery/workspace"))
        for malformed in ({**prototype, "mode": "disconnected-preview"}, {"mode": "live", "projection": None}, {"mode": "live", "projection": {"readModel": {"records": {}}}}):
            with patch.object(runtime, "urlopen", return_value=response(malformed)), self.assertRaisesRegex(runtime.RuntimeError, "fixtures are not readiness"):
                runtime.require_console_primary_records(policy)
        with patch.object(runtime, "urlopen", side_effect=runtime.URLError("unavailable")), self.assertRaisesRegex(runtime.RuntimeError, "primary canonical read is unavailable"):
            runtime.require_console_primary_records(policy)

    def test_repository_refresh_does_not_wait_on_lifecycle_lock(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state = Path(temp_dir)
            with (
                patch.object(runtime, "STATE_ROOT", state),
                patch.object(runtime, "OPERATING_PROOF_LOCK_PATH", state / "lifecycle.lock"),
            ):
                with runtime.operating_proof_lock():
                    with self.assertRaisesRegex(runtime.RuntimeError, "lifecycle is busy"):
                        with runtime.operating_proof_lock(blocking=False):
                            self.fail("renewal acquired an occupied lifecycle lock")

    def test_rollback_removes_only_complete_runtime_bindings(self) -> None:
        policy = runtime.validate_policy()
        calls = []
        with (
            patch.object(runtime, "run", side_effect=lambda args, **kwargs: calls.append(args) or runtime.subprocess.CompletedProcess(args, 0, stdout="", stderr="")),
            patch.object(runtime, "namespace", return_value="devint-test"),
        ):
            runtime.remove_kubernetes_binding(policy)
        flattened = " ".join(" ".join(call) for call in calls)
        self.assertIn("OOS_PLATFORM_OPERATION_ENABLED-", flattened)
        self.assertIn("OOS_DEV_INTEGRATION_PROFILES_ENABLED-", flattened)
        self.assertIn("OOS_GOVERNED_PRODUCTS_ENABLED-", flattened)
        self.assertIn(runtime.SECRET_NAME, flattened)
        self.assertNotIn("WGCF_REPOSITORY_READINESS_CALLER_SECRET-", flattened)
        patch_call = next(call for call in calls if "patch" in call)
        state_patch = json.loads(patch_call[patch_call.index("--patch") + 1])
        pod = state_patch["spec"]["template"]["spec"]
        self.assertEqual(pod["volumes"], [
            {"name": runtime.OOS_STATE_VOLUME_NAME, "$patch": "delete"},
            {
                "name": "governance-console-repository-custody-state",
                "$patch": "delete",
            },
        ])
        self.assertEqual(pod["containers"][0]["volumeMounts"][0]["$patch"], "delete")
        self.assertIn("OOS_REPOSITORY_CUSTODY_ENABLED-", flattened)
        self.assertIn("OOS_REPOSITORY_LIFECYCLE_ENABLED-", flattened)
        self.assertIn("OOS_REPOSITORY_LIFECYCLE_HISTORY_ENABLED-", flattened)
        self.assertIn("OOS_REPOSITORY_LIFECYCLE_STATE_ROOT-", flattened)

    def test_rollback_removes_oos_binding_before_cross_domain_waits(self) -> None:
        policy = runtime.validate_policy()
        policy.pop("model_management")  # Model owner removal is tested separately.
        calls = []

        def fake_remove(_policy):
            calls.append("remove-oos-binding")
            return []

        def fake_run(args, **_kwargs):
            if runtime.RESOLVED_ACTIVATION_POLICY_PATH.name in " ".join(args):
                calls.append("cross-domain-rollback")
            return runtime.subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            activation = root / "cross-domain-policy.yaml"
            activation.write_text("present\n", encoding="utf-8")
            with (
                patch.object(runtime, "WORKSPACE_ROOT", root),
                patch.object(runtime, "STATE_ROOT", root / "state"),
                patch.object(runtime, "PRIVATE_ROOT", root / "state" / "private"),
                patch.object(runtime, "RECEIPT_ROOT", root / "state" / "receipts"),
                patch.object(runtime, "UNIT_ROOT", root / "units"),
                patch.object(runtime, "RESOLVED_ACTIVATION_POLICY_PATH", activation),
                patch.object(runtime, "remove_kubernetes_binding", side_effect=fake_remove),
                patch.object(runtime, "run", side_effect=fake_run),
            ):
                runtime.rollback(policy)
        self.assertEqual(calls[:2], ["remove-oos-binding", "cross-domain-rollback"])

    def test_incomplete_rollback_fails_without_success_receipt(self) -> None:
        policy = runtime.validate_policy()
        policy.pop("model_management")  # Isolate the existing binding-removal failure.
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            def fake_run(args, **_kwargs):
                failed = "set" in args and "env" in args
                return runtime.subprocess.CompletedProcess(args, 1 if failed else 0, stdout="", stderr="")

            with (
                patch.object(runtime, "WORKSPACE_ROOT", root),
                patch.object(runtime, "STATE_ROOT", root / "state"),
                patch.object(runtime, "PRIVATE_ROOT", root / "state" / "private"),
                patch.object(runtime, "RECEIPT_ROOT", root / "state" / "receipts"),
                patch.object(runtime, "UNIT_ROOT", root / "units"),
                patch.object(runtime, "RESOLVED_ACTIVATION_POLICY_PATH", root / "missing-policy.yaml"),
                patch.object(runtime, "run", side_effect=fake_run),
                patch.object(runtime, "namespace", return_value="devint-test"),
            ):
                with self.assertRaisesRegex(runtime.RuntimeError, "rollback is incomplete"):
                    runtime.rollback(policy)
            receipts = root / "state" / "receipts"
            self.assertFalse(any(receipts.glob("*-rollback.json")))

    def test_receipt_contains_digests_and_never_credentials(self) -> None:
        policy = runtime.validate_policy()
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(runtime, "RECEIPT_ROOT", Path(temp_dir)):
                path = runtime.receipt("status", policy, {"provider_active": True})
            value = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(value["content_digest"].startswith("sha256:"))
        self.assertFalse(value["credential_values_embedded"])
        self.assertNotIn("caller_secret", json.dumps(value).casefold())

    def test_verify_operating_reuses_exact_locked_receipt(self) -> None:
        policy = self.accepted_policy()
        proof = {
            "activation_receipt": "/private/activate.json",
            "invalid_credential_denied": True,
            "revoked_gate_denied": True,
            "stale_state_denied": True,
            "process_loss_recovered": True,
            "restart_receipt": "/private/restart.json",
            "rollback_receipt": "/private/rollback.json",
            "teardown_receipt": "/private/teardown.json",
            "restored_activation_receipt": "/private/restored.json",
            "normal_availability_restored": True,
            "repository_provisioning_restored": True,
            "repository_credentials_renewed": True,
            "workflow_credentials_renewed": True,
            "credential_refresh_receipt": "/private/refresh.json",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            state_root = Path(temp_dir) / "state"
            receipt_root = state_root / "receipts"
            lock_path = state_root / "verify-operating.lock"
            with (
                patch.object(runtime, "STATE_ROOT", state_root),
                patch.object(runtime, "RECEIPT_ROOT", receipt_root),
                patch.object(runtime, "OPERATING_PROOF_LOCK_PATH", lock_path),
            ):
                prior = runtime.receipt("verify-operating", policy, proof)
                with (
                    patch.object(runtime, "resolve_security_decision", return_value=(policy, {})),
                    patch.object(runtime, "activate", side_effect=AssertionError("cached proof must not activate")),
                ):
                    result = runtime.verify_operating(policy)
            self.assertEqual(result, prior)
            self.assertEqual(lock_path.stat().st_mode & 0o777, 0o600)

    def test_operating_receipt_reuse_rejects_stale_or_malformed_receipts(self) -> None:
        policy = self.accepted_policy()
        proof = {
            "activation_receipt": "/private/activate.json",
            "invalid_credential_denied": True,
            "revoked_gate_denied": True,
            "stale_state_denied": True,
            "process_loss_recovered": True,
            "restart_receipt": "/private/restart.json",
            "rollback_receipt": "/private/rollback.json",
            "teardown_receipt": "/private/teardown.json",
            "restored_activation_receipt": "/private/restored.json",
            "normal_availability_restored": True,
            "repository_provisioning_restored": True,
            "repository_credentials_renewed": True,
            "workflow_credentials_renewed": True,
            "credential_refresh_receipt": "/private/refresh.json",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            receipt_root = Path(temp_dir) / "receipts"
            with patch.object(runtime, "RECEIPT_ROOT", receipt_root):
                path = runtime.receipt("verify-operating", policy, proof)
                stale = json.loads(json.dumps(policy))
                stale["security"]["decision_digest"] = "sha256:" + "9" * 64
                self.assertIsNone(runtime.reusable_operating_receipt(stale))
                value = json.loads(path.read_text(encoding="utf-8"))
                value["content_digest"] = "sha256:" + "0" * 64
                path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")
                path.chmod(0o600)
                self.assertIsNone(runtime.reusable_operating_receipt(policy))


class WorkflowCredentialTests(unittest.TestCase):
    def manager(self, root: Path, *, minutes=50):
        module = runtime.workflow_credentials
        self.target = SimpleNamespace(namespace="devint-test", profile_id="accepted-idea-delivery", session_id="session-current")
        self.secrets = {}
        self.calls = []
        self.providers = []
        self.keys = []
        self.probe_http = 200
        self.consume_ok = True
        def key_loader(vault):
            key = root / (vault["secret_path"].split("/")[-1] + ".pem")
            key.write_text("synthetic private key")
            key.chmod(0o600)
            self.keys.append(key)
            return key
        def execute(args, **kwargs):
            self.calls.append((args, kwargs))
            if "get" in args:
                slug = next(slug for slug, secret in self.secrets.items() if secret["metadata"]["name"] in args)
                return SimpleNamespace(returncode=0, stdout=json.dumps(self.secrets[slug]))
            if "apply" in args:
                secret = json.loads(kwargs["input_value"])
                slug = next(slug for slug, old in self.secrets.items() if old["metadata"]["name"] == secret["metadata"]["name"])
                contract, _ = manager.contract(slug)
                field_manager = "platform-workspace-intake" if slug == "workspace-intake" else f"platform-{contract.workflow_slug}"
                self.assertIn("--server-side", args)
                self.assertIn("--field-manager=" + field_manager, args)
                self.assertNotIn("managedFields", secret["metadata"])
                self.assertEqual(secret["metadata"]["resourceVersion"], self.secrets[slug]["metadata"]["resourceVersion"])
                secret["metadata"]["resourceVersion"] = str(int(secret["metadata"]["resourceVersion"]) + 1)
                self.secrets[slug] = secret
            if "exec" in args:
                program = args[-1]
                provider = "if(!true)" in program
                if provider and not self.consume_ok:
                    return SimpleNamespace(returncode=1, stdout="")
                results = {slug: {"configured": True, **({"http": self.probe_http, "token_consumed": True,
                            "repository_id": manager.contract(slug)[0].repository_id,
                            **({"readiness_authenticated": True} if slug in module.READINESS_WORKFLOWS else {})} if provider else {})} for slug in module.WORKFLOWS}
                return SimpleNamespace(returncode=0, stdout=json.dumps(results))
            return SimpleNamespace(returncode=0, stdout="")
        manager = module.Credentials(repo_root=runtime.REPO_ROOT, workspace_root=root,
                                     session_manifest=root / "session.yaml", run=execute, private_key=key_loader,
                                     readiness_revision="a" * 40)
        manager.target = lambda contract: self.target
        manager.readiness_source = Mock(return_value=("synthetic-preserved-caller", "http://current-wgcf:8080"))
        for slug, ids in module.WORKFLOWS.items():
            contract, _ = manager.contract(slug)
            self.secrets[slug] = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                "metadata": {"name": contract.runtime_secret_name, "namespace": self.target.namespace, "resourceVersion": "42",
                    "labels": {"app.kubernetes.io/managed-by": "platform-engineering"},
                    "annotations": {module.ANNOTATION + "credential-binding-digest": module.intake_identity.binding_digest(
                        contract, *ids, module.ProviderRepository(contract.repository, contract.repository_id)),
                        module.ANNOTATION + "dev-integration-profile": self.target.profile_id,
                        module.ANNOTATION + "dev-integration-session": self.target.session_id,
                        module.ANNOTATION + "token-expires-at": (runtime.datetime.now(runtime.UTC) + timedelta(minutes=minutes)).isoformat()}},
                "data": {contract.runtime_secret_key: base64.b64encode(("ghs_old_" + slug).encode()).decode(),
                         "wgcf-caller-secret": base64.b64encode(b"synthetic-preserved-caller").decode()}}
        return manager

    def test_caller_only_drift_repairs_whole_group_without_mint_and_uses_resource_versions(self):
        module = runtime.workflow_credentials
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            manager.readiness_source.return_value = ("current-synthetic-caller-credential-123456", "http://current-wgcf:8080")
            with self.assertRaisesRegex(module.CredentialError, "projection is stale"):
                manager.status()
            with patch.object(module.intake_identity, "validated_token") as issue:
                result = manager.renew()
                issue.assert_not_called()
            self.assertEqual(result["refreshed"], [])
            self.assertEqual(len([args for args, _ in self.calls if "apply" in args]), 3)
            for slug in module.READINESS_WORKFLOWS:
                secret = self.secrets[slug]
                self.assertEqual(base64.b64decode(secret["data"]["wgcf-caller-secret"]).decode(), manager.readiness_source.return_value[0])
                self.assertEqual(secret["metadata"]["resourceVersion"], "43")
                self.assertTrue(result["identities"][slug]["readiness_authenticated"])
            versions = [json.loads(args[-1])["metadata"]["annotations"]
                        for args, _ in self.calls if "patch" in args][-1]
            for slug in module.READINESS_WORKFLOWS:
                self.assertEqual(versions[module.ANNOTATION + slug + "-credential-resource-version"], "43")
            patch_payload = [json.loads(args[-1]) for args, _ in self.calls if "patch" in args][-1]
            environment = patch_payload["spec"]["template"]["spec"]["containers"][0]["env"]
            self.assertEqual({item["name"]: item["value"] for item in environment if item["name"].startswith("WGCF_")}, {
                **{manager.contract(slug)[0].wgcf_implementation_ref_env: "a" * 40 for slug in module.READINESS_WORKFLOWS},
                "WGCF_PRODUCT_PUBLICATION_IMPLEMENTATION_REF": "a" * 40,
                "WGCF_WORKSPACE_INTAKE_IMPLEMENTATION_REF": "a" * 40})
            self.calls.clear()
            manager.renew()
            self.assertFalse(any("apply" in args for args, _ in self.calls))
            unchanged = [json.loads(args[-1])["metadata"]["annotations"]
                         for args, _ in self.calls if "patch" in args][-1]
            self.assertEqual(versions, unchanged)  # Same pod template, no restart.
            self.assertNotIn(manager.readiness_source.return_value[0], json.dumps(result))
            for args, _ in self.calls:
                self.assertNotIn(manager.readiness_source.return_value[0], json.dumps(args))

    def test_caller_replacement_loss_recovers_without_rotating_provider_tokens(self):
        module = runtime.workflow_credentials
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            manager.readiness_source.return_value = ("current-synthetic-caller-credential-123456", "http://current-wgcf:8080")
            self.consume_ok = False
            with patch.object(module.intake_identity, "validated_token") as issue:
                with self.assertRaisesRegex(module.CredentialError, "actual OOS"):
                    manager.renew()
                self.consume_ok = True
                self.calls.clear()
                manager.renew()
                issue.assert_not_called()
            self.assertFalse(any("apply" in args for args, _ in self.calls))
            self.assertEqual(len([args for args, _ in self.calls if "rollout" in args]), 1)

    def test_missing_or_wrong_readiness_source_denies_before_any_write(self):
        module = runtime.workflow_credentials
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            manager.readiness_source.side_effect = module.CredentialError("issuer consumption unavailable")
            with self.assertRaises(module.CredentialError):
                manager.renew()
            self.assertFalse(any("apply" in args or "patch" in args for args, _ in self.calls))

    def test_partial_caller_reconciliation_retains_completed_write_and_retry_finishes_remaining(self):
        module = runtime.workflow_credentials
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            manager.readiness_source.return_value = ("current-synthetic-caller-credential-123456", "http://current-wgcf:8080")
            project = manager._project_binding
            count = 0
            def interrupted(*args):
                nonlocal count
                count += 1
                if count == 2:
                    raise module.CredentialError("synthetic CAS conflict")
                project(*args)
            with patch.object(manager, "_project_binding", side_effect=interrupted):
                with self.assertRaises(module.CredentialError): manager.renew()
            self.calls.clear()
            with patch.object(module.intake_identity, "validated_token") as issue:
                manager.renew()
                issue.assert_not_called()
            self.assertEqual(len([args for args, _ in self.calls if "apply" in args]), 2)

    def test_one_provider_proof_per_generation_and_fail_on_concurrent_change(self):
        mod = runtime.workflow_credentials
        with tempfile.TemporaryDirectory() as temp:
            for minutes in (50, 5):
                manager = self.manager(Path(temp), minutes=minutes)
                with patch.object(mod.intake_identity, "validated_token", side_effect=self.issue) as mint:
                    result = manager.renew()
                self.assertEqual(mint.call_count, 5 if minutes == 5 else 0)
                self.assertEqual(set(result["identities"]), set(mod.WORKFLOWS))
                self.assertEqual(sum("exec" in args and "if(!true)" in args[-1] for args, _ in self.calls), 1)
            manager = self.manager(Path(temp))
            original = manager.probe
            def during_check(bindings, **opts):
                proof = original(bindings, **opts)
                if opts.get("wait_projection"):
                    self.secrets["prototype-landing"]["metadata"]["resourceVersion"] = "99"
                return proof
            with patch.object(manager, "probe", during_check), self.assertRaisesRegex(mod.CredentialError, "changed during"):
                manager.renew()

    def test_probe_diagnostics_never_forward_process_output(self):
        mod = runtime.workflow_credentials
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            bindings = {slug: manager.binding(slug) for slug in mod.WORKFLOWS}
            for output in ("private", '{"workflow":"group","stage":"github","reason":"private"}'):
                manager.run = Mock(return_value=SimpleNamespace(returncode=1, stdout=output, stderr="private"))
                with self.assertRaisesRegex(mod.CredentialError, "probe unavailable") as exc:
                    manager.probe(bindings)
                self.assertNotIn("private", str(exc.exception))

    def test_actual_generated_probe_checks_caller_consumption_and_readiness_authentication(self):
        module = runtime.workflow_credentials
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            bindings = {slug: manager.binding(slug) for slug in module.WORKFLOWS}
            caller_bad, issuer_stale, publication_stale, server_status = False, False, False, 404
            delayed_projection = False
            fault = ""
            def execute(args, **kwargs):
                program = args[-1]
                marker = "const specs="
                specs = json.loads(program.split(marker, 1)[1].split(";\n", 1)[0])
                environment = {"PATH": os.defpath}
                environment.update({"OOS_PRODUCT_PUBLICATION_ENABLED": "true", "OOS_WORKSPACE_INTAKE_ENABLED": "true",
                    "WGCF_PRODUCT_PUBLICATION_IMPLEMENTATION_REF": ("b" if publication_stale else "a") * 40,
                    "WGCF_WORKSPACE_INTAKE_IMPLEMENTATION_REF": "a" * 40})
                files, repositories = {}, {}
                for spec in specs:
                    environment.update(spec["required"])
                    files[environment[spec["file_env"]]] = base64.b64decode(bindings[spec["slug"]][2]["data"][manager.contract(spec["slug"])[0].runtime_secret_key]).decode()
                    repositories[files[environment[spec["file_env"]]]] = {"id": spec["id"], "full_name": spec["repository"]}
                    if "readiness" in spec:
                        environment[spec["readiness"]["secret_env"]] = "wrong-caller" if caller_bad else "synthetic-preserved-caller"
                        contract, _ = manager.contract(spec["slug"])
                        if issuer_stale:
                            environment[contract.wgcf_implementation_ref_env] = "b" * 40
                shim = "require('node:fs').readFileSync=(file)=>(" + json.dumps(files) + ")[file];\n"
                if delayed_projection:
                    shim += "const currentRead=require('node:fs').readFileSync;let projectionReads=0;require('node:fs').readFileSync=(file)=>++projectionReads<=5?'ghs_previous':currentRead(file);globalThis.setTimeout=(fn)=>{queueMicrotask(fn);return 0;};\n"
                shim += ("globalThis.fetch=async(url,options)=>url.startsWith('https://api.github.com/')?"
                    "{status:200,json:async()=>({total_count:1,repositories:[" + json.dumps(repositories)
                    + "[options.headers.Authorization.slice(7)]]})}:{status:" + str(server_status) + "};\n")
                return runtime.subprocess.run([runtime.shutil.which("node"), "-e", shim + fault + program], env=environment, text=True, capture_output=True)
            manager.run = execute
            result = manager.probe(bindings)
            self.assertTrue(all(result[slug]["readiness_authenticated"] for slug in module.READINESS_WORKFLOWS))
            fault = ("const ok=fetch;let seen=0;globalThis.fetch=async(...args)=>{"
                     "if(!seen++)throw Object.assign(Error('private'),{cause:{code:'ECONNRESET'}});return ok(...args)};")
            self.assertEqual(manager.probe(bindings), result)
            fault = ("let seen=0;globalThis.fetch=async()=>{if(++seen>2)throw Error('extra call');"
                     "throw Object.assign(Error('private'),{cause:{code:'EAI_AGAIN'}})};")
            with self.assertRaisesRegex(module.CredentialError, "proposal-target github interrupted"):
                manager.probe(bindings)
            for status in (403, 429, 503):
                fault = ("let seen=0;globalThis.fetch=async()=>{if(seen++)throw Error('extra call');"
                         "return {status:" + str(status) + "}};")
                with self.assertRaisesRegex(module.CredentialError, f"github http-{status}"):
                    manager.probe(bindings)
            fault = "globalThis.fetch=async()=>({status:200,json:async()=>{throw SyntaxError('private')}});"
            with self.assertRaisesRegex(module.CredentialError, "github invalid-json"):
                manager.probe(bindings)
            fault = ""
            delayed_projection = True
            self.assertEqual(manager.probe(bindings, wait_projection=True), result)
            delayed_projection = False
            issuer_stale = True
            self.assertTrue(all(value["configured"] for value in manager.probe(bindings, provider=False).values()))
            with self.assertRaises(module.CredentialError): manager.probe(bindings)
            issuer_stale = False
            publication_stale = True
            self.assertTrue(all(value["configured"] for value in manager.probe(bindings, provider=False).values()))
            with self.assertRaises(module.CredentialError): manager.probe(bindings)
            publication_stale = False
            caller_bad = True
            with self.assertRaises(module.CredentialError): manager.probe(bindings)
            caller_bad = False
            for status in (200, 401, 403, 503):
                server_status = status
                with self.subTest(status=status), self.assertRaises(module.CredentialError): manager.probe(bindings)

    def test_actual_readiness_source_rejects_wrong_principal_namespace_activation_and_unconsumed_issuer(self):
        module = runtime.workflow_credentials
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            bindings = {slug: manager.binding(slug) for slug in module.WORKFLOWS}
            namespace = "devint-governance-control-fabric-test"
            caller = "synthetic-authoritative-readiness-caller-123456"
            environment = [
                {"name": "WGCF_ARTIFACT_REGISTRY_OOS_CALLER_ID", "value": "operator-orchestration-service"},
                {"name": "WGCF_ARTIFACT_REGISTRY_OOS_CALLER_SECRET", "valueFrom": {"secretKeyRef": {
                    "name": module.READINESS_SECRET, "key": "oos-caller-secret"}}},
                *[{"name": "WGCF_" + slug.upper().replace("-", "_") + "_READINESS_ENABLED", "value": "true"}
                  for slug in module.READINESS_WORKFLOWS],
            ]
            deployment = {"spec": {"template": {"spec": {"containers": [{"name": "api", "env": environment}]}}}}
            secret = {"metadata": {"name": module.READINESS_SECRET, "namespace": namespace,
                "labels": {"devint.profile": "governance-control-fabric", "app.kubernetes.io/component": "artifact-registry-auth"}},
                "data": {"oos-caller-secret": base64.b64encode(caller.encode()).decode()}}
            consumed = {"consumed": True}
            def execute(args, **kwargs):
                value = consumed if "exec" in args else secret if "secret" in args else deployment
                self.assertNotIn(caller, json.dumps(args))
                return SimpleNamespace(returncode=0, stdout=json.dumps(value))
            manager.run = execute
            source = lambda: module.Credentials.readiness_source(manager, bindings)
            with patch.object(module.prototype_identity, "runner_owned_readiness_namespace", return_value=namespace):
                self.assertEqual(source(), (caller, f"http://{module.READINESS_DEPLOYMENT}.{namespace}.svc.cluster.local:8080"))
                environment[0]["value"] = "another-principal"
                with self.assertRaises(module.CredentialError): source()
                environment[0]["value"] = "operator-orchestration-service"
                secret["metadata"]["namespace"] = "other-namespace"
                with self.assertRaises(module.CredentialError): source()
                secret["metadata"]["namespace"] = namespace
                environment[-1]["value"] = "false"
                with self.assertRaises(module.CredentialError): source()
                environment[-1]["value"] = "true"
                consumed["consumed"] = False
                with self.assertRaises(module.CredentialError): source()

    def issue(self, args, contract):
        self.assertTrue(all(key.exists() for key in self.keys))
        self.assertEqual((args.app_id, args.installation_id), runtime.workflow_credentials.WORKFLOWS[args.private_key_file.stem])
        client = Mock()
        self.providers.append(client)
        return client, SimpleNamespace(token="ghs_new_" + args.private_key_file.stem,
                    expires_at=(runtime.datetime.now(runtime.UTC) + timedelta(minutes=60)).isoformat()), None

    def test_policy_requires_whole_closed_identity_group(self):
        policy = runtime.validate_policy()
        for required in ([], policy["workflow_credentials"]["required"][:-1], [*policy["workflow_credentials"]["required"], "unapproved"]):
            with self.subTest(required=required), self.assertRaises(runtime.workflow_credentials.CredentialError):
                runtime.workflow_credentials.validate_policy({**policy, "workflow_credentials": {"enabled": True, "required": required}})

    def test_target_reuses_existing_local_cluster_guard_before_secret_access(self):
        module = runtime.workflow_credentials
        manager = module.Credentials(repo_root=runtime.REPO_ROOT, workspace_root=Path("/tmp/test"),
                                     session_manifest=Path("/tmp/test/session.yaml"), run=Mock(), private_key=Mock())
        target = SimpleNamespace(namespace="devint-test")
        with patch.object(module, "load_dev_integration_target", return_value=target), patch.object(module, "verify_dev_integration_cluster", return_value=target) as verify:
            self.assertIs(manager.target(Mock()), target)
            verify.assert_called_once_with("k3s kubectl", target)
        with patch.object(module, "load_dev_integration_target", return_value=target), patch.object(module, "verify_dev_integration_cluster", side_effect=module.IdentityError("wrong cluster")):
            with self.assertRaisesRegex(module.IdentityError, "wrong cluster"):
                manager.binding("proposal-target")
        manager.run.assert_not_called()

    def test_expired_group_rotates_once_preserving_owner_fields_and_proves_consumption(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp), minutes=-5)
            with patch.object(runtime.workflow_credentials.intake_identity, "validated_token", side_effect=self.issue) as issue:
                result = manager.renew(extra_annotations={"repository-version": "current"})
            self.assertEqual(issue.call_count, 5)
            self.assertEqual(len(result["identities"]), 5)
            self.assertEqual(len([args for args, _ in self.calls if "patch" in args]), 1)
            self.assertEqual(len([args for args, _ in self.calls if "rollout" in args]), 1)
            self.assertFalse(any("restart" in args for args, _ in self.calls))
            for secret in self.secrets.values():
                self.assertEqual(base64.b64decode(secret["data"]["wgcf-caller-secret"]), b"synthetic-preserved-caller")
                self.assertEqual(secret["metadata"]["resourceVersion"], "43")
            for client in self.providers:
                client.revoke_token.assert_called_once()
                self.assertTrue(client.revoke_token.call_args.args[0].startswith("ghs_old_"))
            self.assertTrue(all(not key.exists() for key in self.keys))
            for args, kwargs in self.calls:
                for slug in runtime.workflow_credentials.WORKFLOWS:
                    self.assertNotIn("ghs_old_" + slug, json.dumps(args))
                    self.assertNotIn("ghs_new_" + slug, json.dumps(args))
            self.assertNotIn("ghs_", json.dumps(result))

    def test_unchanged_tick_and_interrupted_consumption_reuse_existing_delivery(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            with patch.object(runtime.workflow_credentials.intake_identity, "validated_token") as issue:
                result = manager.renew()
            issue.assert_not_called()
            self.assertEqual(result["refreshed"], [])
            patch_index = next(i for i, (args, _) in enumerate(self.calls) if "patch" in args)
            provider_index = next(i for i, (args, _) in enumerate(self.calls) if "exec" in args and "if(!true)" in args[-1])
            self.assertLess(patch_index, provider_index)
            self.assertEqual(len([args for args, _ in self.calls if "rollout" in args]), 1)

    def test_forced_github_renewal_preserves_pod_template_while_deployment_observations_change(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            manager.renew()
            before = [json.loads(args[-1]) for args, _ in self.calls if "patch" in args][-1]
            self.calls.clear()
            with patch.object(runtime.workflow_credentials.intake_identity, "validated_token", side_effect=self.issue):
                manager.renew(force=True)
            after = [json.loads(args[-1]) for args, _ in self.calls if "patch" in args][-1]
            self.assertEqual(before["spec"]["template"], after["spec"]["template"])
            self.assertNotEqual(before["metadata"]["annotations"], after["metadata"]["annotations"])
            self.assertTrue(all(value is None for key, value in after["spec"]["template"]["metadata"]["annotations"].items()
                                if "readiness-caller-digest" not in key))
            self.assertFalse(any("restart" in args for args, _ in self.calls))

    def test_shared_cluster_observation_is_scoped_to_one_read_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            manager.target = Mock(return_value=self.target)
            manager.status()
            self.assertEqual(manager.target.call_count, 2)
            self.assertEqual(sum("get" in args for args, _ in self.calls), 10)
            with self.assertRaisesRegex(runtime.workflow_credentials.CredentialError, "not admitted"):
                manager.binding("workspace-intake", target=SimpleNamespace(profile_id="unapproved"))

    def test_force_renews_all_even_before_expiry(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            with patch.object(runtime.workflow_credentials.intake_identity, "validated_token", side_effect=self.issue) as issue:
                manager.renew(force=True)
            self.assertEqual(issue.call_count, 5)

    def test_failed_consumption_keeps_owner_state_and_recovers_without_reminting(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp), minutes=-5)
            self.consume_ok = False
            with patch.object(runtime.workflow_credentials.intake_identity, "validated_token", side_effect=self.issue) as issue:
                with self.assertRaisesRegex(runtime.workflow_credentials.CredentialError, "actual OOS"):
                    manager.renew()
                self.assertEqual(issue.call_count, 5)
                for client in self.providers:
                    client.revoke_token.assert_not_called()
                self.consume_ok = True
                recovered = manager.renew()
                self.assertEqual(issue.call_count, 5)
                self.assertEqual(recovered["refreshed"], [])
                self.assertEqual(len(recovered["identities"]), 5)
            self.assertTrue(all(not key.exists() for key in self.keys))

    def test_invalid_mounted_token_is_renewed_even_with_fresh_expiry_annotation(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            self.probe_http = 401
            def issue(args, contract):
                self.probe_http = 200
                return self.issue(args, contract)
            with patch.object(runtime.workflow_credentials.intake_identity, "validated_token", side_effect=issue) as minted:
                result = manager.renew()
            self.assertEqual(minted.call_count, 5)
            self.assertEqual(len(result["refreshed"]), 5)

    def test_missing_key_denies_group_before_any_credential_change(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp), minutes=-5)
            original = manager.private_key
            def key(vault):
                if vault["secret_path"].endswith("prototype-closure"):
                    raise runtime.RuntimeError("Vault source unavailable")
                return original(vault)
            manager.private_key = key
            with patch.object(runtime.workflow_credentials.intake_identity, "validated_token") as issue:
                with self.assertRaisesRegex(runtime.RuntimeError, "Vault source"):
                    manager.renew()
            issue.assert_not_called()
            self.assertFalse(any("apply" in args for args, _ in self.calls))
            self.assertTrue(all(not key.exists() for key in self.keys))

    def test_binding_drift_and_missing_owner_secret_never_gain_activation_authority(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            for path, replacement in (("namespace", "wrong-owner"), ("resourceVersion", 42)):
                with self.subTest(path=path):
                    original = self.secrets["proposal-target"]["metadata"][path]
                    self.secrets["proposal-target"]["metadata"][path] = replacement
                    with self.assertRaises(runtime.workflow_credentials.CredentialError):
                        manager.status()
                    self.secrets["proposal-target"]["metadata"][path] = original
            manager.run = Mock(return_value=SimpleNamespace(returncode=1, stdout=""))
            with self.assertRaisesRegex(runtime.workflow_credentials.CredentialError, "commissioning"):
                manager.renew()

    def test_expired_stale_or_unconsumed_credentials_cannot_pass_status(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp), minutes=-1)
            with self.assertRaisesRegex(runtime.workflow_credentials.CredentialError, "expired"):
                manager.status()
            manager = self.manager(Path(temp))
            self.secrets["proposal-target"]["metadata"]["annotations"][runtime.workflow_credentials.ANNOTATION + "dev-integration-session"] = "prior-session"
            with self.assertRaisesRegex(runtime.workflow_credentials.CredentialError, "stale"):
                manager.status()
            manager = self.manager(Path(temp))
            self.consume_ok = False
            with self.assertRaisesRegex(runtime.workflow_credentials.CredentialError, "actual OOS"):
                manager.status()

    def test_provider_denial_is_not_readiness(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            for status in (401, 403):
                self.probe_http = status
                with self.subTest(status=status), self.assertRaises(runtime.workflow_credentials.CredentialError):
                    manager.status()

    def test_cas_replacement_failure_revokes_unprojected_token(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp), minutes=-5)
            execute = manager.run
            def conflict(args, **kwargs):
                if "apply" in args:
                    raise runtime.RuntimeError("conflict")
                return execute(args, **kwargs)
            manager.run = conflict
            with patch.object(runtime.workflow_credentials.intake_identity, "validated_token", side_effect=self.issue):
                with self.assertRaisesRegex(runtime.workflow_credentials.CredentialError, "replacement failed"):
                    manager.renew()
            self.providers[0].revoke_token.assert_called_once_with("ghs_new_proposal-target")
            self.assertTrue(all(not key.exists() for key in self.keys))

    def test_later_invalid_key_or_grant_cannot_partially_rotate_the_group(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp), minutes=-5)
            def invalid(args, contract):
                if args.private_key_file.stem == "prototype-maturity":
                    raise runtime.workflow_credentials.IdentityError("key invalid")
                return self.issue(args, contract)
            with patch.object(runtime.workflow_credentials.intake_identity, "validated_token", side_effect=invalid):
                with self.assertRaisesRegex(runtime.workflow_credentials.IdentityError, "key invalid"):
                    manager.renew()
            self.assertFalse(any("apply" in args for args, _ in self.calls))
            self.assertEqual(len(self.providers), 2)
            for provider in self.providers:
                self.assertTrue(provider.revoke_token.call_args.args[0].startswith("ghs_new_"))
            self.assertTrue(all(not key.exists() for key in self.keys))

    def test_wrong_repo_or_malformed_provider_proof_is_denied(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = self.manager(Path(temp))
            execute = manager.run
            def invalid(args, **kwargs):
                result = execute(args, **kwargs)
                if "exec" in args:
                    value = json.loads(result.stdout)
                    value["proposal-target"]["repository_id"] = 999
                    return SimpleNamespace(returncode=0, stdout=json.dumps(value))
                return result
            manager.run = invalid
            with self.assertRaisesRegex(runtime.workflow_credentials.CredentialError, "incomplete"):
                manager.status()


@unittest.skipUnless(os.environ.get("CONSOLE_NATIVE_KUBE_PROOF_NAMESPACE"), "native local-cluster proof is opt-in")
class NativeWorkflowCredentialOwnershipTests(unittest.TestCase):
    """Exercise the actual adapter without provider issuance or real Secrets."""

    def setUp(self):
        self.manager = runtime.workflow_credential_manager(runtime.validate_policy())
        self.contract, _ = self.manager.contract("proposal-target")
        self.target = self.manager.target(self.contract)  # Existing local-cluster/session guard.
        self.assertEqual(self.target.namespace, os.environ["CONSOLE_NATIVE_KUBE_PROOF_NAMESPACE"])
        self.names = []
        self.addCleanup(self.remove_objects)

    def remove_objects(self):
        for kind, name in self.names:
            runtime.run(["k3s", "kubectl", "-n", self.target.namespace, "delete", kind, name, "--ignore-not-found=true"])

    def kubectl(self, args, payload=None, *, check=True):
        return runtime.run(["k3s", "kubectl", "-n", self.target.namespace, *args],
                           input_value=json.dumps(payload) if payload is not None else None, check=check)

    def test_actual_readiness_issuer_must_match_current_security_review(self):
        # Read-only check of the real issuer. The candidate source is not
        # commissioned, and no credential or deployment is changed here.
        decision = runtime.yaml.safe_load((runtime.WORKSPACE_ROOT / "security-architecture" /
            runtime.validate_policy()["security"]["decision_ref"]).read_text())
        self.assertEqual(decision["status"], "accepted")
        self.manager.readiness_revision = decision["reviewed_revisions"]["workspace-governance-control-fabric"]
        bindings = {slug: self.manager.binding(slug) for slug in runtime.workflow_credentials.WORKFLOWS}
        caller, url = self.manager.readiness_source(bindings)
        self.assertGreaterEqual(len(caller), 32)
        self.assertIn("devint-governance-control-fabric-", url)
        self.manager.readiness_revision = "0" * 40
        with self.assertRaises(runtime.workflow_credentials.CredentialError):
            self.manager.readiness_source(bindings)

    def create(self, field_manager):
        name = "console-credential-ownership-proof-" + uuid.uuid4().hex[:12]
        payload = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name, "namespace": self.target.namespace},
                   "data": {"token": "synthetic-one", "unrelated": "retained"}}
        self.names.append(("configmap", name))
        self.kubectl(["apply", "--server-side", "--field-manager=" + field_manager, "-f", "-"], payload)
        current = json.loads(self.kubectl(["get", "configmap", name, "-o", "json"]).stdout)
        return payload, current

    def test_legacy_replace_reproduces_original_owner_recovery_conflict(self):
        field_manager = "platform-" + self.contract.workflow_slug
        original, current = self.create(field_manager)
        current["data"]["token"] = "synthetic-two"
        self.kubectl(["replace", "-f", "-"], current)
        original["data"]["token"] = "synthetic-three"
        denied = self.kubectl(["apply", "--server-side", "--field-manager=" + field_manager,
                               "--dry-run=server", "-f", "-"], original, check=False)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("conflict", denied.stderr.lower())

    def test_actual_adapter_preserves_each_owner_recovery_and_cas(self):
        for slug in runtime.workflow_credentials.WORKFLOWS:
            with self.subTest(slug=slug):
                contract, _ = self.manager.contract(slug)
                field_manager = "platform-workspace-intake" if slug == "workspace-intake" else "platform-" + contract.workflow_slug
                original, current = self.create(field_manager)
                stale = json.loads(json.dumps(current))
                current["data"]["token"] = "synthetic-two"
                self.manager._project_binding(slug, contract, self.target, current)
                stale["data"]["token"] = "synthetic-stale"
                with self.assertRaises(runtime.RuntimeError):
                    self.manager._project_binding(slug, contract, self.target, stale)
                original["data"]["token"] = "synthetic-three"
                self.kubectl(["apply", "--server-side", "--field-manager=" + field_manager, "-f", "-"], original)
                recovered = json.loads(self.kubectl(["get", "configmap", original["metadata"]["name"], "-o", "json"]).stdout)
                self.assertEqual(recovered["data"], {"token": "synthetic-three", "unrelated": "retained"})

    def test_actual_secret_producer_manifests_survive_renewal_and_recovery(self):
        module = runtime.workflow_credentials
        for slug in module.WORKFLOWS:
            with self.subTest(slug=slug):
                contract, _ = self.manager.contract(slug)
                field_manager = "platform-workspace-intake" if slug == "workspace-intake" else "platform-" + contract.workflow_slug
                token = SimpleNamespace(token="synthetic-original", expires_at="2026-10-16T10:00:00Z")
                if slug == "workspace-intake":
                    manifest = module.intake_identity.secret_manifest(contract, token, "synthetic-binding", self.target)
                else:
                    manifest = module.prototype_identity.secret_manifest(contract, token,
                        module.ProviderRepository(contract.repository, contract.repository_id),
                        "synthetic-binding", "synthetic-runtime", self.target, "synthetic-caller")
                original = module.yaml.safe_load(manifest)
                name = "console-credential-secret-proof-" + uuid.uuid4().hex[:12]
                original["metadata"]["name"] = name
                self.names.append(("secret", name))
                self.kubectl(["apply", "--server-side", "--field-manager=" + field_manager, "-f", "-"], original)
                current = json.loads(self.kubectl(["get", "secret", name, "-o", "json"]).stdout)
                stale = json.loads(json.dumps(current))
                current["data"][contract.runtime_secret_key] = base64.b64encode(b"synthetic-renewed").decode()
                if getattr(contract, "wgcf_secret_key", None):
                    current["data"][contract.wgcf_secret_key] = base64.b64encode(b"synthetic-current-wgcf-caller").decode()
                current["metadata"]["annotations"][module.ANNOTATION + "token-expires-at"] = "2026-10-16T11:00:00Z"
                self.manager._project_binding(slug, contract, self.target, current)
                projected = json.loads(self.kubectl(["get", "secret", name, "-o", "json"]).stdout)
                self.assertEqual(projected["data"], current["data"])
                with self.assertRaises(runtime.RuntimeError):
                    self.manager._project_binding(slug, contract, self.target, stale)
                original["stringData"][contract.runtime_secret_key] = "synthetic-recovered"
                original["metadata"]["annotations"][module.ANNOTATION + "token-expires-at"] = "2026-10-16T12:00:00Z"
                self.kubectl(["apply", "--server-side", "--field-manager=" + field_manager, "-f", "-"], original)
                recovered = json.loads(self.kubectl(["get", "secret", name, "-o", "json"]).stdout)
                self.assertEqual(recovered["data"], {key: base64.b64encode(value.encode()).decode()
                                 for key, value in original["stringData"].items()})


class LifecycleObservationLockTests(observation_tests.ObservationRefreshFixture, unittest.TestCase):
    def assert_lifecycle_waits_for_collector(self, *, collection_fails):
        self.publish()
        files = runtime.observation_refresh.paths(self.root)[1:]
        before = [path.read_bytes() for path in files]
        self.calls.clear()
        entered, finished = threading.Event(), threading.Event()
        errors = []

        def collect():
            entered.set()
            try:
                def runner(command):
                    if collection_fails:
                        self.calls.append(command)
                        return runtime.subprocess.CompletedProcess(command, 1, "", "unavailable API")
                    return self.runner(command)
                runtime.observation_refresh.refresh(self.root, operator="mfshaf7", runner=runner,
                    now=self.now + timedelta(seconds=30), wait_for_existing=True)
            except BaseException as exc:
                errors.append(exc)
            finally:
                finished.set()

        worker = threading.Thread(target=collect, daemon=True)
        with (runtime.observation_refresh.paths(self.root)[0] / "refresh.lock").open("r+") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            worker.start()
            self.assertTrue(entered.wait(1))
            self.assertFalse(finished.wait(0.1))
            self.assertEqual([], self.calls)
            self.assertEqual(before, [path.read_bytes() for path in files])
        self.assertTrue(finished.wait(3))
        worker.join(1)
        self.assertFalse(worker.is_alive())
        if collection_fails:
            self.assertEqual(1, len(errors))
            self.assertIsInstance(errors[0], runtime.observation_refresh.observations.ObservationError)
            self.assertEqual(before, [path.read_bytes() for path in files])
            self.publish()
        else:
            self.assertEqual([], errors)
            self.assertEqual(5, len(self.calls))
            self.assertNotEqual(before, [path.read_bytes() for path in files])

    def test_lifecycle_waits_for_real_collector_lock_then_publishes(self):
        self.assert_lifecycle_waits_for_collector(collection_fails=False)

    def test_failed_collection_after_wait_preserves_evidence_and_releases_lock(self):
        self.assert_lifecycle_waits_for_collector(collection_fails=True)


if __name__ == "__main__":
    unittest.main()
