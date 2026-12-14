from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
from typing import Any

import yaml


SUPPORTED_ACTIONS = {"up", "status", "down"}
ENVIRONMENT_VARIABLE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
SERVICE_NAME_PATTERN = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*$"
)
OPERATOR_TEMPLATE_TOKEN = "{operator}"
OPERATOR_TEMPLATE_LITERAL_PATTERN = re.compile(r"^[a-z0-9-]*$")
OPERATOR_TEMPLATE_RESULT_PATTERN = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$"
)


class CompositionError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _validate_projection_target(
    *,
    composition_id: str,
    profile_id: Any,
    variable: Any,
    participants: Mapping[str, Any],
    projected_targets: set[tuple[str, str]],
    label: str,
) -> None:
    if (
        not isinstance(profile_id, str)
        or profile_id not in participants
        or not isinstance(variable, str)
        or not ENVIRONMENT_VARIABLE_PATTERN.fullmatch(variable)
    ):
        raise CompositionError(
            "composition-projection-invalid",
            f"{label} has invalid or repeated projection {profile_id!r}:{variable!r} "
            f"in composition {composition_id!r}",
        )
    target = (profile_id, variable)
    if target in projected_targets:
        raise CompositionError(
            "composition-projection-invalid",
            f"{label} has invalid or repeated projection {profile_id!r}:{variable!r} "
            f"in composition {composition_id!r}",
        )
    projected_targets.add(target)


def _validate_service_projection(
    projection: Mapping[str, Any],
    *,
    composition_id: str,
    label: str,
) -> None:
    address_format = projection.get("address_format", "url")
    service_name = projection.get("service_name")
    service_port = projection.get("service_port")
    if address_format not in {"url", "host-port"}:
        raise CompositionError(
            "composition-endpoint-format-invalid",
            f"{label} in composition {composition_id!r} uses unsupported address format "
            f"{address_format!r}",
        )
    if (
        not isinstance(service_name, str)
        or not SERVICE_NAME_PATTERN.fullmatch(service_name)
        or not isinstance(service_port, int)
        or isinstance(service_port, bool)
        or not 1 <= service_port <= 65535
    ):
        raise CompositionError(
            "composition-service-endpoint-invalid",
            f"{label} in composition {composition_id!r} has an invalid service endpoint",
        )
    scheme = projection.get("scheme")
    if address_format == "url" and scheme not in {"http", "https"}:
        raise CompositionError(
            "composition-endpoint-format-invalid",
            f"{label} in composition {composition_id!r} requires an HTTP or HTTPS scheme",
        )
    if address_format == "host-port" and scheme is not None:
        raise CompositionError(
            "composition-endpoint-format-invalid",
            f"{label} in composition {composition_id!r} must not declare a scheme for "
            "host-port projection",
        )


def _render_service_projection(
    projection: Mapping[str, Any],
    *,
    namespace: str,
) -> str:
    host = f"{projection['service_name']}.{namespace}.svc.cluster.local"
    if projection.get("address_format", "url") == "host-port":
        return f"{host}:{projection['service_port']}"
    return f"{projection['scheme']}://{host}:{projection['service_port']}"


def _validate_operator_template(
    source: Mapping[str, Any],
    *,
    composition_id: str,
    label: str,
) -> None:
    template = source.get("template")
    if set(source) != {"kind", "template"} or not isinstance(template, str):
        raise CompositionError(
            "composition-profile-binding-invalid",
            f"{label} in composition {composition_id!r} has an invalid operator template",
        )
    if template.count(OPERATOR_TEMPLATE_TOKEN) != 1:
        raise CompositionError(
            "composition-profile-binding-invalid",
            f"{label} in composition {composition_id!r} must contain exactly one "
            f"{OPERATOR_TEMPLATE_TOKEN} token",
        )
    literal = template.replace(OPERATOR_TEMPLATE_TOKEN, "")
    if not OPERATOR_TEMPLATE_LITERAL_PATTERN.fullmatch(literal):
        raise CompositionError(
            "composition-profile-binding-invalid",
            f"{label} in composition {composition_id!r} contains unsupported template syntax",
        )


def _render_operator_template(source: Mapping[str, Any], *, operator: str) -> str:
    rendered = source["template"].replace(OPERATOR_TEMPLATE_TOKEN, _slugify(operator))
    if not OPERATOR_TEMPLATE_RESULT_PATTERN.fullmatch(rendered):
        raise CompositionError(
            "composition-profile-binding-invalid",
            "operator template rendered an invalid bounded identifier",
        )
    return rendered


def _now_utc() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _slugify(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9-]+", "-", value.lower())
    normalized = re.sub(r"-{2,}", "-", normalized).strip("-")
    return normalized or "composition"


def _private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or not path.is_dir():
        raise CompositionError(
            "composition-state-invalid",
            f"composition state path is not a private directory: {path}",
        )
    path.chmod(0o700)


def _validate_private_directory(path: Path) -> None:
    try:
        path_stat = path.lstat()
    except FileNotFoundError as exc:
        raise CompositionError(
            "composition-state-invalid",
            f"composition state directory is missing: {path}",
        ) from exc
    if (
        path.is_symlink()
        or not stat.S_ISDIR(path_stat.st_mode)
        or stat.S_IMODE(path_stat.st_mode) != 0o700
        or path_stat.st_uid != os.getuid()
    ):
        raise CompositionError(
            "composition-state-invalid",
            f"composition state path is not an operator-private directory: {path}",
        )


def _write_private_yaml(path: Path, payload: dict[str, Any]) -> None:
    _private_directory(path.parent)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
    )
    temporary_path = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            yaml.safe_dump(payload, stream, sort_keys=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        path.chmod(0o600)
    finally:
        temporary_path.unlink(missing_ok=True)


def _load_private_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    if path.is_symlink() or not path.is_file():
        raise CompositionError(
            "composition-state-invalid",
            f"composition state is not a regular file: {path}",
        )
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(payload, dict):
        raise CompositionError(
            "composition-state-invalid",
            f"composition state is not a mapping: {path}",
        )
    return payload


@contextmanager
def _composition_state_lock(state_root: Path):
    """Serialize metadata updates, without holding a lock during profile calls."""
    _private_directory(state_root)
    try:
        descriptor = os.open(state_root / "state.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise CompositionError("composition-state-invalid", "composition metadata lock is unavailable") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise CompositionError("composition-state-invalid", "composition metadata lock is not operator-private")
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _owned_composition_state(path: Path, composition_id: str, operator: str) -> dict[str, Any]:
    state = _load_private_yaml(path)
    if state and (state.get("composition_id") != composition_id or state.get("operator") != operator):
        raise CompositionError(
            "composition-state-owner-mismatch",
            "composition state is owned by a different composition or operator",
        )
    return state


def composition_state_root(
    workspace_root: Path,
    composition_id: str,
    operator: str,
) -> Path:
    return (
        workspace_root
        / ".dev-integration"
        / "compositions"
        / _slugify(composition_id)
        / _slugify(operator)
    )


def resolve_runtime_composition(
    registry: Mapping[str, Any],
    composition_id: str,
) -> tuple[dict[str, Any], list[str]]:
    compositions = registry.get("runtime_compositions") or {}
    composition = compositions.get(composition_id)
    if not isinstance(composition, dict):
        raise CompositionError(
            "composition-unknown",
            f"unknown dev-integration runtime composition {composition_id!r}",
        )

    profiles = registry.get("profiles") or {}
    participants = composition.get("profiles") or {}
    root_profile_id = composition.get("root_profile_id")
    owner_repo = composition.get("owner_repo")
    if owner_repo != "platform-engineering":
        raise CompositionError(
            "composition-owner-invalid",
            f"composition {composition_id!r} is not owned by platform-engineering",
        )
    if not isinstance(participants, dict) or root_profile_id not in participants:
        raise CompositionError(
            "composition-contract-invalid",
            f"composition {composition_id!r} has no declared root profile",
        )

    graph = {profile_id: set() for profile_id in participants}
    projected_targets: set[tuple[str, str]] = set()
    for profile_id, requirement in participants.items():
        profile = profiles.get(profile_id)
        if not isinstance(profile, dict):
            raise CompositionError(
                "composition-profile-missing",
                f"composition profile {profile_id!r} is not registered",
            )
        required_lifecycle = requirement.get("required_lifecycle")
        if profile.get("lifecycle") != required_lifecycle:
            raise CompositionError(
                "composition-profile-inactive",
                f"composition profile {profile_id!r} requires lifecycle "
                f"{required_lifecycle!r}, got {profile.get('lifecycle')!r}",
            )
        if profile.get("runtime_owner") != owner_repo:
            raise CompositionError(
                "composition-runtime-owner-mismatch",
                f"composition profile {profile_id!r} is not controlled by {owner_repo!r}",
            )

    for dependency in composition.get("dependencies") or []:
        consumer = dependency.get("consumer_profile_id")
        provider = dependency.get("provider_profile_id")
        if consumer not in graph or provider not in graph or consumer == provider:
            raise CompositionError(
                "composition-dependency-invalid",
                f"composition {composition_id!r} has invalid dependency "
                f"{consumer!r} -> {provider!r}",
            )
        graph[consumer].add(provider)
        for projection in dependency.get("endpoint_projections") or []:
            variable = projection.get("environment_variable")
            _validate_projection_target(
                composition_id=composition_id,
                profile_id=consumer,
                variable=variable,
                participants=participants,
                projected_targets=projected_targets,
                label="dependency endpoint",
            )
            _validate_service_projection(
                projection,
                composition_id=composition_id,
                label=f"dependency endpoint {consumer!r}:{variable!r}",
            )

    for binding_id, binding in (composition.get("caller_bindings") or {}).items():
        consumer = binding.get("consumer_profile_id")
        provider = binding.get("provider_profile_id")
        caller_id = binding.get("caller_id")
        if (
            binding.get("owner_repo") != owner_repo
            or not isinstance(consumer, str)
            or not isinstance(provider, str)
            or consumer not in participants
            or provider not in participants
            or consumer == provider
            or not isinstance(caller_id, str)
            or not caller_id.strip()
        ):
            raise CompositionError(
                "composition-caller-binding-invalid",
                f"caller binding {binding_id!r} has an invalid owner, profile, or caller",
            )
        if provider not in graph[consumer]:
            raise CompositionError(
                "composition-caller-binding-invalid",
                f"caller binding {binding_id!r} does not match a declared dependency edge",
            )
        for profile_id, variable_key in (
            (consumer, "consumer_environment_variable"),
            (provider, "provider_environment_variable"),
        ):
            _validate_projection_target(
                composition_id=composition_id,
                profile_id=profile_id,
                variable=binding.get(variable_key),
                participants=participants,
                projected_targets=projected_targets,
                label=f"caller binding {binding_id!r}",
            )

    for binding_id, binding in (composition.get("credential_bindings") or {}).items():
        if (
            binding.get("owner_repo") != owner_repo
            or binding.get("value_source") != "runtime-generated"
            or binding.get("retention") != "composition-lifetime"
        ):
            raise CompositionError(
                "composition-credential-contract-invalid",
                f"credential binding {binding_id!r} has unsupported custody semantics",
            )
        for projection in binding.get("projections") or []:
            profile_id = projection.get("profile_id")
            variable = projection.get("environment_variable")
            _validate_projection_target(
                composition_id=composition_id,
                profile_id=profile_id,
                variable=variable,
                participants=participants,
                projected_targets=projected_targets,
                label=f"credential binding {binding_id!r}",
            )

    for binding_id, binding in (composition.get("profile_bindings") or {}).items():
        profile_id = binding.get("profile_id")
        variable = binding.get("environment_variable")
        if binding.get("owner_repo") != owner_repo:
            raise CompositionError(
                "composition-profile-binding-invalid",
                f"profile binding {binding_id!r} is not owned by {owner_repo!r}",
            )
        _validate_projection_target(
            composition_id=composition_id,
            profile_id=profile_id,
            variable=variable,
            participants=participants,
            projected_targets=projected_targets,
            label=f"profile binding {binding_id!r}",
        )
        source = binding.get("source")
        if not isinstance(source, dict):
            raise CompositionError(
                "composition-profile-binding-invalid",
                f"profile binding {binding_id!r} has no supported source",
            )
        if source.get("kind") == "literal":
            value = source.get("value")
            if not isinstance(value, str) or not value:
                raise CompositionError(
                    "composition-profile-binding-invalid",
                    f"profile binding {binding_id!r} has an invalid literal value",
                )
        elif source.get("kind") == "profile-service":
            _validate_service_projection(
                source,
                composition_id=composition_id,
                label=f"profile binding {binding_id!r}",
            )
        elif source.get("kind") == "operator-template":
            _validate_operator_template(
                source,
                composition_id=composition_id,
                label=f"profile binding {binding_id!r}",
            )
        elif source.get("kind") == "profile-namespace":
            source_profile_id = source.get("source_profile_id")
            if (
                set(source) != {"kind", "source_profile_id"}
                or not isinstance(source_profile_id, str)
                or source_profile_id not in participants
            ):
                raise CompositionError(
                    "composition-profile-binding-invalid",
                    f"profile binding {binding_id!r} has an invalid namespace source",
                )
        else:
            raise CompositionError(
                "composition-profile-binding-invalid",
                f"profile binding {binding_id!r} uses an unsupported source kind",
            )

    # The complete runtime adds a Temporal worker to the control fabric only
    # in its admitted durable composition. No new endpoint or caller grant.
    if (os.environ.get("DEVINT_WGCF_TEMPORAL_WORKER_ENABLED") == "true"
            and {"governance-control-fabric", "temporal"} <= graph.keys()):
        graph["governance-control-fabric"].add("temporal")

    visiting: set[str] = set()
    visited: set[str] = set()
    order: list[str] = []

    def visit(profile_id: str) -> None:
        if profile_id in visiting:
            raise CompositionError(
                "composition-dependency-cycle",
                f"composition {composition_id!r} contains a dependency cycle",
            )
        if profile_id in visited:
            return
        visiting.add(profile_id)
        for provider_id in sorted(graph[profile_id]):
            visit(provider_id)
        visiting.remove(profile_id)
        visited.add(profile_id)
        order.append(profile_id)

    visit(root_profile_id)
    if visited != set(participants):
        missing = ", ".join(sorted(set(participants) - visited))
        raise CompositionError(
            "composition-profile-disconnected",
            f"composition {composition_id!r} has profiles outside the root dependency graph: {missing}",
        )
    return composition, order


def build_profile_environments(
    composition: Mapping[str, Any],
    *,
    namespaces: Mapping[str, str],
    credential_values: Mapping[str, str],
    operator: str,
) -> dict[str, dict[str, str]]:
    environments = {
        profile_id: {} for profile_id in (composition.get("profiles") or {})
    }
    for dependency in composition.get("dependencies") or []:
        consumer = dependency["consumer_profile_id"]
        provider = dependency["provider_profile_id"]
        namespace = namespaces[provider]
        for projection in dependency.get("endpoint_projections") or []:
            environments[consumer][projection["environment_variable"]] = (
                _render_service_projection(projection, namespace=namespace)
            )
    for binding in (composition.get("caller_bindings") or {}).values():
        caller_id = binding["caller_id"]
        environments[binding["consumer_profile_id"]][
            binding["consumer_environment_variable"]
        ] = caller_id
        environments[binding["provider_profile_id"]][
            binding["provider_environment_variable"]
        ] = caller_id
    for binding_id, binding in (composition.get("credential_bindings") or {}).items():
        value = credential_values.get(binding_id)
        if value is None:
            continue
        for projection in binding.get("projections") or []:
            environments[projection["profile_id"]][
                projection["environment_variable"]
            ] = value
    for binding in (composition.get("profile_bindings") or {}).values():
        source = binding["source"]
        if source["kind"] == "literal":
            value = source["value"]
        elif source["kind"] == "profile-service":
            value = _render_service_projection(
                source,
                namespace=namespaces[binding["profile_id"]],
            )
        elif source["kind"] == "profile-namespace":
            value = namespaces[source["source_profile_id"]]
        else:
            value = _render_operator_template(source, operator=operator)
        environments[binding["profile_id"]][binding["environment_variable"]] = value
    return environments


def bounded_child_environment(
    composition: Mapping[str, Any],
    *,
    base_environment: Mapping[str, str],
    profile_environment: Mapping[str, str],
) -> dict[str, str]:
    declared_variables = {
        projection["environment_variable"]
        for dependency in composition.get("dependencies") or []
        for projection in dependency.get("endpoint_projections") or []
    }
    declared_variables.update(
        binding[variable_key]
        for binding in (composition.get("caller_bindings") or {}).values()
        for variable_key in (
            "consumer_environment_variable",
            "provider_environment_variable",
        )
    )
    declared_variables.update(
        projection["environment_variable"]
        for binding in (composition.get("credential_bindings") or {}).values()
        for projection in binding.get("projections") or []
    )
    declared_variables.update(
        binding["environment_variable"]
        for binding in (composition.get("profile_bindings") or {}).values()
    )
    bounded = {
        key: value
        for key, value in base_environment.items()
        if key not in declared_variables
    }
    bounded.update(profile_environment)
    return bounded


def bounded_standalone_environment(
    registry: Mapping[str, Any],
    *,
    base_environment: Mapping[str, str],
) -> dict[str, str]:
    bounded = dict(base_environment)
    for composition in (registry.get("runtime_compositions") or {}).values():
        bounded = bounded_child_environment(
            composition,
            base_environment=bounded,
            profile_environment={},
        )
    bounded.pop("DEVINT_COMPOSITION_ID", None)
    bounded.pop("DEVINT_COMPOSITION_ROOT_PROFILE_ID", None)
    bounded.pop("DEVINT_COMPOSITION_ACTION", None)
    return bounded


def load_or_create_credentials(
    composition: Mapping[str, Any],
    *,
    state_root: Path,
    create: bool,
) -> tuple[dict[str, str], bool]:
    bindings = composition.get("credential_bindings") or {}
    credentials_root = state_root / "credentials"
    values: dict[str, str] = {}
    created_any = False
    if bindings:
        if create:
            _private_directory(credentials_root)
        else:
            _validate_private_directory(credentials_root)
    for binding_id in sorted(bindings):
        path = credentials_root / f"{_slugify(binding_id)}.secret"
        if path.is_symlink():
            raise CompositionError(
                "composition-credential-unsafe",
                f"credential binding {binding_id!r} must not be a symlink",
            )
        if path.exists():
            file_stat = path.lstat()
            if (
                not stat.S_ISREG(file_stat.st_mode)
                or stat.S_IMODE(file_stat.st_mode) != 0o600
                or file_stat.st_uid != os.getuid()
            ):
                raise CompositionError(
                    "composition-credential-unsafe",
                    f"credential binding {binding_id!r} is not a private operator-owned file",
                )
            value = path.read_text(encoding="utf-8").strip()
            if not value:
                raise CompositionError(
                    "composition-credential-invalid",
                    f"credential binding {binding_id!r} is empty",
                )
        elif create:
            value = secrets.token_urlsafe(32)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
            created_any = True
        else:
            raise CompositionError(
                "composition-credential-missing",
                f"credential binding {binding_id!r} is missing",
            )
        values[binding_id] = value
    return values, created_any


def resolve_active_profile_composition_context(
    registry: Mapping[str, Any],
    *,
    profile_id: str,
    operator: str,
    workspace_root: Path,
    namespaces: Mapping[str, Mapping[str, str]],
    requested_composition_id: str | None = None,
) -> dict[str, Any] | None:
    compositions = registry.get("runtime_compositions") or {}
    if requested_composition_id is not None:
        candidate_ids = [requested_composition_id]
    else:
        candidate_ids = sorted(
            composition_id
            for composition_id, composition in compositions.items()
            if profile_id in ((composition or {}).get("profiles") or {})
        )

    active: list[dict[str, Any]] = []
    degraded: list[str] = []
    for composition_id in candidate_ids:
        composition, profile_order = resolve_runtime_composition(
            registry,
            composition_id,
        )
        if profile_id not in (composition.get("profiles") or {}):
            raise CompositionError(
                "composition-profile-context-mismatch",
                f"composition {composition_id!r} does not contain profile {profile_id!r}",
            )
        state_root = composition_state_root(workspace_root, composition_id, operator)
        state = _load_private_yaml(state_root / "current-composition.yaml")
        if not state:
            if requested_composition_id is not None:
                raise CompositionError(
                    "composition-state-missing",
                    f"composition {composition_id!r} has no owned runtime state",
                )
            continue
        if (
            state.get("composition_id") != composition_id
            or state.get("operator") != operator
        ):
            raise CompositionError(
                "composition-state-owner-mismatch",
                "composition state is owned by a different composition or operator",
            )
        lifecycle = state.get("lifecycle")
        if lifecycle == "degraded":
            degraded.append(composition_id)
            continue
        if lifecycle != "active":
            if requested_composition_id is not None:
                raise CompositionError(
                    "composition-context-inactive",
                    f"composition {composition_id!r} is {lifecycle!r}, not active",
                )
            continue
        completed = set(state.get("completed_profile_ids") or [])
        failed = set(state.get("failed_profile_ids") or [])
        if profile_id not in completed or failed:
            raise CompositionError(
                "composition-context-incomplete",
                f"composition {composition_id!r} does not have a complete active profile set",
            )
        try:
            composition_namespaces = namespaces[composition_id]
        except KeyError as exc:
            raise CompositionError(
                "composition-context-namespace-missing",
                f"namespace projection is missing for composition {composition_id!r}",
            ) from exc
        credentials, _ = load_or_create_credentials(
            composition,
            state_root=state_root,
            create=False,
        )
        environments = build_profile_environments(
            composition,
            namespaces=composition_namespaces,
            credential_values=credentials,
            operator=operator,
        )
        active.append(
            {
                "composition_id": composition_id,
                "root_profile_id": composition["root_profile_id"],
                "profile_order": profile_order,
                "composition": composition,
                "profile_environment": environments[profile_id],
                "state_root": state_root,
            }
        )

    if degraded:
        raise CompositionError(
            "composition-context-degraded",
            "profile smoke cannot ignore degraded composition state: "
            + ", ".join(degraded),
        )
    if len(active) > 1:
        raise CompositionError(
            "composition-context-ambiguous",
            "profile smoke matches more than one active composition; select one with "
            "--composition-context: "
            + ", ".join(item["composition_id"] for item in active),
        )
    if not active:
        if requested_composition_id is not None:
            raise CompositionError(
                "composition-context-inactive",
                f"composition {requested_composition_id!r} is not active",
            )
        return None
    return active[0]


def remove_credentials(composition: Mapping[str, Any], *, state_root: Path) -> None:
    credentials_root = state_root / "credentials"
    for binding_id in sorted((composition.get("credential_bindings") or {})):
        path = credentials_root / f"{_slugify(binding_id)}.secret"
        if path.is_symlink():
            raise CompositionError(
                "composition-credential-unsafe",
                f"refusing to remove symlinked credential binding {binding_id!r}",
            )
        if path.exists():
            file_stat = path.lstat()
            if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_uid != os.getuid():
                raise CompositionError(
                    "composition-credential-unsafe",
                    f"refusing to remove unowned credential binding {binding_id!r}",
                )
            path.unlink()
    if credentials_root.exists() and not any(credentials_root.iterdir()):
        credentials_root.rmdir()


def execute_composition(
    *,
    action: str,
    composition_id: str,
    composition: Mapping[str, Any],
    profile_order: list[str],
    namespaces: Mapping[str, str],
    operator: str,
    state_root: Path,
    dispatch: Callable[[str, str, Mapping[str, str]], int],
) -> int:
    if action not in SUPPORTED_ACTIONS:
        raise CompositionError(
            "composition-action-unsupported",
            f"runtime compositions support only {', '.join(sorted(SUPPORTED_ACTIONS))}",
        )
    manifest_path = state_root / "current-composition.yaml"
    state = _owned_composition_state(manifest_path, composition_id, operator)

    credentials: dict[str, str] = {}
    created_credentials = False
    if action == "up":
        credentials, created_credentials = load_or_create_credentials(
            composition,
            state_root=state_root,
            create=True,
        )
    elif action == "status" and not state:
        raise CompositionError(
            "composition-state-missing",
            f"composition {composition_id!r} has no owned runtime state to inspect",
        )
    elif action == "status" and state.get("lifecycle") in {"active", "degraded"}:
        credentials, _ = load_or_create_credentials(
            composition,
            state_root=state_root,
            create=False,
        )
    elif action == "down" and not state:
        raise CompositionError(
            "composition-state-missing",
            f"composition {composition_id!r} has no owned runtime state to stop",
        )
    elif action == "down" and state.get("lifecycle") in {"active", "degraded"}:
        credentials, _ = load_or_create_credentials(
            composition,
            state_root=state_root,
            create=False,
        )

    environments = build_profile_environments(
        composition,
        namespaces=namespaces,
        credential_values=credentials,
        operator=operator,
    )
    for environment in environments.values():
        environment["DEVINT_COMPOSITION_ACTION"] = action
    if action in {"up", "down"}:
        # Persist intent before the first profile mutation. An interrupted
        # lifecycle action must not look like a recovered health-check failure.
        with _composition_state_lock(state_root):
            current = _owned_composition_state(manifest_path, composition_id, operator)
            _write_private_yaml(manifest_path, {
                **current,
                "schema_version": 1,
                "composition_id": composition_id,
                "operator": operator,
                "lifecycle": "degraded",
                "last_action": action,
                "last_lifecycle_result": {"action": action, "succeeded": False},
                "updated_at": _now_utc(),
            })
    run_order = list(reversed(profile_order)) if action == "down" else profile_order
    completed: list[str] = []
    failures: list[str] = []
    for profile_id in run_order:
        returncode = dispatch(action, profile_id, environments[profile_id])
        if returncode:
            failures.append(profile_id)
            if action == "up":
                break
        else:
            completed.append(profile_id)

    rollback_completed: list[str] = []
    rollback_failures: list[str] = []
    if action == "up" and failures:
        rollback_order = [*failures, *reversed(completed)]
        for profile_id in rollback_order:
            if dispatch("down", profile_id, environments[profile_id]):
                rollback_failures.append(profile_id)
            else:
                rollback_completed.append(profile_id)
        if created_credentials and not rollback_failures:
            remove_credentials(composition, state_root=state_root)

    lifecycle = "active"
    if failures or rollback_failures:
        lifecycle = "degraded"
    elif action == "down":
        remove_credentials(composition, state_root=state_root)
        lifecycle = "suspended"

    endpoint_projections = []
    for dependency in composition.get("dependencies") or []:
        for projection in dependency.get("endpoint_projections") or []:
            endpoint_projections.append(
                {
                    "consumer_profile_id": dependency["consumer_profile_id"],
                    "provider_profile_id": dependency["provider_profile_id"],
                    "environment_variable": projection["environment_variable"],
                    "service_name": projection["service_name"],
                    "service_port": projection["service_port"],
                }
            )

    state_payload = {
        "schema_version": 1,
        "composition_id": composition_id,
        "operator": operator,
        "lifecycle": lifecycle,
        "profile_order": profile_order,
        "credential_binding_ids": sorted(
            (composition.get("credential_bindings") or {}).keys()
        ),
        "caller_binding_ids": sorted(
            (composition.get("caller_bindings") or {}).keys()
        ),
        "profile_binding_ids": sorted(
            (composition.get("profile_bindings") or {}).keys()
        ),
        "endpoint_projections": endpoint_projections,
        "last_action": action,
        "completed_profile_ids": completed,
        "failed_profile_ids": failures,
        "rollback_completed_profile_ids": rollback_completed,
        "rollback_failed_profile_ids": rollback_failures,
        "updated_at": _now_utc(),
    }
    with _composition_state_lock(state_root):
        current = _owned_composition_state(manifest_path, composition_id, operator)
        if action == "status":
            if not current:
                raise CompositionError("composition-state-missing", "composition state disappeared during status")
            last_result = current.get("last_lifecycle_result")
            if last_result is None and current.get("lifecycle") == "active" and current.get("last_action") in {"up", "status"}:
                # Existing active records already came from successful up.
                # Ambiguous legacy degraded records require a normal up.
                last_result = {"action": "up", "succeeded": True}
            if not failures:
                lifecycle = current.get("lifecycle", "unknown")
                if (lifecycle == "degraded" and isinstance(last_result, dict)
                    and last_result.get("action") == "up" and last_result.get("succeeded") is True):
                    lifecycle = "active"
        else:
            last_result = {"action": action, "succeeded": not (failures or rollback_failures)}
        state_payload["lifecycle"] = lifecycle
        if last_result is not None:
            state_payload["last_lifecycle_result"] = last_result
        _write_private_yaml(manifest_path, state_payload)

    print(
        "dev-integration composition: "
        f"id={composition_id} action={action} state={lifecycle} "
        f"profiles={','.join(profile_order)}"
    )
    if failures or rollback_failures or (action == "status" and lifecycle not in {"active", "suspended"}):
        return 1
    return 0
