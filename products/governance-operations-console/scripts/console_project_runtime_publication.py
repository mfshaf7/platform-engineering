"""Select the exact saved-project configuration accepted for this rollout."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

import yaml

from agent_source_instance import invalid_constant, strict_object
from console_project_runtime_operations import identifier
from console_project_runtime_provider import runtime_configuration
from console_project_runtime_setup import scope_key, ProjectSetupError
from console_project_runtime_snapshot import bounded_file, directory_fd, matches_digest

GATE = "gate:1384-publication-checkpoint"
BINDINGS_ENV = "OOS_PROJECT_RUNTIME_BINDINGS_JSON"
CONFIGURATION_FILE = "project-runtime-publication.json"
CONFIGURATION_LIMIT = 128 * 1024
REVIEW_FIELDS = {"status", "gate_id", "reviewed_revisions", "reviewed_platform_tree", "configuration_digest"}
REQUIRED_SETTINGS = {"recipe", "source_limits", "input_mib", "cache_mib", "cache_bytes", "cache_expanded_bytes"}
OPTIONAL_SETTINGS = {"settings", "browser_preview_port", "idle_stop_seconds"}
REQUIRED_ADMISSION = {"scope", "subject", "project_ref", "data_mib"}
OPTIONAL_ADMISSION = {"max_data_mib", "setup_checkout", "setup_commit"}


def reviewed_configuration(private_root, expected_digest):
    try:
        with directory_fd(private_root) as directory:
            with bounded_file(directory, CONFIGURATION_FILE, CONFIGURATION_LIMIT) as (stream, size):
                info = os.fstat(stream.fileno())
                if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                    raise ValueError("unsafe file custody")
                raw = stream.read(CONFIGURATION_LIMIT + 1)
        if len(raw) != size or "sha256:" + sha256(raw).hexdigest() != expected_digest:
            raise ValueError("configuration digest changed")
        return json.loads(raw, object_pairs_hook=strict_object, parse_constant=invalid_constant)
    except (OSError, ValueError):
        raise RuntimeError("The exact reviewed private project runtime configuration is unavailable.") from None


def admitted_projects(rows, decision_digest):
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("Project runtime publication requires at least one reviewed project.")
    admitted = {}
    subjects = set()
    project_refs = set()
    for row in rows:
        if not isinstance(row, dict) or not REQUIRED_ADMISSION <= row.keys() <= REQUIRED_ADMISSION | OPTIONAL_ADMISSION:
            raise RuntimeError("A reviewed project admission has an invalid shape.")
        subject = row["subject"]
        ref = row["project_ref"]
        try:
            key = scope_key(row["scope"])
        except ProjectSetupError:
            raise RuntimeError("A reviewed project admission has an invalid scope.") from None
        if (not identifier(ref) or not isinstance(subject, dict) or subject.keys() != {"ref", "kind"}
                or not identifier(subject["ref"]) or subject["kind"] not in ("prototype", "delivery")
                or (subject["kind"] == "delivery" and not re.fullmatch(r"work-item-[1-9][0-9]*", subject["ref"]))
                or type(row["data_mib"]) is not int or row["data_mib"] < 0):
            raise RuntimeError("A reviewed project admission has an invalid project or source subject.")
        subject_key = (subject["kind"], subject["ref"])
        if key in admitted or ref in project_refs or subject_key in subjects:
            raise RuntimeError("A reviewed project admission repeats a scope, project or source subject.")
        if {"setup_checkout", "setup_commit"} & row.keys():
            checkout, commit = row.get("setup_checkout"), row.get("setup_commit")
            if (not isinstance(checkout, str) or not Path(checkout).is_absolute()
                    or not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit)):
                raise RuntimeError("Project setup must name its exact reviewed Git source.")
        admitted[key] = {**row, "lane": "local-dev-integration", "visibility": "internal",
                          "security_decision_digest": decision_digest}
        subjects.add(subject_key)
        project_refs.add(ref)
    return admitted


def resolve(review, decision, decision_digest, private_root):
    """Withhold project runtime until this exact composed source is approved."""
    if not review.startswith("---\n"):
        return None
    try:
        header = yaml.safe_load(review.split("---", 2)[1])
    except (IndexError, yaml.YAMLError):
        raise RuntimeError("The composed Security review cannot be read.") from None
    release = header.get("project_runtime_activation") if isinstance(header, dict) else None
    if release is None:
        return None
    if (not isinstance(release, dict) or release.keys() != REVIEW_FIELDS
            or release["gate_id"] != GATE or release["status"] not in ("accepted", "revoked")):
        raise RuntimeError("The project runtime activation decision is invalid.")
    if release["status"] == "revoked":
        return None
    if (release["reviewed_revisions"] != decision["reviewed_revisions"]
            or release["reviewed_platform_tree"] != decision["reviewed_trees"]["platform-engineering"]
            or not matches_digest(release["configuration_digest"])):
        raise RuntimeError("The project runtime acceptance does not cover these exact sources.")
    configuration = reviewed_configuration(private_root, release["configuration_digest"])
    if not isinstance(configuration, dict) or configuration.keys() != {"settings", "admissions"}:
        raise RuntimeError("The reviewed project runtime configuration has an invalid shape.")
    settings = configuration["settings"]
    if not isinstance(settings, dict) or not REQUIRED_SETTINGS <= settings.keys() <= REQUIRED_SETTINGS | OPTIONAL_SETTINGS:
        raise RuntimeError("The reviewed project runtime settings are incomplete or unsupported.")
    admissions = admitted_projects(configuration["admissions"], decision_digest)
    try:
        recipe, limits, _, _, _ = runtime_configuration(settings)
    except ValueError as error:
        raise RuntimeError(str(error)) from error
    manifest_limit = limits["source_limits"].get("max_manifest_bytes")
    if type(manifest_limit) is not int or manifest_limit < 1:
        raise RuntimeError("The reviewed project source manifest limit is invalid.")
    data_budget = (recipe.storage_mib - limits["input_mib"] - limits["cache_mib"] - 2 * recipe.output_mib) // 2
    for row in admissions.values():
        maximum = row.get("max_data_mib", row["data_mib"])
        if type(maximum) is not int or not row["data_mib"] <= maximum <= data_budget:
            raise RuntimeError("The reviewed data budget cannot preserve both the old and new project data.")
    return {**settings, "enabled": True, "security_decision_digest": decision_digest,
            "reviewed_admissions": admissions}


def broker_environment(configured):
    if configured is None:
        return f"{BINDINGS_ENV}-"
    bindings = json.dumps([
        {key: row[key] for key in ("scope", "subject", "project_ref")}
        for row in configured["reviewed_admissions"].values()
    ], sort_keys=True, separators=(",", ":"))
    return f"{BINDINGS_ENV}={bindings}"
