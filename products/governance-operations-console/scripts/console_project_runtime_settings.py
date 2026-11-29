"""Apply reviewed Dev Integration bounds to project-local settings."""

from dataclasses import replace
import re
from urllib.parse import urlsplit

from console_project_runtime_setup import ProjectSetupError


RESOURCE_FIELDS = ("cpu_millis", "memory_mib", "temporary_mib")
SETTINGS_FIELDS = {"development_variables", "resources", "run_port", "data_mib", "embedding_origin"}
VARIABLE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
RESERVED_VARIABLES = {"PATH", "HOME", "HOST", "PORT", "TMPDIR", "TMP", "TEMP", "ENV", "BASH_ENV",
                      "IFS", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_ENV", "NODE_OPTIONS", "PYTHONPATH"}
RESERVED_PREFIXES = ("GIT_", "NPM_", "NODE_", "LD_", "KUBERNETES_", "PROJECT_", "VAULT_")


def allowed_variable(name):
    return (isinstance(name, str) and VARIABLE.fullmatch(name) and name not in RESERVED_VARIABLES
            and not name.startswith(RESERVED_PREFIXES) and not name.endswith(("_PROXY", "_TOKEN", "_SECRET", "_PASSWORD", "_KEY")))


def valid_embedding_origin(origin):
    if not isinstance(origin, str) or len(origin) > 256 or re.search(r"[^a-z0-9.:/\[\]-]", origin):
        return False
    try:
        parts = urlsplit(origin)
        return (parts.scheme in ("http", "https") and parts.hostname in ("localhost", "127.0.0.1", "::1")
                and parts.port is not None and 1 <= parts.port <= 65535
                and origin == f"{parts.scheme}://{parts.netloc}")
    except ValueError:
        return False


class ProjectRuntimeSettings:
    def __init__(self, recipe, policy):
        if not isinstance(policy, dict) or not policy.keys() <= {"variable_names", "run_ports", "embedding_origins"}:
            raise ProjectSetupError("The reviewed runtime settings policy is invalid.")
        limits = (
            ("variable_names", allowed_variable, []),
            ("run_ports", lambda port: type(port) is int and 1024 <= port <= 65535, [recipe.run_port]),
            ("embedding_origins", valid_embedding_origin, []),
        )
        for field, valid, default in limits:
            values = policy.get(field, default)
            if (not isinstance(values, list) or len(values) > 32 or not all(valid(value) for value in values)
                    or len(set(values)) != len(values)):
                raise ProjectSetupError("The reviewed runtime settings policy is invalid.")
            setattr(self, field, tuple(values))
        if recipe.run_port not in self.run_ports:
            raise ProjectSetupError("The reviewed settings must include the default runtime port.")
        self.recipe = recipe

    def defaults(self, admission):
        return {"development_variables": {}, "resources": {
                    role: {field: getattr(getattr(self.recipe, role), field) for field in RESOURCE_FIELDS}
                    for role in ("build", "serve")},
                "run_port": self.recipe.run_port, "data_mib": admission["data_mib"], "embedding_origin": None}

    def options(self, admission):
        return {"variable_names": list(self.variable_names), "run_ports": list(self.run_ports),
                "embedding_origins": list(self.embedding_origins), "resources": self.defaults(admission)["resources"],
                "max_data_mib": admission.get("max_data_mib", admission["data_mib"])}

    def update(self, admission, current, changes):
        if not isinstance(changes, dict) or not changes.keys() <= SETTINGS_FIELDS:
            raise ProjectSetupError("Choose only supported project runtime settings.")
        previous = current.get("settings") if current is not None else None
        original = previous if previous is not None else self.defaults(admission)
        values = {**original, **changes}
        if "development_variables" in changes:
            updates = changes["development_variables"]
            original_variables = original["development_variables"]
            if not isinstance(updates, dict) or len(updates) > 32:
                raise ProjectSetupError("Use only admitted development variable names.")
            if not all(name in self.variable_names or value is None and name in original_variables
                       for name, value in updates.items()):
                raise ProjectSetupError("A development variable is outside this project's reviewed allowlist.")
            values["development_variables"] = {name: value for name, value in
                                               {**original_variables, **updates}.items() if value is not None}
        self.validate(admission, values)
        if current is not None and values["data_mib"] < original["data_mib"]:
            raise ProjectSetupError("Saving settings cannot shrink or remove retained project data.")
        return values

    def validate(self, admission, values):
        if not isinstance(values, dict) or values.keys() != SETTINGS_FIELDS:
            raise ProjectSetupError("The retained runtime settings are invalid.")
        variables = values["development_variables"]
        if (not isinstance(variables, dict) or len(variables) > len(self.variable_names)
                or any(name not in self.variable_names or not isinstance(value, str) or len(value) > 512
                       or re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value) or "$(" in value
                       for name, value in variables.items())):
            raise ProjectSetupError("Use admitted development variables with bounded literal values.")
        resources = values["resources"]
        if not isinstance(resources, dict) or resources.keys() != {"build", "serve"}:
            raise ProjectSetupError("Choose reviewed build and serving resource limits.")
        for role, limits in resources.items():
            if (not isinstance(limits, dict) or limits.keys() != set(RESOURCE_FIELDS)
                    or any(type(limit) is not int or not 0 < limit <= getattr(getattr(self.recipe, role), field)
                           for field, limit in limits.items())):
                raise ProjectSetupError("Build and serving resource limits must fit their reviewed bounds.")
        if (type(values["run_port"]) is not int or values["run_port"] not in self.run_ports
                or values["embedding_origin"] is not None and values["embedding_origin"] not in self.embedding_origins):
            raise ProjectSetupError("Choose an exact reviewed preview port and embedding origin.")
        data = values["data_mib"]
        if type(data) is not int or not 0 <= data <= admission.get("max_data_mib", admission["data_mib"]):
            raise ProjectSetupError("Retained project storage must fit its reviewed bound.")

    def workload(self, admission, retained, *, enforce_policy):
        values = retained or self.defaults(admission)
        if enforce_policy:
            self.validate(admission, values)
        recipe = replace(self.recipe, run_port=values["run_port"], **{
            role: replace(getattr(self.recipe, role), **values["resources"][role]) for role in ("build", "serve")
        })
        return {"recipe": recipe, "data_mib": values["data_mib"],
                "development_variables": values["development_variables"],
                "embedding_origin": values["embedding_origin"] if values["embedding_origin"] in self.embedding_origins else None}

    def readback(self, admission, record):
        values = (record or {}).get("settings") or self.defaults(admission)
        return {"settings": {**values, "development_variables": sorted(values["development_variables"])},
                "options": self.options(admission)}
