"""Bound the authenticated OOS handoff to a reviewed Platform installation."""

from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
import threading
import time

from agent_source_instance import digest, invalid_constant, strict_object
from console_project_preview import ProjectPreview
from console_project_runtime_driver import K3sProjectClient, ProjectSandboxDriver
from console_project_runtime_operations import ProjectRuntimeError, ProjectRuntimeOperations, identifier
from console_project_runtime_sandbox import SandboxRecipe, WorkloadLimits
from console_project_runtime_settings import ProjectRuntimeSettings
from console_project_runtime_setup import CommittedSource, ProjectSetupError, ProjectSetupStore, RECIPES, inspect_setup, scope_key
from console_project_runtime_snapshot import bounded_file, directory_fd, matches_digest
from console_artifact_recovery import RecoveryDeferred


ACTION_PATHS = {
    "/v1/console-operations/project-runtime/run": "submit",
    "/v1/console-operations/project-runtime/read": "read",
    "/v1/console-operations/project-runtime/setup/read": "read_setup",
    "/v1/console-operations/project-runtime/settings/read": "read_settings",
    "/v1/console-operations/project-runtime/settings/inspect": "inspect_settings",
    "/v1/console-operations/project-runtime/settings/save": "save_settings",
    "/v1/console-operations/project-runtime/instance/read": "read_instance",
    "/v1/console-operations/project-runtime/instances/read": "list_instances",
    "/v1/console-operations/project-runtime/operation/logs": "read_logs",
    "/v1/console-operations/project-runtime/control": "control",
}
INPUT_BYTES = 32768


def runtime_configuration(configured):
    try:
        fields = configured["recipe"]
        recipe = SandboxRecipe(image=fields["image"], transfer_image=fields["transfer_image"],
            build=WorkloadLimits(**fields["build"]), serve=WorkloadLimits(**fields["serve"]),
            aggregate=WorkloadLimits(**fields["aggregate"]), storage_mib=fields["storage_mib"],
            output_mib=fields["output_mib"], run_port=fields["run_port"])
        limits = {key: configured[key] for key in
                  ("source_limits", "input_mib", "cache_mib", "cache_bytes", "cache_expanded_bytes")}
    except (KeyError, TypeError, ValueError) as error:
        raise ProjectRuntimeError("The reviewed project runtime input limits are invalid.") from error
    if any(type(limits[key]) is not int or limits[key] < 1
           for key in ("input_mib", "cache_mib", "cache_bytes", "cache_expanded_bytes")):
        raise ProjectRuntimeError("The reviewed project runtime input limits are invalid.")
    source_limits = limits["source_limits"]
    if not isinstance(source_limits, dict) or any(
            type(source_limits.get(key)) is not int or not 0 < source_limits[key] <= 9007199254740991
            for key in ("max_files", "max_bytes")):
        raise ProjectRuntimeError("The reviewed project source limits are invalid.")
    settings = ProjectRuntimeSettings(recipe, configured.get("settings", {}))
    preview_port = configured.get("browser_preview_port")
    if preview_port is not None and (type(preview_port) is not int or not 1024 <= preview_port <= 65535):
        raise ProjectRuntimeError("The reviewed browser preview port is invalid.")
    idle_seconds = configured.get("idle_stop_seconds")
    if idle_seconds is not None and (type(idle_seconds) is not int or idle_seconds < 1 or preview_port is None):
        raise ProjectRuntimeError("Idle Stop requires a reviewed positive duration and browser activity source.")
    return recipe, limits, settings, preview_port, idle_seconds


class ProjectRuntimeProvider:
    def __init__(self, lifecycle, *, admit, source_limits, owner_guard=nullcontext, settings=None, setup_source=None):
        self.lifecycle = lifecycle
        self.admit = admit
        if not isinstance(source_limits, dict) or any(
                type(source_limits.get(key)) is not int or not 0 < source_limits[key] <= 9007199254740991
                for key in ("max_files", "max_bytes")):
            raise ProjectRuntimeError("The reviewed project source limits are invalid.")
        self.capture_limits = {key: source_limits[key] for key in ("max_files", "max_bytes")}
        self.owner_guard = owner_guard
        self.settings = settings
        self.setup_source = setup_source
        self.workers = set()
        self.worker_lock = threading.Lock()

    @classmethod
    def from_policy(cls, policy, store, *, owner_guard=nullcontext):
        configured = policy.get("project_runtime")
        if not isinstance(configured, dict) or configured.get("enabled") is not True:
            return None
        security_digest = policy.get("security", {}).get("decision_digest")
        if not matches_digest(security_digest) or configured.get("security_decision_digest") != security_digest:
            raise ProjectRuntimeError("Project runtime requires its exact Platform Security approval.")
        private = Path(policy["runtime_state_root"]) / "project-runtime"
        snapshot_root = private / "snapshots"
        cache_root = private / "approved-dependencies"
        recipe, limits, settings, preview_port, idle_seconds = runtime_configuration(configured)
        setups = ProjectSetupStore(store)
        preview = ProjectPreview(preview_port, owner_guard=owner_guard) if preview_port is not None else None

        reviewed_admissions = configured.get("reviewed_admissions")

        def admitted(scope):
            identity = scope_key(scope)
            if reviewed_admissions is not None:
                record = reviewed_admissions.get(identity)
            else:
                try:
                    with directory_fd(private / "admitted-scopes") as directory:
                        with bounded_file(directory, f"{identity}.json", INPUT_BYTES) as (stream, size):
                            raw = stream.read(INPUT_BYTES + 1)
                    if len(raw) != size:
                        raise ValueError("changed admission")
                    record = json.loads(raw, object_pairs_hook=strict_object, parse_constant=invalid_constant)
                except (OSError, ValueError) as error:
                    raise ProjectRuntimeError("The current Platform project admission is unavailable.") from error
            subject = record.get("subject") if isinstance(record, dict) else None
            if (not isinstance(record, dict) or record.get("scope") != scope or record.get("security_decision_digest") != security_digest
                    or record.get("visibility") != "internal" or record.get("lane") != "local-dev-integration"
                    or not identifier(record.get("project_ref"))
                    or not isinstance(subject, dict) or subject.keys() != {"kind", "ref"}
                    or subject["kind"] not in ("prototype", "delivery") or not identifier(subject["ref"])
                    or type(record.get("data_mib")) is not int or not 0 <= record["data_mib"] <= recipe.storage_mib):
                raise ProjectRuntimeError("Project admission does not match this exact local Dev Integration scope.")
            if "max_data_mib" in record:
                data_budget = (recipe.storage_mib - limits["input_mib"] - limits["cache_mib"] - 2 * recipe.output_mib) // 2
                if type(record["max_data_mib"]) is not int or not record["data_mib"] <= record["max_data_mib"] <= data_budget:
                    raise ProjectRuntimeError("The reviewed data budget cannot preserve both the old and new project data.")
            return record

        def setup_source(admission):
            commit = admission.get("setup_commit")
            checkout = admission.get("setup_checkout")
            if not isinstance(checkout, str) or not Path(checkout).is_absolute():
                raise ProjectRuntimeError("Exact Git source has not been admitted for project setup.")
            return CommittedSource(Path(checkout), commit)

        def authorize(record, *, retained):
            binding = record["binding"]
            admission = admitted(binding["scope"])
            predecessor = (retained and binding["subject"]["kind"] == "prototype"
                           and admission["subject"].get("kind") == "delivery")
            if (admission["project_ref"] != binding["project_ref"]
                    or (admission["subject"] != binding["subject"] and not predecessor)):
                raise ProjectRuntimeError("The runtime operation does not match the current project admission.")
            setup = setups.read_revision(binding["scope"], binding["setup"]["configuration_revision"])
            if (setup is None and not retained) or (setup is not None and setup["setup"] != binding["setup"]):
                raise ProjectRuntimeError("The runtime operation does not match its retained setup revision.")
            workload = settings.workload(admission, setup.get("settings") if setup else None,
                                         enforce_policy=not retained or record.get("action") == "resume")
            return {**limits, **workload}

        def approved_dependencies(binding, lock_digest, image):
            identity = digest({"recipe": binding["setup"]["recipe_id"], "image": image, "lock_digest": lock_digest})
            try:
                with directory_fd(private / "dependency-approvals") as directory:
                    with bounded_file(directory, f"{identity[7:]}.json", INPUT_BYTES) as (stream, size):
                        raw = stream.read(INPUT_BYTES + 1)
                record = json.loads(raw, object_pairs_hook=strict_object, parse_constant=invalid_constant)
            except (OSError, ValueError):
                return None
            if (len(raw) != size or not isinstance(record, dict) or record.get("security_decision_digest") != security_digest
                    or record.get("identity") != identity or not matches_digest(record.get("digest"))
                    or type(record.get("bytes")) is not int):
                return None
            return {key: record[key] for key in ("identity", "digest", "bytes")}

        driver = ProjectSandboxDriver(private / "operations", kube=K3sProjectClient(), snapshot_root=snapshot_root,
                                      cache_root=cache_root, authorize=authorize, dependency_approval=approved_dependencies,
                                      preview=preview)
        provider = cls(ProjectRuntimeOperations(store, driver=driver,
                   browser_address=driver.browser_address if preview is not None else None), admit=admitted,
                   source_limits=limits["source_limits"], owner_guard=owner_guard, settings=settings,
                   setup_source=setup_source)
        if idle_seconds is not None:
            interval = max(1, min(15, idle_seconds // 4))
            driver.preview_activity = lambda record: provider.lifecycle.note_activity(
                record["binding"]["scope"], record["operation_id"])
            threading.Thread(target=provider._watch_idle, args=(idle_seconds, interval), daemon=True).start()
        return provider

    def _check_idle(self, seconds):
        for scope in self.lifecycle.idle_scopes():
            try:
                result = self.lifecycle.accept_idle_stop(scope, seconds, self.admit)
                if result is not None:
                    if result["state"] == "unknown":
                        self.lifecycle.observe(scope, result["command_id"], result["operation_id"])
                    else:
                        self._start_retained(scope, result)
            except (OSError, ValueError, RecoveryDeferred):
                continue

    def _watch_idle(self, seconds, interval):
        while True:
            time.sleep(interval)
            try:
                with self.owner_guard():
                    self._check_idle(seconds)
            except (OSError, ValueError, RecoveryDeferred):
                continue

    def _start_retained(self, scope, result, *, resume_reset=False):
        if result["state"] == "preparing" or (resume_reset and result["state"] == "unknown"):
            # The Platform lock owns the first dispatch and confirmation-bound
            # Reset recovery. HTTP returns the retained acknowledgement immediately.
            command, operation = result["command_id"], result["operation_id"]
            with self.worker_lock:
                if operation not in self.workers:
                    self.workers.add(operation)
                    worker = threading.Thread(target=self._run, args=(scope, command, operation), daemon=True)
                    try:
                        worker.start()
                    except RuntimeError:
                        self.workers.remove(operation)
                        raise
        return result

    def _run(self, scope, command, operation):
        try:
            with self.owner_guard():
                self.lifecycle.advance(scope, command, operation)
        except (OSError, ValueError, RecoveryDeferred):
            # Preserve the original reservation when the owner was unavailable
            # before dispatch. A read can report uncertainty without resubmitting.
            pass
        finally:
            with self.worker_lock:
                self.workers.discard(operation)

    def submit(self, binding):
        if not isinstance(binding, dict) or not isinstance(binding.get("scope"), dict):
            raise ProjectRuntimeError("A complete owner-bound project command is required.")
        admission = self.admit(binding["scope"])
        if admission["project_ref"] != binding.get("project_ref") or admission["subject"] != binding.get("subject"):
            raise ProjectRuntimeError("The broker project does not match the current Platform admission.")
        return self._start_retained(binding["scope"], self.lifecycle.accept_run(binding))

    def read_setup(self, value):
        admission = self._selected(value)
        record = self.lifecycle.setups.read(value["scope"])
        if record is None:
            raise ProjectRuntimeError("No reviewed runtime setup is recorded for this project.")
        return {"project_ref": admission["project_ref"], "subject": admission["subject"],
                "scope": record["scope"], "setup": record["setup"], "limits": self.capture_limits}

    def _selected(self, value, *fields):
        if not isinstance(value, dict) or value.keys() != {"scope", "project_ref", "subject", *fields}:
            raise ProjectRuntimeError("Select one exact admitted project subject.")
        admission = self.admit(value["scope"])
        if admission["project_ref"] != value["project_ref"] or admission["subject"] != value["subject"]:
            raise ProjectRuntimeError("The broker project does not match the current Platform admission.")
        return admission

    def _settings_result(self, admission, record):
        return {"scope": admission["scope"], "project_ref": admission["project_ref"], "subject": admission["subject"],
                "setup": record["setup"] if record else None,
                "source_commit": admission.get("setup_commit"),
                "configured_source_commit": record["inspection"]["base_commit"] if record else None,
                "save_command_id": record.get("save_command_id") if record else None,
                "configured": record is not None,
                **self.settings.readback(admission, record)}

    def read_settings(self, value):
        historical = isinstance(value, dict) and "configuration_revision" in value
        if historical:
            admission = self._selected(value, "configuration_revision")
            record = self.lifecycle.setups.read_revision(admission["scope"], value["configuration_revision"])
        else:
            admission = self._selected(value)
            record = self.lifecycle.setups.read(admission["scope"])
        return self._settings_result(admission, record)

    def inspect_settings(self, value):
        admission = self._selected(value, "source_commit")
        source = self._settings_source(admission, value["source_commit"])
        compatible = []
        for recipe in sorted(RECIPES):
            try:
                inspect_setup(source, admission["scope"], recipe)
            except ProjectSetupError:
                if recipe == "no-runtime":
                    raise
            else:
                compatible.append(recipe)
        recommended = next((recipe for recipe in ("node-frontend-api", "node-frontend", "node-api", "static",
                                                  "no-runtime") if recipe in compatible), None)
        return {**self._settings_result(admission, self.lifecycle.setups.read(admission["scope"])),
                "compatible_recipes": compatible, "recommended_recipe": recommended}

    def _settings_source(self, admission, expected):
        if expected is None or expected != admission.get("setup_commit"):
            raise ProjectRuntimeError("Admitted Git source changed. Inspect the current revision before saving.")
        return self.setup_source(admission)

    def save_settings(self, value):
        admission = self._selected(value, "source_commit", "expected_revision", "recipe_id", "changes", "command_id")
        if not identifier(value["command_id"]):
            raise ProjectRuntimeError("A tracked command ID is required to save project settings.")
        scope = admission["scope"]
        source = self._settings_source(admission, value["source_commit"])

        def checked_changes(current):
            latest = self.admit(scope)
            if latest != admission:
                raise ProjectRuntimeError("Project admission changed. Inspect the current settings before saving.")
            return self.settings.update(admission, current, value["changes"])

        record = self.lifecycle.setups.save(scope, requested_app_root=scope["app_root"], recipe_id=value["recipe_id"],
                                            expected_revision=value["expected_revision"], source=source,
                                            apply_settings=checked_changes, command_id=value["command_id"])
        return {**self._settings_result(admission, record),
                "changed": record["setup"]["configuration_revision"] != value["expected_revision"]}

    def read_instance(self, value):
        select_confirmation = isinstance(value, dict) and "include_reset_confirmation" in value
        admission = self._selected(value, *("include_reset_confirmation",) if select_confirmation else ())
        if select_confirmation and type(value["include_reset_confirmation"]) is not bool:
            raise ProjectRuntimeError("Choose whether to include the Reset confirmation revision.")
        include_reset = select_confirmation and value["include_reset_confirmation"]
        state = self.lifecycle.inspect(admission["scope"], include_reset_confirmation=include_reset)
        if state is not None:
            current = state["operation"]
            state["operation"] = self.read({"scope": admission["scope"], "command_id": current["command_id"],
                                            "operation_id": current["operation_id"]})
            if include_reset and state["operation"]["state"] != "stopped":
                state["reset_data_revision"] = None
        return {"project_ref": admission["project_ref"], "subject": admission["subject"], "instance": state}

    def list_instances(self, value):
        if not isinstance(value, dict) or value.keys() != {"installation_id", "after", "limit"}:
            raise ProjectRuntimeError("Choose a page of instances in this installation.")
        return self.lifecycle.list_instances(value["installation_id"], after=value["after"],
                                             limit=value["limit"], admit=self.admit)

    def read_logs(self, value):
        admission = self._selected(value, "command_id", "operation_id", "stream", "lines", "byte_limit")
        if not identifier(value["command_id"]) or not identifier(value["operation_id"]):
            raise ProjectRuntimeError("Choose the original project operation.")
        logs = self.lifecycle.read_logs(admission["scope"], value["command_id"], value["operation_id"],
                                        stream=value["stream"], lines=value["lines"], byte_limit=value["byte_limit"])
        return {"project_ref": admission["project_ref"], "operation_id": value["operation_id"],
                "command_id": value["command_id"], "stream": value["stream"], "logs": logs}

    def read(self, value):
        if not isinstance(value, dict) or value.keys() != {"scope", "command_id", "operation_id"}:
            raise ProjectRuntimeError("Read the original owner command for this project.")
        self.admit(value["scope"])
        with self.worker_lock:
            if value["operation_id"] in self.workers:
                return self.lifecycle.read(value["scope"], value["command_id"], value["operation_id"])
        return self.lifecycle.observe(value["scope"], value["command_id"], value["operation_id"])

    def control(self, command):
        if not isinstance(command, dict) or not isinstance(command.get("scope"), dict):
            raise ProjectRuntimeError("Select the exact admitted project before changing its instance.")
        self.admit(command["scope"])
        return self._start_retained(command["scope"], self.lifecycle.accept_control(command),
                                    resume_reset=command.get("action") == "reset")
