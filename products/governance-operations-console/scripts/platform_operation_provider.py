#!/usr/bin/env python3
"""Serve the bounded Platform owner protocol for Console operations."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import UTC, datetime
import fcntl
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

import yaml

# Reuse the shared Platform issuer, not a Console-owned credential subsystem.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import console_dev_integration_profiles as dev_integration_profiles
import console_governed_products as governed_products
import console_release_dispatch as release_dispatch
import agent_source_intent as source_credentials
import console_record_authority as record_authority
import console_instance_source as instance_source
import console_private_source as private_source
import console_private_checkout as private_checkout
import console_artifact_recovery as artifact_recovery
import prototype_closure_disposition as closure_disposition
import prototype_closure_evidence as closure_evidence
import prototype_closure_identity as closure_identity
import console_model_profiles as model_profiles
from console_project_runtime_operations import ProjectRuntimeError
from console_project_runtime_provider import ACTION_PATHS as PROJECT_RUNTIME_PATHS, INPUT_BYTES as PROJECT_RUNTIME_INPUT_BYTES, ProjectRuntimeProvider
from console_project_runtime_setup import ProjectSetupError
from repository_provider_identity import ProviderHttpError
from agent_source_identity import RepositoryReadConnectionError


PRODUCT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PRODUCT_ROOT.parents[1]
DEFAULT_POLICY = PRODUCT_ROOT / "complete-runtime-policy.yaml"
TERMINAL_STATES = {"succeeded", "failed", "cancelled"}
IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,255}$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
ALLOWED_ACTIONS = {
    "dev-integration.start",
    "dev-integration.status",
    "dev-integration.access",
    "dev-integration.smoke",
    "dev-integration.stop",
    "dev-integration.promote-check",
    *source_credentials.ACTION_SET,
}


class ProviderError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, *, retry_at: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_at = retry_at


def closure_evidence_path(policy: dict[str, Any]) -> Path:
    contract = closure_identity.load_contract(REPO_ROOT / "security/prototype-closure-identity.yaml")
    account = policy["platform_operation_provider"]["operator_id"].removeprefix("operator:")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", account) or not contract.platform_evidence_filename:
        raise ProviderError(503, "platform_closure_disposition_unavailable", "Closure owner binding is invalid.")
    session = Path(policy["workspace_root"]) / ".dev-integration" / policy["runtime"]["session_profile"] / account
    state = session / contract.workflow_slug / "state"
    if state.resolve().parent.parent != session.resolve():
        raise ProviderError(503, "platform_closure_disposition_unavailable", "Closure owner state escapes its session.")
    return state / contract.platform_evidence_filename


def now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def source_inventory_snapshot(policy: dict[str, Any], source_intent: dict[str, Any] | None = None) -> source_credentials.identity.RepositoryInventorySnapshot | source_credentials.identity.InstanceSourceSnapshot:
    if policy.get("record_authority", {}).get("enabled") is not True:
        raise ProviderError(409, "platform_source_inventory_unavailable", "Source issuance requires current canonical record authority.")
    reviewed = policy.get("security", {}).get("reviewed_revisions", {}).get("workspace-governance")
    if not isinstance(reviewed, str) or not re.fullmatch(r"[0-9a-f]{40}", reviewed):
        raise ProviderError(409, "platform_source_inventory_unavailable", "Source issuance requires the exact accepted inventory control revision.")
    # Fixed owner-selected cache. No HTTP field can choose its path, revision,
    # schema, provider binding or freshness checkpoint.
    cache = Path(policy["runtime_state_root"]) / "record-authority"
    legacy = source_credentials.identity.RepositoryInventorySnapshot(**record_authority.read_repository_admission(cache, reviewed))
    if policy.get("instance_records", {}).get("enabled") is not True or source_intent is None:
        return legacy
    # Current positive legacy admission can authorize its original repository.
    # A missing legacy repository cannot select a guessed basename or fallback.
    if source_intent.get("purpose") == "ordinary-source":
        known = source_credentials.identity.contract_from_record_snapshot(
            source_credentials.identity.load_contract(REPO_ROOT / "security/agent-source-identity.yaml"), legacy)
        if any(repo.full_name == source_intent.get("repository") and repo.provider_repository_id == source_intent.get("repository_id") for repo in known.repositories):
            return legacy
    try:
        reader = instance_source_connection(policy, cache, reviewed)
        if source_intent.get("purpose") == "trusted-owner-bootstrap":
            subject = source_intent.get("subject", {})
            operation = "configure-verification" if subject.get("operation") == "configure-verification" else "bootstrap"
            current = reader.read(subject.get("owner_repo"), operation)
        else:
            current = reader.read_provider(str(source_intent.get("repository_id")), source_intent.get("repository"), "ordinary-source")
        return current if current is not None else legacy
    except (instance_source.InstanceSourceError, record_authority.RecordAuthorityError, OSError, ValueError, TypeError):
        raise source_credentials.SourceIntentError("platform_source_authority_unavailable",
            "Current source authority is unavailable or changed. Restore its connection and retry the original request.") from None


def instance_source_connection(policy: dict[str, Any], cache: Path, reviewed: str) -> instance_source.InstanceSourceReader:
    # The complete-runtime owner supplies this private binding after exact
    # acceptance. HTTP command input cannot choose its file, caller or endpoint.
    private = Path(policy["runtime_state_root"]) / "private"
    if private.is_symlink():
        raise instance_source.InstanceSourceError("The private source-reader binding is unavailable.")
    descriptor = os.open(private / "instance-source-reader.json", os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > 16384:
            raise instance_source.InstanceSourceError("The private source-reader binding is invalid.")
        binding = json.loads(stream.read(16385), object_pairs_hook=instance_source.strict_object)
    if (not isinstance(binding, dict) or set(binding) != {"schema_version", "instance_id", "base_url", "caller_id", "caller_secret"}
            or type(binding["schema_version"]) is not int or binding["schema_version"] != 1
            or binding["caller_id"] != "platform-engineering-source-reader"):
        raise instance_source.InstanceSourceError("The source-reader binding does not identify the protected Platform reader.")
    return instance_source.InstanceSourceReader(base_url=binding["base_url"], caller_id=binding["caller_id"], caller_secret=binding["caller_secret"],
        instance_id=binding["instance_id"], policy_reader=lambda: record_authority.read_instance_source_policy(cache, reviewed))


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def canonical_digest(value: Any) -> str:
    return f"sha256:{hashlib.sha256(canonical_bytes(value)).hexdigest()}"


def load_policy(path: Path = DEFAULT_POLICY) -> dict[str, Any]:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise ProviderError(503, "platform_provider_policy_invalid", "Platform provider policy is invalid.")
    provider = value.get("platform_operation_provider")
    if not isinstance(provider, dict):
        raise ProviderError(503, "platform_provider_policy_invalid", "Platform provider policy is incomplete.")
    required = {
        "caller_id", "composition_id", "operator_id", "profile_id",
        "security_gate_id", "subject_ref",
    }
    if not required.issubset(provider):
        raise ProviderError(503, "platform_provider_policy_invalid", "Platform provider policy is incomplete.")
    if provider["subject_ref"] != f"profile:{provider['profile_id']}":
        raise ProviderError(503, "platform_provider_policy_invalid", "Platform provider subject binding is invalid.")
    security = value.get("security")
    if not isinstance(security, dict) or security.get("gate_id") != provider["security_gate_id"]:
        raise ProviderError(503, "platform_provider_policy_invalid", "Platform provider Security binding is invalid.")
    return value


def git_head(repo_root: Path = REPO_ROOT) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode or not re.fullmatch(r"[0-9a-f]{40}", result.stdout.strip()):
        raise ProviderError(503, "platform_provider_source_unavailable", "Platform source revision is unavailable.")
    return result.stdout.strip()


def git_tree(repo_root: Path = REPO_ROOT) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD^{tree}"],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode or not re.fullmatch(r"[0-9a-f]{40}", result.stdout.strip()):
        raise ProviderError(503, "platform_provider_source_unavailable", "Platform source tree is unavailable.")
    return result.stdout.strip()


def require_security_activation(policy: dict[str, Any], source_version: str) -> None:
    security = policy["security"]
    if security.get("status") != "accepted":
        raise ProviderError(503, "platform_provider_security_gate_required", "The exact Platform Security gate is not accepted.")
    if not re.fullmatch(r"[0-9a-f]{40}", str(security.get("platform_revision", ""))):
        raise ProviderError(503, "platform_provider_security_gate_invalid", "The Security-reviewed Platform revision is invalid.")
    if security.get("platform_tree") != git_tree() and not model_profiles.admitted_policy_source(policy,REPO_ROOT):
        raise ProviderError(503, "platform_provider_security_gate_stale", "The Platform source tree is not the Security-accepted tree.")
    if not DIGEST.fullmatch(str(security.get("decision_digest", ""))):
        raise ProviderError(503, "platform_provider_security_gate_invalid", "The Platform Security decision digest is invalid.")
    if not str(security.get("decision_uri", "")).startswith("security-architecture://"):
        raise ProviderError(503, "platform_provider_security_gate_invalid", "The Platform Security decision URI is invalid.")


def capability_catalog(policy: dict[str, Any], source_version: str, *, activated: bool) -> dict[str, Any]:
    provider = policy["platform_operation_provider"]
    capabilities = []
    recovery_reason = artifact_recovery.blocked(Path(policy['runtime_state_root']))
    for action in sorted(ALLOWED_ACTIONS):
        source_action = action in source_credentials.ACTION_SET
        suffix = action.removeprefix("dev-integration.")
        available = activated or action in {"dev-integration.start", "dev-integration.status", "agent-source.revoke"}
        reason = None if available else 'The complete Console runtime is not active.'
        if recovery_reason and action not in {'dev-integration.status', 'dev-integration.access', 'agent-source.revoke'}:
            available = False
            reason = recovery_reason
        capabilities.append({
            "capability_id": action if source_action else f"dev-integration.{provider['profile_id']}.{suffix}",
            "action": action,
            "available": available,
            "unavailable_reason": reason,
            "required_capability": f"platform.{action}" if source_action else f"platform.dev-integration.{suffix}",
            "approval_required": True,
            "destructive": action in {"dev-integration.stop", "agent-source.revoke"},
        })
    return {
        "schema_version": 1,
        "catalog_id": "platform-console-operations",
        "source_version": source_version,
        "observed_at": now(),
        "freshness": "current",
        "subjects": [{
            "kind": "dev-integration-profile",
            "ref": provider["subject_ref"],
            "source_version": source_version,
            "owner": "platform-engineering",
            "capabilities": capabilities,
        }],
    }


def command_intent(command: dict[str, Any]) -> dict[str, Any]:
    return {
        key: command[key]
        for key in (
            "schema_version", "command_id", "idempotency_key", "correlation_id",
            "causation_id", "actor_ref", "subject", "capability_id", "action",
            "input", "requested_at",
        )
    }


def validate_command(command: Any, policy: dict[str, Any], source_version: str) -> dict[str, Any]:
    if not isinstance(command, dict):
        raise ProviderError(400, "platform_provider_command_invalid", "Platform command must be an object.")
    exact = {
        "schema_version", "command_id", "idempotency_key", "correlation_id",
        "causation_id", "actor_ref", "subject", "capability_id", "action",
        "input", "requested_at", "intent_digest", "approval",
    }
    if set(command) != exact or command.get("schema_version") != 1:
        raise ProviderError(400, "platform_provider_command_invalid", "Platform command fields are invalid.")
    for field in ("command_id", "idempotency_key", "correlation_id", "actor_ref", "capability_id"):
        if not IDENTIFIER.fullmatch(str(command.get(field, ""))):
            raise ProviderError(400, "platform_provider_command_invalid", f"Platform command {field} is invalid.")
    provider = policy["platform_operation_provider"]
    subject = command.get("subject")
    if subject != {
        "kind": "dev-integration-profile",
        "ref": provider["subject_ref"],
        "expected_source_version": source_version,
    }:
        raise ProviderError(409, "platform_provider_source_stale", "Platform command source binding is stale or invalid.")
    action = command.get("action")
    source_action = isinstance(action, str) and action in source_credentials.ACTION_SET
    expected_capability = action if source_action else f"dev-integration.{provider['profile_id']}.{str(action).removeprefix('dev-integration.')}"
    if action not in ALLOWED_ACTIONS or command.get("capability_id") != expected_capability:
        raise ProviderError(403, "platform_provider_capability_forbidden", "Platform command is outside the finite capability set.")
    if source_action:
        try:
            source_credentials.validate_operation_input(command.get("input"), caller_id=provider["caller_id"], operator_id=provider["operator_id"])
        except source_credentials.identity.IdentityError:
            raise ProviderError(400, "platform_source_intent_invalid", "Source credential intent binding is invalid.") from None
    elif command.get("input") != {}:
        raise ProviderError(400, "platform_provider_input_forbidden", "This Platform capability accepts no caller-selected input.")
    digest = canonical_digest(command_intent(command))
    approval = command.get("approval")
    if command.get("intent_digest") != digest or not isinstance(approval, dict):
        raise ProviderError(400, "platform_provider_approval_invalid", "Platform command approval is invalid.")
    if (
        approval.get("decision") != "approved"
        or approval.get("operator_id") != provider["operator_id"]
        or command.get("actor_ref") != provider["operator_id"]
        or approval.get("intent_digest") != digest
        or not IDENTIFIER.fullmatch(str(approval.get("decision_ref", "")))
    ):
        raise ProviderError(403, "platform_provider_approval_invalid", "Platform command lacks exact operator approval.")
    for field in ("requested_at",):
        try:
            datetime.fromisoformat(str(command[field]).replace("Z", "+00:00"))
        except ValueError:
            raise ProviderError(400, "platform_provider_command_invalid", f"Platform command {field} is invalid.") from None
    if set(approval) != {"decision", "operator_id", "decision_ref", "decided_at", "intent_digest"}:
        raise ProviderError(400, "platform_provider_approval_invalid", "Platform command approval fields are invalid.")
    try:
        datetime.fromisoformat(str(approval["decided_at"]).replace("Z", "+00:00"))
    except ValueError:
        raise ProviderError(400, "platform_provider_approval_invalid", "Platform command approval time is invalid.") from None
    return json.loads(json.dumps(command))


def process_identity(pid: int) -> dict[str, Any] | None:
    try:
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
        tail = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        start_ticks = int(tail[19])
    except (OSError, IndexError, ValueError):
        return None
    return {"pid": pid, "boot_id": boot_id, "start_ticks": start_ticks}


def worker_is_current(worker: Any) -> bool:
    if not isinstance(worker, dict) or set(worker) != {"pid", "boot_id", "start_ticks", "started_at"}:
        return False
    pid = worker.get("pid")
    if not isinstance(pid, int) or pid <= 1:
        return False
    observed = process_identity(pid)
    return observed is not None and all(observed[key] == worker.get(key) for key in observed)


class OperationStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.operations = root / "operations"
        self.logs = root / "logs"
        for path in (root, self.operations, self.logs):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.chmod(0o700)

    def key(self, command_id: str) -> str:
        return hashlib.sha256(command_id.encode()).hexdigest()

    def path(self, command_id: str) -> Path:
        return self.operations / f"{self.key(command_id)}.json"

    def lock_path(self, command_id: str) -> Path:
        return self.operations / f"{self.key(command_id)}.lock"

    @contextmanager
    def lock(self, command_id: str) -> Iterator[None]:
        path = self.lock_path(command_id)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def read(self, command_id: str) -> dict[str, Any] | None:
        path = self.path(command_id)
        if not path.exists():
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("command", {}).get("command_id") != command_id:
            raise ProviderError(503, "platform_provider_state_invalid", "Platform operation state is invalid.")
        return value

    def write(self, record: dict[str, Any]) -> None:
        target = self.path(record["command"]["command_id"])
        descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(record, stream, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def operation_id(command_id: str) -> str:
    return f"platform-owner-operation:{hashlib.sha256(command_id.encode()).hexdigest()[:24]}"


def event(record: dict[str, Any], state: str, summary: str) -> None:
    if record.get("release") and record["events"] and record["events"][-1]["state"] == state and record["events"][-1]["summary"] == summary:
        return  # Polling the same owner phase must not grow the event journal.
    sequence = len(record["events"]) + 1
    record["events"].append({
        "event_id": f"event:{record['command']['command_id']}:{sequence}",
        "sequence": sequence,
        "state": state,
        "occurred_at": now(),
        "summary": summary,
    })
    record["state"] = state
    record["updated_at"] = record["events"][-1]["occurred_at"]


def projection(record: dict[str, Any]) -> dict[str, Any]:
    command = record["command"]
    return {
        **({"release_workflow": release_dispatch.public_evidence(record)} if record.get("release") else {}),
        "schema_version": 1,
        "operation_id": record["operation_id"],
        "command_id": command["command_id"],
        "correlation_id": command["correlation_id"],
        "state": record["state"],
        "attempt": record["attempt"],
        "subject_ref": command["subject"]["ref"],
        "capability_id": command["capability_id"],
        "action": command["action"],
        "retryable": record["retryable"],
        "cancel_available": record["cancel_available"],
        "blocker": record["blocker"],
        "failure": record["failure"],
        "receipt": record["receipt"],
        "safe_log_ref": record["safe_log_ref"],
        "updated_at": record["updated_at"],
        "events": record["events"],
    }


def runner_command(action: str, policy: dict[str, Any]) -> list[str]:
    provider = policy["platform_operation_provider"]
    script = REPO_ROOT / "scripts" / "dev_integration.py"
    workspace = str(Path(policy["workspace_root"]))
    profile = provider["profile_id"]
    composition = provider["composition_id"]
    common = [sys.executable, str(script)]
    if action == "dev-integration.start":
        # The existing coordinator restores the whole accepted Console boundary
        # through its retained profile unit, including canonical-data bindings.
        return [sys.executable, str(PRODUCT_ROOT / "scripts/console_complete_runtime.py"), "activate"]
    if action == "dev-integration.status":
        return [*common, "status", "--composition", composition, "--workspace-root", workspace]
    if action == "dev-integration.stop":
        return [*common, "down", "--composition", composition, "--workspace-root", workspace]
    if action == "dev-integration.smoke":
        return [*common, "smoke", "--profile", profile, "--composition-context", composition, "--workspace-root", workspace]
    mapped = action.removeprefix("dev-integration.").replace("-", "_")
    if mapped in {"access", "promote_check"}:
        cli_action = "promote-check" if mapped == "promote_check" else mapped
        return [*common, cli_action, "--profile", profile, "--workspace-root", workspace]
    raise ProviderError(403, "platform_provider_capability_forbidden", "Platform action is not executable.")


def new_record(command: dict[str, Any], source_version: str) -> dict[str, Any]:
    timestamp = now()
    record = {
        "operation_id": operation_id(command["command_id"]),
        "command": command,
        "command_digest": canonical_digest(command),
        "source_version": source_version,
        "state": "queued",
        "attempt": 1,
        "retryable": False,
        "cancel_available": command["action"] not in source_credentials.ACTION_SET,
        "blocker": None,
        "failure": None,
        "receipt": None,
        "safe_log_ref": f"platform-log://operations/{hashlib.sha256(command['command_id'].encode()).hexdigest()}",
        "worker": None,
        "events": [],
        "updated_at": timestamp,
    }
    event(record, "queued", "Platform accepted the exact command for bounded execution.")
    return record


def spawn_worker(store: OperationStore, record: dict[str, Any], policy_path: Path) -> None:
    process = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--policy", str(policy_path),
            "--state-root", str(store.root),
            "worker", record["command"]["command_id"],
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    identity = process_identity(process.pid)
    if identity is None:
        raise ProviderError(503, "platform_provider_worker_unavailable", "Platform worker identity could not be established.")
    record["worker"] = {**identity, "started_at": now()}
    store.write(record)


def reconcile_worker(record: dict[str, Any]) -> bool:
    if record["state"] not in {"queued", "running"} or worker_is_current(record.get("worker")):
        return False
    record["worker"] = None
    record["cancel_available"] = False
    record["retryable"] = True
    record["blocker"] = {
        "code": "platform_owner_worker_lost",
        "owner": "platform-engineering",
        "reason": "The recorded worker is no longer the same live process after recovery.",
        "supported_dispositions": ["workaround", "defer"],
        "next_action": "retry-same-operation",
    }
    event(record, "blocked", "Platform blocked the operation after exact worker identity was lost.")
    return True


def execute_worker(store: OperationStore, policy: dict[str, Any], command_id: str) -> int:
    try:
        with artifact_recovery.owner_guard(store.root.parent, exclusive=False):
            return _execute_worker(store, policy, command_id)
    except artifact_recovery.RecoveryDeferred as exc:
        with store.lock(command_id):
            record = store.read(command_id)
            if record is not None and record['state'] == 'queued':
                record.update(worker=None, cancel_available=False, retryable=True)
                record['blocker'] = {'code': 'platform_artifact_recovery_busy', 'owner': 'platform-engineering',
                                     'reason': str(exc), 'supported_dispositions': ['defer'], 'next_action': 'retry-same-operation'}
                event(record, 'blocked', 'Platform deferred owner work while artifact recovery holds the lifecycle boundary.')
                store.write(record)
        return 1


def _execute_worker(store: OperationStore, policy: dict[str, Any], command_id: str) -> int:
    with store.lock(command_id):
        record = store.read(command_id)
        if record is None or record["state"] != "queued":
            return 0
        reason = artifact_recovery.blocked(Path(policy['runtime_state_root']))
        if reason and record['command']['action'] not in {'dev-integration.status', 'dev-integration.access', 'agent-source.revoke'}:
            raise artifact_recovery.RecoveryDeferred(reason)
        if record["command"]["action"] in source_credentials.ACTION_SET:
            try:
                current_source = git_head()
                require_security_activation(policy, current_source)
                if current_source != record["source_version"]:
                    raise ProviderError(409, "platform_provider_source_stale", "Queued source credential command requires its exact Platform source.")
                validate_command(record["command"], policy, current_source)
                if record["command"]["action"] != "agent-source.revoke" and not activation_is_current(policy, current_source):
                    raise ProviderError(409, "platform_source_runtime_inactive", "Credential issuance requires the current accepted Console runtime; exact revocation remains available.")
            except ProviderError as exc:
                record["cancel_available"] = False
                record["retryable"] = False
                record["failure"] = {"code": exc.code, "detail": str(exc), "owner": "platform-engineering"}
                record["receipt"] = terminal_receipt(record, "failed", "none")
                event(record, "failed", "Platform rejected stale or invalid credential authority before issuance.")
                store.write(record)
                return 1
        record["cancel_available"] = record["command"]["action"] not in source_credentials.ACTION_SET
        event(record, "running", "Platform started the bounded owner operation.")
        store.write(record)
    log_path = store.logs / f"{store.key(command_id)}-attempt-{record['attempt']}.log"
    credential_receipt = None
    credential_failure = None
    with log_path.open("w", encoding="utf-8") as log:
        log_path.chmod(0o600)
        if record["command"]["action"] in source_credentials.ACTION_SET:
            try:
                # All executable/custody paths are owner-selected, never HTTP input.
                # OOS must resolve canonical start/session truth before dispatch.
                args = argparse.Namespace(
                    contract=REPO_ROOT / "security/agent-source-identity.yaml", sandbox=False,
                    runtime_root=None, workspace_repo_inventory=Path(policy["workspace_root"]) / "workspace-governance/contracts/repos.yaml",
                    provider_api_base_url=None, vault_command="vault", private_key_file=None,
                )
                credential_receipt = source_credentials.operate(
                    args, state_root=store.root, action=record["command"]["action"], command_id=command_id,
                    input_value=record["command"]["input"],
                    caller_id=policy["platform_operation_provider"]["caller_id"],
                    operator_id=policy["platform_operation_provider"]["operator_id"],
                    inventory_reader=lambda: source_inventory_snapshot(policy, record["command"]["input"]["source_intent"]),
                )
                returncode = 0
                log.write("Exact source-intent credential operation completed; secret-free receipt retained.\n")
            except source_credentials.SourceIntentError as exc:
                returncode = 1
                credential_failure = {"code": exc.code, "detail": str(exc), "owner": "platform-engineering"}
                if exc.retry_after is not None:
                    credential_failure["retry_after"] = exc.retry_after
                log.write(f"{exc.code}: {exc}\n")
            except Exception:
                # Provider/Vault errors may contain sensitive response details.
                # Never project those exceptions or subprocess output into logs.
                returncode = 1
                log.write("Source credential action failed safely; retain original command and recover or revoke its exact intent.\n")
        else:
            result = subprocess.run(
                runner_command(record["command"]["action"], policy),
                stdout=log, stderr=subprocess.STDOUT, text=True, check=False,
            )
            returncode = result.returncode
    with store.lock(command_id):
        current = store.read(command_id)
        if current is None or current["state"] in TERMINAL_STATES:
            return 0
        current["cancel_available"] = False
        current["worker"] = None
        if returncode == 0:
            current["retryable"] = False
            current["receipt"] = terminal_receipt(current, "succeeded", "verified")
            if credential_receipt is not None:
                current["receipt"]["source_credential"] = credential_receipt
            event(current, "succeeded", "Platform owner command completed with current readback.")
        else:
            current["retryable"] = True
            current["failure"] = credential_failure or {
                "code": "platform_owner_command_failed",
                "detail": "The bounded Platform owner command failed; inspect the safe log reference.",
                "owner": "platform-engineering",
            }
            current["receipt"] = terminal_receipt(current, "failed", "partial" if current["command"]["action"] in source_credentials.ACTION_SET else "none")
            event(current, "failed", "Platform owner command failed without claiming success.")
        store.write(current)
    return returncode


def terminal_receipt(record: dict[str, Any], outcome: str, effect: str) -> dict[str, Any]:
    return {
        **({"release_workflow": release_dispatch.public_evidence(record)} if record.get("release") else {}),
        "receipt_ref": f"platform-receipt://operations/{record['operation_id']}/attempt/{record['attempt']}",
        "outcome": outcome,
        "recorded_at": now(),
        "source_version": record["source_version"],
        "effect": effect,
    }


class ProviderService:
    def __init__(self, policy: dict[str, Any], policy_path: Path, store: OperationStore, source_version: str) -> None:
        self.policy = policy
        self.policy_path = policy_path
        self.store = store
        self.source_version = source_version
        self.release_dispatcher = release_dispatch.ReleaseDispatcher(policy, store)
        require_security_activation(policy, source_version)
        self.project_runtime = ProjectRuntimeProvider.from_policy(policy, store, owner_guard=self.project_runtime_guard)

    @contextmanager
    def project_runtime_guard(self):
        root = Path(self.policy["runtime_state_root"])
        with artifact_recovery.owner_guard(root, exclusive=False):
            if not activation_is_current(self.policy, self.source_version) or artifact_recovery.blocked(root):
                raise ProjectRuntimeError("The exact Platform owner runtime is unavailable during recovery.")
            yield

    def catalog(self) -> dict[str, Any]:
        active = activation_is_current(self.policy, self.source_version)
        catalog = capability_catalog(self.policy, self.source_version, activated=active)
        view = self.release_dispatcher.source_view()
        subjects = release_dispatch.catalog_subjects(self.policy, reader=view.reader)
        reason = artifact_recovery.blocked(Path(self.policy["runtime_state_root"]))
        if not active or reason or view.posture != "owner-main":
            for subject in subjects:
                for capability in subject["capabilities"]:
                    capability.update(available=False, unavailable_reason=reason or view.reason or "The reviewed Console runtime is not active.")
        catalog["subjects"].extend(subjects)
        return catalog

    def products(self, query: dict[str, str]) -> dict[str, Any]:
        try:
            view = self.release_dispatcher.source_view()
            result = governed_products.read_products(self.policy, query=query, reader=view.reader, observed=view.observed)
            result.update(source_posture=view.posture, source_notice=view.reason)
            if view.posture != "owner-main":
                for product in result["products"]:
                    for workflow in product["workflows"]:
                        if workflow.get("native"):
                            workflow["native"].update(available=False, unavailable_reason=view.reason)
            return result
        except dev_integration_profiles.ProfileReadError:
            raise ProviderError(409, "platform_product_read_unavailable", "Committed product records are unavailable or changed; refresh owner source.") from None

    def profiles(self, query: dict[str, str]) -> dict[str, Any]:
        try:
            return dev_integration_profiles.read_profiles(self.policy, query=query)
        except dev_integration_profiles.ProfileReadError as exc:
            raise ProviderError(409, "platform_profile_read_unavailable", str(exc)) from None

    def closure_disposition(self, body: Any) -> dict[str, Any]:
        if not activation_is_current(self.policy, self.source_version):
            raise ProviderError(503, "platform_closure_disposition_unavailable",
                "The current reviewed Console runtime is required.")
        try:
            observed = closure_disposition.absent(self.policy, body)
            proof = closure_evidence.post_merge_disposition(argparse.Namespace(**observed))
            # The mounted file belongs to the existing Closure identity, not
            # the provider's command journal or caller-selected storage.
            evidence = closure_evidence_path(self.policy)
            closure_evidence.record(evidence, proof)
            return proof
        except Exception:
            raise ProviderError(503, "platform_closure_disposition_unavailable",
                "Exact current graduation and managed runtime absence are not proven.") from None

    def inspect_source_authority(self, body: Any) -> dict[str, Any]:
        """Host admission read only; no source key, token or operation journal."""
        if (not isinstance(body, dict) or set(body) != {"schema_version", "owner_repo", "operation"}
                or type(body["schema_version"]) is not int or body["schema_version"] != 1
                or not isinstance(body["owner_repo"], str) or not instance_source.NAME.fullmatch(body["owner_repo"])
                or not isinstance(body["operation"], str) or body["operation"] not in instance_source.OPERATIONS):
            raise ProviderError(400, "platform_source_authority_input_invalid", "Select one source owner and operation.")
        if self.policy.get("instance_records", {}).get("enabled") is not True:
            raise ProviderError(503, "platform_source_authority_disabled", "Internal source admission is not enabled in the accepted composition.")
        require_security_activation(self.policy, self.source_version)
        if not activation_is_current(self.policy, self.source_version):
            raise ProviderError(503, "platform_source_authority_inactive", "Current accepted source admission is required.")
        root = Path(self.policy["runtime_state_root"])
        reviewed = self.policy.get("security", {}).get("reviewed_revisions", {}).get("workspace-governance")
        if not isinstance(reviewed, str) or not re.fullmatch(r"[0-9a-f]{40}", reviewed):
            raise ProviderError(503, "platform_source_authority_unconfigured", "The accepted source policy binding is required.")
        try:
            with artifact_recovery.owner_guard(root, exclusive=False):
                if artifact_recovery.blocked(root):
                    raise ProviderError(503, "platform_source_authority_recovery_required", "Restore the accepted source authority before continuing.")
                policy = record_authority.read_instance_source_policy(root / "record-authority", reviewed)
                snapshot = instance_source_connection(self.policy, root / "record-authority", reviewed).read(body["owner_repo"], body["operation"])
                if record_authority.read_instance_source_policy(root / "record-authority", reviewed) != policy:
                    raise instance_source.InstanceSourceError("The current source policy changed during admission.")
                if snapshot is None:
                    return {"schema_version": 1, "canonical_authority": {"kind": "legacy-git", "repo": "workspace-governance", "revision": policy["revision"]},
                        "record_id": f"repo:{body['owner_repo']}"}
                return {"schema_version": 1, "canonical_authority": snapshot.source_authority["canonical_authority"],
                    "source_authority": snapshot.source_authority}
        except ProviderError:
            raise
        except (instance_source.InstanceSourceError, record_authority.RecordAuthorityError, artifact_recovery.RecoveryDeferred, OSError, ValueError, TypeError):
            raise ProviderError(503, "platform_source_authority_unavailable", "Current source admission is unavailable; no alternate authority was selected.") from None

    def source_checkout(self, body: Any) -> dict[str, Any]:
        if self.policy.get("instance_records", {}).get("enabled") is not True:
            raise ProviderError(503, "platform_private_checkout_disabled", "Private checkout is not enabled in the accepted composition.")
        require_security_activation(self.policy, self.source_version)
        if not activation_is_current(self.policy, self.source_version):
            raise ProviderError(503, "platform_private_checkout_inactive", "Current accepted source is required for private checkout.")
        try:
            value = private_checkout.validate_input(body)
        except private_source.PrivateSourceError as exc:
            raise ProviderError(400, "platform_private_checkout_input_invalid", str(exc)) from None
        root = Path(self.policy["runtime_state_root"])
        reviewed = self.policy.get("security", {}).get("reviewed_revisions", {}).get("workspace-governance")
        if not isinstance(reviewed, str) or not re.fullmatch(r"[0-9a-f]{40}", reviewed):
            raise ProviderError(503, "platform_private_checkout_unconfigured", "The accepted source policy binding is required.")
        try:
            with artifact_recovery.owner_guard(root, exclusive=False):
                if artifact_recovery.blocked(root):
                    raise ProviderError(503, "platform_private_checkout_recovery_required", "Restore the accepted runtime before private checkout.")
                def current():
                    return instance_source_connection(self.policy, root / "record-authority", reviewed).read(value["owner_repo"], value["operation"])
                args = argparse.Namespace(contract=REPO_ROOT / "security/agent-source-identity.yaml", sandbox=False, vault_command="vault", private_key_file=None)
                return private_checkout.checkout(value, workspace_root=Path(self.policy["workspace_root"]), private_root=root / "private",
                    snapshot_reader=current, args=args)
        except ProviderError:
            raise
        except (private_source.PrivateSourceError, instance_source.InstanceSourceError, record_authority.RecordAuthorityError,
                artifact_recovery.RecoveryDeferred, OSError, ValueError, TypeError):
            raise ProviderError(503, "platform_private_checkout_unavailable", "Authenticated checkout could not complete; preserve its source and retry the original request.") from None

    def inspect_owner_controls(self, body: Any) -> dict[str, Any]:
        if self.policy.get("instance_records", {}).get("enabled") is not True:
            raise ProviderError(503, "platform_private_source_disabled", "Private source inspection is not enabled in the accepted composition.")
        require_security_activation(self.policy, self.source_version)
        if not activation_is_current(self.policy, self.source_version):
            raise ProviderError(503, "platform_private_source_inactive", "The current reviewed runtime is required for private source inspection.")
        try:
            value = private_source.validate_input(body)
        except private_source.PrivateSourceError as exc:
            raise ProviderError(400, "platform_private_source_input_invalid", str(exc)) from None
        root = Path(self.policy["runtime_state_root"])
        try:
            with artifact_recovery.owner_guard(root, exclusive=False):
                if artifact_recovery.blocked(root):
                    raise ProviderError(503, "platform_private_source_recovery_required", "Restore the accepted runtime before source inspection.")
                reviewed = self.policy.get("security", {}).get("reviewed_revisions", {}).get("workspace-governance")
                if not isinstance(reviewed, str) or not re.fullmatch(r"[0-9a-f]{40}", reviewed):
                    raise ProviderError(503, "platform_private_source_authority_unconfigured", "The accepted source policy binding is required.")
                def current():
                    return instance_source_connection(self.policy, root / "record-authority", reviewed).read(value["owner_repo"], value["operation"])
                args = argparse.Namespace(contract=REPO_ROOT / "security/agent-source-identity.yaml", sandbox=False,
                    vault_command="vault", private_key_file=None)
                # The private file bytes bypass generic command/event journals.
                return private_source.inspect_owner_controls(value, snapshot_reader=current, args=args,
                    legacy_reader=lambda: record_authority.read_legacy_source_binding(
                        root / "record-authority", reviewed, value["owner_repo"], value["operation"]))
        except ProviderError:
            raise
        except RepositoryReadConnectionError:
            raise ProviderError(403, "github_source_connection_required", "Verify the GitHub Source App connection for this repository.") from None
        except ProviderHttpError as exc:
            if exc.retry_at:
                raise ProviderError(429, "github_read_throttled", "GitHub temporarily limited repository reads.", retry_at=exc.retry_at) from None
            raise ProviderError(503, "platform_private_source_unavailable", "The protected source inspection could not be completed.") from None
        except (private_source.PrivateSourceError, instance_source.InstanceSourceError, record_authority.RecordAuthorityError,
                artifact_recovery.RecoveryDeferred, OSError, ValueError, TypeError):
            raise ProviderError(503, "platform_private_source_unavailable", "The current protected source inspection could not be completed; no contents were returned.") from None

    def inspect_prototype_import(self, body: Any) -> dict[str, Any]:
        require_security_activation(self.policy, self.source_version)
        if not activation_is_current(self.policy, self.source_version):
            raise ProviderError(503, "platform_prototype_import_inactive", "Current accepted source inspection is required.")
        root = Path(self.policy["runtime_state_root"])
        reviewed = self.policy.get("security", {}).get("reviewed_revisions", {}).get("workspace-governance")
        if not isinstance(reviewed, str) or not re.fullmatch(r"[0-9a-f]{40}", reviewed):
            raise ProviderError(503, "platform_prototype_import_unavailable", "The accepted source policy binding is required.")
        cache = root / "record-authority"

        def current(owner):
            if self.policy.get("instance_records", {}).get("enabled") is True:
                proof = instance_source_connection(self.policy, cache, reviewed).read(owner, "ordinary-source")
                if proof is not None:
                    return proof.source_authority
            return record_authority.read_legacy_source_binding(cache, reviewed, owner, "ordinary-source")

        args = argparse.Namespace(contract=REPO_ROOT / "security/agent-source-identity.yaml",
            sandbox=False, vault_command="vault", private_key_file=None)
        try:
            with artifact_recovery.owner_guard(root, exclusive=False):
                if artifact_recovery.blocked(root):
                    raise ProviderError(503, "platform_prototype_import_unavailable", "Restore the accepted runtime before source inspection.")
                return private_source.inspect_prototype_import(body, authority_reader=current, args=args)
        except RepositoryReadConnectionError:
            raise ProviderError(403, "github_source_connection_required", "Verify the GitHub Source App connection for this repository.") from None
        except ProviderHttpError as exc:
            if exc.retry_at:
                raise ProviderError(429, "github_read_throttled", "GitHub temporarily limited repository reads.", retry_at=exc.retry_at) from None
            raise ProviderError(503, "platform_prototype_import_unavailable", "The accepted source inspection could not be completed.") from None
        except (private_source.PrivateSourceError, instance_source.InstanceSourceError, record_authority.RecordAuthorityError,
                artifact_recovery.RecoveryDeferred, OSError, ValueError, TypeError):
            raise ProviderError(503, "platform_prototype_import_unavailable", "The accepted Prototype source could not be verified.") from None

    def submit(self, body: Any) -> tuple[int, dict[str, Any]]:
        raw = body.get("command") if isinstance(body, dict) else None
        if isinstance(raw, dict) and raw.get("action") in {spec["action"] for spec in release_dispatch.SPECS.values()}:
            return self.submit_release(raw)
        command = validate_command(body.get("command") if isinstance(body, dict) else None, self.policy, self.source_version)
        with self.store.lock(command["command_id"]):
            current = self.store.read(command["command_id"])
            if current is not None:
                if current["command_digest"] != canonical_digest(command):
                    raise ProviderError(409, "platform_provider_command_conflict", "Command identity is already bound to another intent.")
                return 200, projection(current)
            record = new_record(command, self.source_version)
            reason = artifact_recovery.blocked(Path(self.policy['runtime_state_root']))
            if reason and command['action'] not in {'dev-integration.status', 'dev-integration.access', 'agent-source.revoke'}:
                raise ProviderError(409, 'platform_artifact_recovery_required', reason)
            self.store.write(record)
            spawn_worker(self.store, record, self.policy_path)
            return 202, projection(record)

    def submit_release(self, command: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        try:
            release_dispatch.validate_original(command, self.policy)
        except release_dispatch.ReleaseError as exc:
            raise ProviderError(exc.status, exc.code, str(exc)) from None
        with self.store.lock(command["command_id"]):
            current = self.store.read(command["command_id"])
            if current is not None:
                if current["command_digest"] != canonical_digest(command):
                    raise ProviderError(409, "platform_provider_command_conflict", "Command identity is already bound to another intent.")
                # Replay is original-record recovery, independent of today's catalog.
                return 200, projection(current)
            try:
                if not activation_is_current(self.policy, self.source_version) or artifact_recovery.blocked(Path(self.policy["runtime_state_root"])):
                    raise release_dispatch.ReleaseError(409, "release_runtime_unavailable", "The reviewed Console runtime must be active before requesting a release.")
                prepared = self.release_dispatcher.prepare(command)
            except (release_dispatch.ReleaseError, dev_integration_profiles.ProfileReadError) as exc:
                status = exc.status if isinstance(exc, release_dispatch.ReleaseError) else 409
                code = exc.code if isinstance(exc, release_dispatch.ReleaseError) else "release_source_unavailable"
                if status not in {400, 403, 409}:
                    raise ProviderError(status, code, str(exc)) from None
                # A valid original intent rejected before dispatch still gets a
                # durable no-effect receipt. OOS recovery must not get a 404 and
                # leave that accepted original permanently indeterminate.
                record = new_record(command, command["subject"]["expected_source_version"])
                record.update(release=release_dispatch.rejected(command), cancel_available=False,
                    failure={"code":code,"owner":"platform-engineering","detail":str(exc)})
                record["receipt"] = terminal_receipt(record, "failed", "none")
                event(record,"failed","The owner rejected the original intent before dispatch; no release effect was performed.")
                self.store.write(record)
                return 202, projection(record)
            record = new_record(command, command["subject"]["expected_source_version"])
            record.update(release=prepared, cancel_available=False)
            self.store.write(record)
            self.reconcile_release(record)
            return 202, projection(record)

    def reconcile_release(self, record: dict[str, Any]) -> None:
        if record["state"] in TERMINAL_STATES:
            return
        try:
            if record["release"]["phase"] == "prepared":
                if not activation_is_current(self.policy, self.source_version):
                    raise release_dispatch.ReleaseError(503, "release_runtime_unavailable", "Restore the reviewed Console runtime to continue the original prepared request.")
                self.release_dispatcher.dispatch(record, event, terminal_receipt)
            else:
                self.release_dispatcher.reconcile(record, event, terminal_receipt)
        except (release_dispatch.ReleaseError, release_dispatch.IdentityError, OSError, ValueError, KeyError) as exc:
            if isinstance(exc, release_dispatch.ReleaseError) and exc.status in {400, 403, 409} and record["release"]["phase"] == "prepared":
                record.update(retryable=False, cancel_available=False, blocker=None,
                    failure={"code": exc.code, "owner": "platform-engineering", "detail": str(exc)})
                record["release"]["phase"] = "failed"
                record["receipt"] = terminal_receipt(record, "failed", "none")
                event(record, "failed", "The owner rejected the prepared request before any dispatch; refresh and review the current source.")
                self.store.write(record)
                return
            # Never discard the write-ahead marker or turn an unknown outcome into
            # an invitation to redispatch. The exact GET remains recoverable.
            record.update(retryable=False, cancel_available=False, blocker={
                "code": "release-owner-readback-required", "owner": "platform-engineering",
                "reason": "Original release progress is unavailable. Inspect its owner workflow and refresh this original request; do not submit a replacement.",
                "supported_dispositions": ["remove", "defer"], "next_action": "reconcile-original-release",
            })
            event(record, "blocked", "Original owner release readback is unavailable; the retained request will not be duplicated.")
            self.store.write(record)

    def read(self, command_id: str) -> dict[str, Any]:
        with self.store.lock(command_id):
            record = self.store.read(command_id)
            if record is None:
                raise ProviderError(404, "platform_provider_operation_not_found", "Platform operation was not found.")
            if record.get("release"):
                self.reconcile_release(record)
            elif reconcile_worker(record):
                self.store.write(record)
            return projection(record)

    def control(self, operation_id_value: str, body: Any) -> dict[str, Any]:
        control = body.get("control") if isinstance(body, dict) else None
        expected = {
            "schema_version", "control_id", "idempotency_key", "action",
            "operator_id", "reason", "requested_at",
        }
        if not isinstance(control, dict) or set(control) != expected or control.get("schema_version") != 1:
            raise ProviderError(400, "platform_provider_control_invalid", "Platform control is invalid.")
        if control.get("action") not in {"retry", "cancel"}:
            raise ProviderError(400, "platform_provider_control_invalid", "Platform control action is invalid.")
        provider = self.policy["platform_operation_provider"]
        if (
            not IDENTIFIER.fullmatch(str(control.get("control_id", "")))
            or not IDENTIFIER.fullmatch(str(control.get("idempotency_key", "")))
            or control.get("operator_id") != provider["operator_id"]
            or not isinstance(control.get("reason"), str)
            or not control["reason"].strip()
            or len(control["reason"]) > 1024
        ):
            raise ProviderError(403, "platform_provider_control_invalid", "Platform control binding is invalid.")
        try:
            datetime.fromisoformat(str(control["requested_at"]).replace("Z", "+00:00"))
        except ValueError:
            raise ProviderError(400, "platform_provider_control_invalid", "Platform control time is invalid.") from None
        command_id = self._command_for_operation(operation_id_value)
        with self.store.lock(command_id):
            record = self.store.read(command_id)
            assert record is not None
            if record.get("release"):
                if control["action"] != "cancel":
                    raise ProviderError(409, "release_retry_forbidden", "Refresh the original release; automatic redispatch is unavailable.")
                try:
                    self.release_dispatcher.cancel(record, control, event, terminal_receipt)
                except release_dispatch.ReleaseError as exc:
                    raise ProviderError(exc.status, exc.code, str(exc)) from None
                except (release_dispatch.IdentityError, OSError, ValueError):
                    self.reconcile_release(record)
                return projection(record)
            if reconcile_worker(record):
                self.store.write(record)
            controls = record.setdefault("controls", {})
            key = str(control.get("idempotency_key", ""))
            digest = canonical_digest(control)
            if not IDENTIFIER.fullmatch(key):
                raise ProviderError(400, "platform_provider_control_invalid", "Control idempotency key is invalid.")
            if key in controls:
                if controls[key] != digest:
                    raise ProviderError(409, "platform_provider_control_conflict", "Control identity is already bound to another intent.")
                return projection(record)
            controls[key] = digest
            if control["action"] == "retry":
                if record["state"] not in {"failed", "blocked"} or not record["retryable"]:
                    raise ProviderError(409, "platform_provider_retry_unavailable", "Retry is unavailable for this operation.")
                record.update({
                    "attempt": record["attempt"] + 1,
                    "retryable": False,
                    "cancel_available": record["command"]["action"] not in source_credentials.ACTION_SET,
                    "failure": None,
                    "blocker": None,
                    "receipt": None,
                    "worker": None,
                })
                event(record, "queued", "Platform accepted the exact retry control.")
                self.store.write(record)
                spawn_worker(self.store, record, self.policy_path)
                return projection(record)
            if record["state"] not in {"queued", "running"} or not record["cancel_available"]:
                raise ProviderError(409, "platform_provider_cancel_unavailable", "Cancellation is unavailable for this operation.")
            worker = record.get("worker") or {}
            pid = worker.get("pid")
            if worker_is_current(worker) and isinstance(pid, int):
                try:
                    os.killpg(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                raise ProviderError(409, "platform_provider_cancel_identity_lost", "Cancellation requires the exact current worker identity.")
            record["cancel_available"] = False
            record["retryable"] = False
            record["receipt"] = terminal_receipt(record, "cancelled", "partial")
            event(record, "cancelled", "Platform cancelled the owner operation; retained effects require inspection.")
            self.store.write(record)
            return projection(record)

    def _command_for_operation(self, operation_id_value: str) -> str:
        for path in self.store.operations.glob("*.json"):
            value = json.loads(path.read_text(encoding="utf-8"))
            if value.get("operation_id") == operation_id_value:
                return value["command"]["command_id"]
        raise ProviderError(404, "platform_provider_operation_not_found", "Platform operation was not found.")


def activation_is_current(policy: dict[str, Any], source_version: str) -> bool:
    path = Path(policy["runtime_state_root"]) / "active.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    policy_delta=model_profiles.admitted_policy_source(policy,REPO_ROOT)
    expected = {
        "schema_version": 1,
        "platform_revision": policy['security']['platform_revision'] if policy_delta else source_version,
        "platform_tree": policy['security']['platform_tree'] if policy_delta else git_tree(),
        "security_decision_digest": policy["security"]["decision_digest"],
        "security_decision_uri": policy["security"]["decision_uri"],
    }
    if not isinstance(value, dict) or set(value) != {*expected, "activated_at"}:
        return False
    try:
        datetime.fromisoformat(str(value["activated_at"]).replace("Z", "+00:00"))
    except ValueError:
        return False
    return all(value.get(key) == expected_value for key, expected_value in expected.items())


def handler_for(service: ProviderService, caller_id: str, caller_secret: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "platform-operation-provider/1"

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def authenticated(self) -> bool:
            observed_id = self.headers.get("x-platform-caller-id", "")
            observed_secret = self.headers.get("x-platform-caller-secret", "")
            return hmac.compare_digest(observed_id, caller_id) and hmac.compare_digest(observed_secret, caller_secret)

        def body(self, *, max_bytes: int = 524288, strict: bool = False) -> Any:
            try:
                length = int(self.headers.get("content-length", "0"))
            except ValueError:
                raise ProviderError(400, "platform_provider_request_invalid", "Request length is invalid.") from None
            if length < 0 or length > max_bytes:
                raise ProviderError(413, "platform_provider_request_too_large", "Request is too large.")
            try:
                return json.loads(self.rfile.read(length), **({"object_pairs_hook": instance_source.strict_object, "parse_constant": instance_source.invalid_constant} if strict else {}))
            except (ValueError, UnicodeError):
                raise ProviderError(400, "platform_provider_request_invalid", "Request body is invalid JSON.") from None

        def respond(self, status: int, value: dict[str, Any]) -> None:
            encoded = canonical_bytes(value)
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(encoded)))
            self.send_header("cache-control", "no-store")
            self.end_headers()
            self.wfile.write(encoded)

        def dispatch(self) -> None:
            try:
                if not self.authenticated():
                    raise ProviderError(403, "platform_provider_forbidden", "Platform provider caller is not admitted.")
                path = urlparse(self.path).path
                if self.command == "POST" and path in PROJECT_RUNTIME_PATHS:
                    if urlparse(self.path).query or service.project_runtime is None or not activation_is_current(service.policy, service.source_version):
                        raise ProviderError(409, "platform_project_runtime_not_admitted", "The reviewed project runtime is not active.")
                    action = PROJECT_RUNTIME_PATHS[path]
                    body = self.body(max_bytes=PROJECT_RUNTIME_INPUT_BYTES, strict=True)
                    try:
                        with artifact_recovery.owner_guard(Path(service.policy["runtime_state_root"]), exclusive=False):
                            recovery = artifact_recovery.blocked(Path(service.policy["runtime_state_root"]))
                            if recovery and action != "read":
                                raise ProviderError(409, "platform_artifact_recovery_required", recovery)
                            result = getattr(service.project_runtime, action)(body)
                    except artifact_recovery.RecoveryDeferred:
                        raise ProviderError(503, "platform_project_runtime_recovery_busy", "Runtime recovery is in progress. Read the original project operation after recovery.") from None
                    except ValueError as error:
                        message = str(error) if isinstance(error, (ProjectRuntimeError, ProjectSetupError)) else "The supplied project scope is not currently admitted."
                        raise ProviderError(409, "platform_project_runtime_blocked", message) from None
                    self.respond(202 if action in {"submit", "control"} else 200, result)
                    return
                if self.command == 'POST' and path in {'/v1/console-operations/model-profiles/prepare','/v1/console-operations/model-profiles/inspect','/v1/console-operations/model-profiles/control'}:
                    if urlparse(self.path).query or not activation_is_current(service.policy,service.source_version):
                        raise ProviderError(409,'platform_profile_lifecycle_not_active','The exact accepted Platform provider is not active.')
                    body=self.body(max_bytes=32768,strict=True)
                    flow=model_profiles.ProfileOperations(service.policy,service.store)
                    try:
                        flow.require()
                        if path.endswith('/prepare'):
                            value=model_profiles.prepare(flow.repo,body,workspace=flow.workspace)
                        elif path.endswith('/inspect'):
                            if not isinstance(body,dict) or set(body)!={'request_id'}:raise model_profiles.ProfileError('Select the original request.')
                            value=flow.inspect(body['request_id'])
                        else:
                            with artifact_recovery.owner_guard(service.store.root.parent,exclusive=False):
                                value=flow.control(body)
                    except artifact_recovery.RecoveryDeferred:
                        raise ProviderError(503,'platform_profile_recovery_busy','Runtime recovery is in progress. The original policy operation is preserved; retry after recovery.') from None
                    except model_profiles.ProfileError as exc:
                        raise ProviderError(409,'platform_profile_lifecycle_blocked',str(exc)) from None
                    self.respond(200,value);return
                if self.command == "GET" and path == "/v1/console-operations/catalog":
                    self.respond(200, service.catalog())
                    return
                if self.command == "GET" and path == "/v1/console-operations/dev-integration/profiles":
                    from urllib.parse import parse_qs
                    query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
                    if any(len(values) != 1 for values in query.values()):
                        raise ProviderError(400, "platform_profile_query_invalid", "Profile filters must be singular.")
                    self.respond(200, service.profiles({key: values[0] for key, values in query.items()}))
                    return
                if self.command == "GET" and path == "/v1/console-operations/governed-products":
                    from urllib.parse import parse_qs
                    query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
                    if any(len(values) != 1 for values in query.values()):
                        raise ProviderError(400, "platform_product_query_invalid", "Product filters must be singular.")
                    self.respond(200, service.products({key: values[0] for key, values in query.items()}))
                    return
                prefix = "/v1/console-operations/by-command/"
                if self.command == "GET" and path.startswith(prefix):
                    self.respond(200, service.read(unquote(path.removeprefix(prefix))))
                    return
                if self.command == "POST" and path == "/v1/console-operations/commands":
                    status, value = service.submit(self.body())
                    self.respond(status, value)
                    return
                if self.command == "POST" and path == "/v1/console-operations/prototype-closure-dispositions":
                    self.respond(200, service.closure_disposition(self.body()))
                    return
                if self.command == "POST" and path == "/v1/console-operations/source-authority/inspect":
                    if urlparse(self.path).query:
                        raise ProviderError(400, "platform_source_authority_input_invalid", "Source admission does not accept query selectors.")
                    self.respond(200, service.inspect_source_authority(self.body(max_bytes=16384, strict=True)))
                    return
                if self.command == "POST" and path == "/v1/console-operations/source-checkout":
                    if urlparse(self.path).query:
                        raise ProviderError(400, "platform_private_checkout_input_invalid", "Checkout does not accept query selectors.")
                    self.respond(200, service.source_checkout(self.body(max_bytes=16384, strict=True)))
                    return
                if self.command == "POST" and path == "/v1/console-operations/source-controls/inspect":
                    if urlparse(self.path).query:
                        raise ProviderError(400, "platform_private_source_input_invalid", "Source inspection does not accept query selectors.")
                    self.respond(200, service.inspect_owner_controls(self.body(max_bytes=16384, strict=True)))
                    return
                if self.command == "POST" and path == "/v1/console-operations/prototype-import/inspect":
                    if urlparse(self.path).query:
                        raise ProviderError(400, "platform_prototype_import_input_invalid", "Source inspection does not accept query selectors.")
                    self.respond(200, service.inspect_prototype_import(self.body(max_bytes=16384, strict=True)))
                    return
                control = re.fullmatch(r"/v1/console-operations/([^/]+)/controls", path)
                if self.command == "POST" and control:
                    self.respond(200, service.control(unquote(control.group(1)), self.body()))
                    return
                raise ProviderError(404, "platform_provider_route_not_found", "Platform provider route was not found.")
            except ProviderError as exc:
                payload = {"code": exc.code, "message": str(exc)}
                if exc.retry_at is not None:
                    payload["retry_at"] = exc.retry_at
                self.respond(exc.status, payload)
            except Exception:
                self.respond(500, {"code": "platform_provider_internal_error", "message": "Platform provider failed safely."})

        do_GET = dispatch
        do_POST = dispatch

    return Handler


def serve(policy_path: Path, state_root: Path, listen_host: str, listen_port: int) -> int:
    policy = load_policy(policy_path)
    source_version = git_head()
    require_security_activation(policy, source_version)
    secret = os.environ.get("PLATFORM_OPERATION_PROVIDER_CALLER_SECRET", "")
    caller_id = policy["platform_operation_provider"]["caller_id"]
    if len(secret) < 32:
        raise ProviderError(503, "platform_provider_credential_missing", "Platform provider credential is unavailable.")
    service = ProviderService(policy, policy_path, OperationStore(state_root), source_version)
    server = ThreadingHTTPServer((listen_host, listen_port), handler_for(service, caller_id, secret))
    server.serve_forever()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    parser.add_argument("--state-root", type=Path, required=True)
    subparsers = parser.add_subparsers(dest="action", required=True)
    server = subparsers.add_parser("serve")
    server.add_argument("--listen-host", required=True)
    server.add_argument("--listen-port", type=int, required=True)
    worker = subparsers.add_parser("worker")
    worker.add_argument("command_id")
    args = parser.parse_args()
    try:
        policy = load_policy(args.policy)
        if args.action == "worker":
            return execute_worker(OperationStore(args.state_root), policy, args.command_id)
        return serve(args.policy, args.state_root, args.listen_host, args.listen_port)
    except ProviderError as exc:
        print(f"Platform provider failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
