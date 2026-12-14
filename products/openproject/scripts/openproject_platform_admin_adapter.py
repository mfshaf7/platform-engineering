#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import re
import json
import os
import shlex
import sys
import subprocess
import uuid
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
PRODUCT_DIR = SCRIPT_DIR.parent
CONTRACT_PATH = PRODUCT_DIR / "openproject-platform-admin-surface.json"
OPENPROJECT_POD_LABEL_SELECTOR = (
    "app.kubernetes.io/component=web,app.kubernetes.io/name=openproject"
)


def load_contract() -> dict[str, object]:
    with CONTRACT_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def kubectl_base() -> list[str]:
    return shlex.split(os.environ.get("KUBECTL", "k3s kubectl"))


def openproject_namespace() -> str:
    return os.environ.get("OPENPROJECT_NAMESPACE", "openproject")


def openproject_deployment() -> str:
    return os.environ.get("OPENPROJECT_DEPLOYMENT", "openproject-web")


def run(command: list[str], *, capture_output: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        check=True,
        text=True,
        capture_output=capture_output,
    )


def deployment_selector() -> str | None:
    try:
        result = run(
            [
                *kubectl_base(),
                "-n",
                openproject_namespace(),
                "get",
                "deployment",
                openproject_deployment(),
                "-o",
                "json",
            ],
            capture_output=True,
        )
    except subprocess.CalledProcessError:
        return None
    selector = json.loads(result.stdout).get("spec", {}).get("selector", {}).get("matchLabels", {})
    if not selector:
        return None
    return ",".join(f"{key}={value}" for key, value in sorted(selector.items()))


def openproject_pod() -> str:
    selectors = [OPENPROJECT_POD_LABEL_SELECTOR]
    deployment_match_selector = deployment_selector()
    if deployment_match_selector and deployment_match_selector not in selectors:
        selectors.append(deployment_match_selector)
    for selector in selectors:
        try:
            result = run(
                [
                    *kubectl_base(),
                    "-n",
                    openproject_namespace(),
                    "get",
                    "pod",
                    "-l",
                    selector,
                    "-o",
                    "jsonpath={.items[0].metadata.name}",
                ],
                capture_output=True,
            )
        except subprocess.CalledProcessError:
            continue
        pod_name = result.stdout.strip()
        if pod_name:
            return pod_name
    raise RuntimeError("failed to resolve the OpenProject web pod")


def find_operation(contract: dict[str, object], operation_id: str) -> dict[str, object]:
    for entry in contract["shell_surfaces"]:
        if entry.get("operation_id") == operation_id:
            return entry
    raise RuntimeError(f"operation {operation_id!r} is not defined in the platform-admin contract")


def copy_to_pod(pod_name: str, local_path: Path, remote_path: str) -> None:
    run(
        [
            *kubectl_base(),
            "-n",
            openproject_namespace(),
            "cp",
            str(local_path),
            f"{pod_name}:{remote_path}",
        ]
    )


def ensure_remote_directory(pod_name: str, remote_dir: str) -> None:
    run(
        [
            *kubectl_base(),
            "-n",
            openproject_namespace(),
            "exec",
            pod_name,
            "--",
            "mkdir",
            "-p",
            remote_dir,
        ]
    )


def cleanup_remote_directory(pod_name: str, remote_dir: str) -> None:
    subprocess.run(
        [
            *kubectl_base(),
            "-n",
            openproject_namespace(),
            "exec",
            pod_name,
            "--",
            "rm",
            "-rf",
            remote_dir,
        ],
        check=False,
        text=True,
        capture_output=True,
    )


def exec_runner(pod_name: str, remote_runner_path: str, pass_env: list[str]) -> int:
    env_pairs = [
        f"{key}={os.environ.get(key, '')}"
        for key in pass_env
    ]
    command = [
        *kubectl_base(),
        "-n",
        openproject_namespace(),
        "exec",
        pod_name,
        "--",
        "env",
        *env_pairs,
        "sh",
        "-ceu",
        'bundle exec rails runner "$1"',
        "sh",
        remote_runner_path,
    ]
    completed = subprocess.run(command, text=True)
    return completed.returncode


def run_operation(operation_id: str) -> int:
    contract = load_contract()
    operation = find_operation(contract, operation_id)
    runner_files = [SCRIPT_DIR / name for name in operation.get("internal_runner_files", [])]
    support_files = [SCRIPT_DIR / name for name in operation.get("support_files", [])]
    if len(runner_files) != 1:
        raise RuntimeError(
            f"operation {operation_id!r} must declare exactly one internal runner file"
        )
    missing = [path for path in [*runner_files, *support_files] if not path.exists()]
    if missing:
        raise RuntimeError(
            f"operation {operation_id!r} references missing files: {', '.join(str(path) for path in missing)}"
        )

    pod_name = openproject_pod()
    remote_dir = f"/tmp/openproject-platform-admin-{operation_id}-{uuid.uuid4().hex[:8]}"
    ensure_remote_directory(pod_name, remote_dir)
    try:
        for local_path in [*runner_files, *support_files]:
            copy_to_pod(pod_name, local_path, f"{remote_dir}/{local_path.name}")
        return exec_runner(
            pod_name,
            f"{remote_dir}/{runner_files[0].name}",
            [str(key) for key in operation.get("pass_env", [])],
        )
    finally:
        cleanup_remote_directory(pod_name, remote_dir)


# Same web container and application database as the existing runner. No Rails
# boot, HTTP endpoint, operator-supplied SQL or credentials in the command line.
# Only a digest leaves the container. An unknown schema forces the normal sync.
VIEW_PROBE = r"""
require "pg"
require "digest"
begin
  db = PG.connect(ENV.fetch("DATABASE_URL"), password: ENV.fetch("OPENPROJECT_DB_PASSWORD"),
                  connect_timeout: 3)
  db.exec("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
  db.exec("SET LOCAL statement_timeout = '6s'")
  db.exec("SET LOCAL lock_timeout = '1s'")
  db.exec("SET LOCAL jit = off")
  db.exec("SET LOCAL max_parallel_workers_per_gather = 0")
  digest = Digest::SHA256.new
  # Lists can be normalized across projects. Include their storage and lookup
  # rows, plus actual board contents (widget edits need not touch the parent).
  sources = {
    "projects" => "SELECT * FROM projects WHERE identifier = 'workspace-delivery-art'",
    "work" => "SELECT id, status_id, type_id, version_id, lock_version FROM work_packages
               WHERE project_id = (SELECT id FROM projects WHERE identifier = 'workspace-delivery-art')",
    "values" => "SELECT id, customized_id, custom_field_id, value FROM custom_values
                 WHERE customized_type = 'WorkPackage'",
    "admins" => "SELECT id, status, type FROM users WHERE admin"
  }
  %w[custom_fields custom_fields_projects custom_fields_types custom_options
     projects_types enabled_modules statuses types versions queries grids grid_widgets].each do |name|
    sources[name] = "SELECT * FROM " + name
  end
  sources.each do |name, sql|
    # Fixed-size, ordered row hashes avoid exporting or aggregating source text.
    digest << name << ":"
    count = 0
    db.send_query("SELECT encode(sha256(convert_to(row_to_json(r)::text, 'UTF8')), 'hex') AS h
                   FROM (" + sql + ") r ORDER BY h")
    db.set_single_row_mode
    while (result = db.get_result)
      result.check
      result.each_row { |row| digest << row.first; count += 1 }
      result.clear
    end
    raise "missing project" if name == "projects" && count != 1
  end
  db.exec("COMMIT")
  puts digest.hexdigest
rescue StandardError
  exit 1
end
"""


def view_fingerprint() -> str:
    operation = find_operation(load_contract(), "sync-delivery-art-views")
    pod = openproject_pod()
    result = subprocess.run(
        [*kubectl_base(), "-n", openproject_namespace(), "exec", pod,
         "-c", "openproject", "--", "bundle", "exec", "ruby", "-e", VIEW_PROBE],
        text=True, capture_output=True, timeout=12,
    )
    value = result.stdout.strip()
    if result.returncode or not re.fullmatch("[a-f0-9]{64}", value):
        raise RuntimeError("Delivery view snapshot unavailable")
    inputs = [openproject_namespace(), openproject_deployment(), pod,
              os.environ.get("OPENPROJECT_DELIVERY_PI_NAMES", ""), operation, value]
    digest = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode())
    for name in [*operation["internal_runner_files"], *operation["support_files"]]:
        digest.update(hashlib.sha256((SCRIPT_DIR / name).read_bytes()).digest())
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run a contract-defined OpenProject platform-admin operation inside the web pod."
    )
    parser.add_argument(
        "--operation",
        required=True,
        help="operation id declared in openproject-platform-admin-surface.json",
    )
    parser.add_argument("--fingerprint", action="store_true",
                        help="Check Delivery view inputs without running a repair")
    args = parser.parse_args()
    if args.fingerprint:
        if args.operation != "sync-delivery-art-views":
            parser.error("Only Delivery view sync supports change detection")
        try:
            print(view_fingerprint())
            return 0
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
            print("Delivery view snapshot unavailable", file=sys.stderr)
            return 1
    return run_operation(args.operation)


if __name__ == "__main__":
    raise SystemExit(main())
