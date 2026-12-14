"""Skip a local profile upgrade only after verifying its last successful rollout."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

import yaml


KINDS = {"Service", "Secret", "ConfigMap", "NetworkPolicy", "ServiceAccount",
         "PersistentVolumeClaim", "Deployment", "StatefulSet", "Job"}


def observe(args):
    return json.loads(subprocess.run(args, check=True, capture_output=True, timeout=25).stdout)


def checked_resource(obj, expected):
    meta, kind = obj["metadata"], obj["kind"]
    status, spec = obj.get("status", {}), obj.get("spec", {})
    if not meta.get("uid") or meta.get("deletionTimestamp"):
        raise ValueError("replaced")
    if kind in {"Deployment", "StatefulSet"}:
        count = spec["replicas"]
        if (count != expected or spec.get("paused") or status["observedGeneration"] != meta["generation"]
                or any(status.get(key, 0) != count for key in ("readyReplicas", "updatedReplicas", "replicas"))
                or (kind == "Deployment" and status.get("availableReplicas", 0) != count)
                or (kind == "StatefulSet" and status["currentRevision"] != status["updateRevision"])):
            raise ValueError("rollout incomplete")
    if kind == "Job" and not any(c["type"] == "Complete" and c["status"] == "True"
                                  for c in status.get("conditions", [])):
        raise ValueError("job incomplete")
    if kind == "PersistentVolumeClaim" and status["phase"] != "Bound":
        raise ValueError("claim unavailable")
    # Include UID, generation, labels, annotations, specifications and all data.
    # Ignore controller heartbeats and API bookkeeping only.
    return {**obj, "status": None, "metadata": {
        k: v for k, v in meta.items() if k not in {"resourceVersion", "managedFields"}}}


def snapshot(args):
    release = observe([*shlex.split(os.getenv("DEVINT_HELM", "helm")), "status",
                       args.release, "-n", args.namespace, "-o", "json"])
    values = args.values.read_bytes()
    if (release["info"]["status"] != "deployed" or release["namespace"] != args.namespace
            or release["name"] != args.release or release["config"] != yaml.safe_load(values)):
        raise ValueError("release mismatch")
    names = set()
    replicas = {}
    for item in yaml.safe_load_all(release["manifest"]):
        if item is None:
            continue
        kind, meta = item["kind"], item["metadata"]
        if (kind not in KINDS or meta.get("namespace", args.namespace) != args.namespace
                or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", meta["name"])):
            raise ValueError("unexpected resource")
        names.add((kind, meta["name"]))
        if kind in {"Deployment", "StatefulSet"}:
            replicas[meta["name"]] = item["spec"].get("replicas", 1)
    if not any(kind == "Deployment" for kind, _ in names):
        raise ValueError("missing workloads")
    names.update(("Secret", name) for name in args.secret)
    live = observe([*shlex.split(os.getenv("DEVINT_KUBECTL", "k3s kubectl")), "-n", args.namespace,
                    "get", *(f"{kind}/{name}" for kind, name in sorted(names)), "-o", "json"])
    objects = {(obj["kind"], obj["metadata"]["name"]): checked_resource(obj, replicas.get(obj["metadata"]["name"]))
               for obj in live["items"] if obj["metadata"]["namespace"] == args.namespace}
    if objects.keys() != names:
        raise ValueError("incomplete read")
    digest = hashlib.sha256()
    for data in (values, args.chart.read_bytes(), Path(__file__).read_bytes(),
                 *(path.read_bytes() for path in args.input)):
        digest.update(hashlib.sha256(data).digest())
    for item in (release, *(objects[key] for key in sorted(names))):
        digest.update(json.dumps(item, sort_keys=True, separators=(",", ":")).encode())
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["check", "record"])
    for key in ("namespace", "release"):
        parser.add_argument("--" + key, required=True)
    for key in ("state", "chart", "values"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--input", type=Path, action="append", default=[])
    parser.add_argument("--secret", action="append", default=[])
    args = parser.parse_args()
    try:
        if args.mode == "check":
            if (not args.state.is_symlink() and args.state.is_file()
                    and args.state.read_text().strip() == snapshot(args)):
                print(f"{args.release}: verified unchanged deployment")
                return 0
            return 1
        proof = snapshot(args)
        with tempfile.NamedTemporaryFile(mode="w", dir=args.state.parent, delete=False) as tmp:
            tmp.write(proof + "\n")
        os.replace(tmp.name, args.state)
        return 0
    except (KeyError, OSError, ValueError, TypeError, subprocess.SubprocessError, yaml.YAMLError) as exc:
        # Do not leak command output, chart values, secrets or exception text.
        print(f"{args.release}: cannot verify unchanged deployment ({type(exc).__name__})")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
