"""Project setup checks using an exact real Git tree and private owner state."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from platform_operation_provider import OperationStore
from agent_source_identity import write_json_atomic
from console_project_runtime_provider import ProjectRuntimeProvider
from console_project_runtime_sandbox import ProjectSandbox
from console_project_runtime_setup import CommittedSource, ProjectSetupError, ProjectSetupStore, scope_key


class ProjectRuntimeSetupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Project Setup Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / "app").mkdir()
        (self.repo / "app/index.html").write_text("<main>Admitted app</main>")
        (self.repo / "app/package.json").write_text(
            '{"scripts":{"build":"touch ../executed","start":"touch ../executed"}}',
        )
        (self.repo / "app/package-lock.json").write_text('{"lockfileVersion":3,"packages":{}}')
        (self.repo / "docs.md").write_text("A separately admitted workspace dependency.")
        self.commit = self.commit_all("Admitted source")
        self.operations = OperationStore(self.root / "owner-state")
        self.store = ProjectSetupStore(self.operations)
        self.scope = {
            "installation_id": "installation:test", "project_custody_ref": "project:test",
            "repository_id": 1234, "app_root": "app", "dependency_paths": ["docs.md"],
            "environment_ref": "devint:local",
        }

    def git(self, *arguments):
        return subprocess.run(["git", *arguments], cwd=self.repo, stdout=subprocess.PIPE, check=True).stdout.decode().strip()

    def commit_all(self, message):
        self.git("add", "--all")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def save(self, *, recipe="node-frontend", revision=None, app_root="app", scope=None, commit=None):
        return self.store.save(
            self.scope if scope is None else scope, requested_app_root=app_root,
            recipe_id=recipe, expected_revision=revision, source=CommittedSource(self.repo, commit or self.commit),
        )

    def test_canonical_source_is_inspected_without_project_execution(self):
        (self.repo / "app/package.json").write_text("changed in the working tree")
        saved = self.save()
        self.assertEqual(saved["inspection"], {"base_commit": self.commit, "recipe_id": "node-frontend"})
        self.assertEqual(self.save(revision=saved["setup"]["configuration_revision"]), saved)
        self.assertEqual(ProjectSetupStore(OperationStore(self.operations.root)).read(self.scope), saved)
        self.assertEqual({file.stat().st_mode & 0o777 for file in self.store.directory.iterdir()}, {0o600})
        self.assertFalse((self.repo / "executed").exists())

    def test_unauthorized_root_and_unsupported_recipes_preserve_current_setup(self):
        approved = self.save(recipe="static")
        revision = approved["setup"]["configuration_revision"]
        with self.assertRaisesRegex(ProjectSetupError, "differs from the current source authorization"):
            self.save(revision=revision, app_root=".")
        with self.assertRaisesRegex(ProjectSetupError, "supported Dev Integration recipe"):
            self.save(revision=revision, recipe="arbitrary-command")
        with self.assertRaisesRegex(ProjectSetupError, "missing or unsupported"):
            self.save(revision=revision, scope={**self.scope, "dependency_paths": ["missing"]})
        with self.assertRaisesRegex(ProjectSetupError, "needs review"):
            self.store.read({**self.scope, "repository_id": 5678})
        self.assertEqual(self.store.read(self.scope), approved)

    def test_settings_refuse_stale_or_unsafe_updates_without_losing_prior_settings(self):
        initial = self.save()
        ref = initial["setup"]["configuration_revision"]
        decision = "sha256:" + "4" * 64
        image = "example.invalid/node@sha256:" + "5" * 64
        size = {"cpu_millis": 100, "memory_mib": 128, "temporary_mib": 128, "deadline_seconds": 60}
        root = self.root / "project-runtime"
        selection = {"scope": self.scope, "project_ref": "project:test",
                     "subject": {"kind": "delivery", "ref": "delivery:11"}}
        admission = {**selection, "security_decision_digest": decision, "visibility": "internal",
                     "lane": "local-dev-integration", "setup_commit": self.commit, "setup_checkout": str(self.repo),
                     "data_mib": 16, "max_data_mib": 64}
        write_json_atomic(root / "admitted-scopes" / f"{scope_key(self.scope)}.json", admission)
        policy = {"runtime_state_root": str(self.root), "security": {"decision_digest": decision},
                  "project_runtime": {"enabled": True, "security_decision_digest": decision,
                                      "recipe": {"image": image, "transfer_image": image, "build": size, "serve": size,
                                                 "aggregate": {key: 3*value for key, value in size.items()},
                                                 "storage_mib": 512, "output_mib": 64, "run_port": 3000},
                                      "source_limits": {"max_files": 20, "max_bytes": 40000},
                                      "input_mib": 64, "cache_mib": 64, "cache_bytes": 65536,
                                      "cache_expanded_bytes": 65536,
                                      "settings": {"variable_names": ["APP_MODE"], "run_ports": [3000, 3200],
                                                   "embedding_origins": ["http://localhost:3317"]}}}
        provider = ProjectRuntimeProvider.from_policy(policy, self.operations)
        source = {**selection, "source_commit": self.commit}
        draft = {**source, "expected_revision": ref, "recipe_id": "node-frontend", "command_id": "project-settings:write-1",
                 "changes": {"development_variables": {"APP_MODE": "reviewed-app-value"}, "run_port": 3200,
                             "data_mib": 32, "embedding_origin": "http://localhost:3317",
                             "resources": {"build": {"cpu_millis": 90, "memory_mib": 110, "temporary_mib": 120},
                                           "serve": {"cpu_millis": 80, "memory_mib": 100, "temporary_mib": 110}}}}
        self.assertIn("node-frontend", provider.inspect_settings(source)["compatible_recipes"])
        self.assertEqual(provider.read_setup(selection)["setup"], initial["setup"])
        self.assertIsNone(provider.read_instance(selection)["instance"])
        for changes, reason in [
            ({"data_mib": 0}, "cannot shrink"),
            ({"app_root": "."}, "supported project runtime settings"),
            ({"run_port": 80}, "reviewed preview port"),
            ({"embedding_origin": "https://elsewhere.invalid:3317"}, "embedding origin"),
            ({"development_variables": {"PATH": "/host/bin"}}, "allowlist"),
            ({"development_variables": {"APP_MODE": "$(PORT)"}}, "bounded literal values"),
            ({"resources": {"build": {"cpu_millis": 9999}, "serve": {}}}, "resource limits"),
        ]:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, reason):
                provider.save_settings({**draft, "changes": changes})
        with self.assertRaisesRegex(ValueError, "does not match the current Platform admission"):
            provider.save_settings({**draft, "subject": {"kind": "delivery", "ref": "delivery:other"}})
        with self.assertRaisesRegex(ValueError, "Git source changed"):
            provider.save_settings({**draft, "source_commit": "7"*40})
        with patch("console_project_runtime_setup.write_json_atomic", wraps=write_json_atomic) as write:
            def interrupted(path, record):
                if path.name == f"{scope_key(self.scope)}.json":
                    raise OSError("simulated interruption before publishing current")
                return write_json_atomic(path, record)
            write.side_effect = interrupted
            with self.assertRaisesRegex(OSError, "simulated interruption before publishing current"):
                provider.save_settings(draft)
        self.assertEqual(self.store.read(self.scope), initial)
        saved = provider.save_settings(draft)
        self.assertNotIn("reviewed-app-value", json.dumps(saved))
        config = saved["setup"]["configuration_revision"]
        self.assertNotEqual(config, ref)
        self.assertTrue(saved.pop("changed"))
        self.assertEqual(provider.read_settings(selection), saved)
        self.assertIsNone(provider.read_settings({**selection, "configuration_revision": ref})["save_command_id"])
        self.assertEqual(provider.read_settings({**selection, "configuration_revision": config})["save_command_id"],
                         draft["command_id"])
        self.assertEqual(self.store.read_revision(self.scope, ref), initial)
        with self.assertRaisesRegex(ValueError, "Reload it"):
            provider.save_settings(draft)
        binding = {"scope": self.scope, "scope_digest": f"sha256:{scope_key(self.scope)}",
                   "project_ref": selection["project_ref"], "subject": selection["subject"], "setup": saved["setup"]}
        driver = provider.lifecycle.driver
        sandbox, settings = driver._sandbox({"binding": binding, "operation_id": "project-operation:" + "6" * 64})
        pod = sandbox.runtime_pod("node-frontend", artifact_claim=sandbox.volume_name("build"),
                                  development_variables=settings["development_variables"])
        self.assertFalse(pod["spec"]["enableServiceLinks"])
        self.assertFalse(pod["spec"]["automountServiceAccountToken"])
        container = pod["spec"]["containers"][0]
        self.assertEqual({entry["name"]: entry["value"] for entry in container["env"]}["APP_MODE"], "reviewed-app-value")
        self.assertEqual(container["ports"][0]["containerPort"], 3200)
        self.assertEqual(container["resources"]["limits"]["cpu"], "80m")
        self.assertEqual(settings["data_mib"], 32)
        self.assertEqual(settings["embedding_origin"], "http://localhost:3317")
        _, prior = driver._sandbox({"binding": {**binding, "setup": initial["setup"]},
                                    "operation_id": "project-operation:" + "7" * 64}, retained=True)
        self.assertEqual(prior["data_mib"], 16)
        self.assertEqual(prior["recipe"].run_port, 3000)
        self.assertEqual(prior["development_variables"], {})
        self.assertIsNone(prior["embedding_origin"])
        self.assertIsNone(provider.read_instance(selection)["instance"])

    def test_paired_node_setup_requires_frontend_and_api_start_scripts(self):
        with self.assertRaisesRegex(ProjectSetupError, "needs a start:frontend"):
            self.save(recipe="node-frontend-api")
        package = self.repo / "app/package.json"
        manifest = json.loads(package.read_text())
        manifest["scripts"].update({"start:frontend": "node frontend.mjs", "start": "node api.mjs"})
        package.write_text(json.dumps(manifest))
        saved = self.save(recipe="node-frontend-api", commit=self.commit_all("Declare both runtime roles"))
        self.assertEqual(saved["setup"]["recipe_id"], "node-frontend-api")
        self.assertFalse((self.repo / "executed").exists())

    def test_linked_or_malformed_manifests_do_not_become_setup(self):
        package = self.repo / "app/package.json"
        package.unlink()
        package.symlink_to("../docs.md")
        with self.assertRaisesRegex(ProjectSetupError, "manifest and lockfile"):
            self.save(commit=self.commit_all("Linked manifest"))
        package.unlink()
        package.write_text('{"scripts": {}, "scripts": {"build": "false"}}')
        with self.assertRaisesRegex(ProjectSetupError, "not valid JSON"):
            self.save(commit=self.commit_all("Ambiguous manifest"))
        with self.assertRaisesRegex(ProjectSetupError, "exact Git checkout"):
            CommittedSource(self.repo / "app", self.commit)
        self.assertIsNone(self.store.read(self.scope))

    def test_two_writers_from_the_same_revision_cannot_both_apply(self):
        first = self.save()
        revision = first["setup"]["configuration_revision"]
        start = Barrier(2)

        def update(recipe):
            start.wait(timeout=5)
            try:
                return self.save(recipe=recipe, revision=revision)
            except ProjectSetupError as error:
                self.assertIn("changed", str(error))
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(update, ["static", "no-runtime"]))
        self.assertEqual([result for result in results if result], [self.store.read(self.scope)])
        self.assertEqual(self.store.read(self.scope)["revision"], 2)

    def test_docs_setup_does_not_require_app_runtime_files(self):
        scope = {**self.scope, "app_root": ".", "dependency_paths": []}
        saved = self.save(recipe="no-runtime", app_root=".", scope=scope)
        self.assertEqual(saved["setup"]["recipe_id"], "no-runtime")
        self.assertFalse((self.repo / "executed").exists())


if __name__ == "__main__":
    unittest.main()
