"""Collect bounded events for the workloads already admitted by Platform policy."""
from datetime import timedelta
import json
import os
import stat
from pathlib import Path
from urllib.parse import quote, urlencode

from console_runtime_observations import parse_timestamp, write_private_json

RETENTION = timedelta(hours=24)
MAX_EVENTS = 80
NATIVE_CODES = {
    "ScalingReplicaSet": "replicas-adjusted",
    "SuccessfulCreate": "instance-created",
    "SuccessfulDelete": "instance-removed",
    "FailedCreate": "instance-creation-failed",
    "FailedDelete": "instance-removal-failed",
    "ReplicaSetCreateError": "instance-creation-failed",
    "FailedUpdate": "instance-update-failed",
}
OBSERVATION_CODES = {
    "available": "instances-ready",
    "degraded": "instances-partly-ready",
    "unavailable": "instances-unavailable",
}


def event_time(value, observed):
    if not isinstance(value, str):
        return None
    try:
        timestamp = parse_timestamp(value, "event timestamp")
    except ValueError:
        return None
    return timestamp if observed - RETENTION <= timestamp <= observed + timedelta(seconds=30) else None


def retained_streams(path):
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 128 * 1024:
            return {}
        document = json.loads(path.read_text())
        if document.get("schemaVersion") == "console-component-events/v1" and isinstance(document.get("streams"), dict):
            return document["streams"]
    except (OSError, ValueError, AttributeError):
        pass
    return {}


def native_events(component, operator, observed, runner):
    namespace = component.namespace_template.replace("{operator}", operator)
    kind = {"deployment": "Deployment", "statefulset": "StatefulSet"}[component.kind]
    selector = f"involvedObject.kind={kind},involvedObject.name={component.name}"
    query = urlencode({"fieldSelector": selector, "limit": "40"})
    uri = f"/api/v1/namespaces/{quote(namespace, safe='')}/events?{query}"
    try:
        response = runner(["k3s", "kubectl", "--request-timeout=3s", "get", "--raw", uri])
        if response.returncode or len(response.stdout) > 128 * 1024:
            return None
        result = json.loads(response.stdout)
        if result.get("kind") != "EventList" or not isinstance(result.get("items"), list):
            return None
        entries = []
        for item in result["items"][:40]:
            subject = item["involvedObject"]
            if (subject.get("name"), subject.get("kind"), subject.get("namespace")) != (component.name, kind, namespace):
                continue
            code = NATIVE_CODES.get(item.get("reason"))
            series = item.get("series") or {}
            at = event_time(series.get("lastObservedTime") or item.get("lastTimestamp")
                            or item.get("eventTime") or item["metadata"].get("creationTimestamp"), observed)
            if code and at:
                entries.append({"at": at.isoformat(), "code": code, "source": "workload"})
        return entries
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return None


def collect(path: Path, *, policy, runtime, operator, runner):
    source = runtime["source"]
    observed = parse_timestamp(source["observedAt"], "observation timestamp")
    previous = retained_streams(path)
    streams = {}
    for component, observation in zip(policy.components, runtime["components"], strict=True):
        old = previous.get(component.id, {})
        old = old if isinstance(old, dict) else {}
        log = {}
        for event in old.get("events", []) if isinstance(old.get("events"), list) else []:
            if not isinstance(event, dict) or set(event) != {"at", "code", "source"}:
                continue
            codes = NATIVE_CODES if event["source"] == "workload" else OBSERVATION_CODES if event["source"] == "health" else {}
            if isinstance(event["code"], str) and event["code"] in codes.values() and event_time(event["at"], observed):
                log[(event["at"], event["code"], event["source"])] = event
        current = observation["runtime"]["state"]
        if current != old.get("health") or not any(row["source"] == "health" for row in log.values()):
            at = observed.isoformat()
            code = OBSERVATION_CODES[current]
            log[(at, code, "health")] = {"at": at, "code": code, "source": "health"}
        events = native_events(component, operator, observed, runner)
        for event in events or []:
            log[(event["at"], event["code"], event["source"])] = event
        streams[component.id] = {
            "health": current,
            "workloadEventsAvailable": events is not None,
            "events": sorted(log.values(), key=lambda event: event["at"], reverse=True)[:MAX_EVENTS],
        }
    write_private_json(path, {
        "schemaVersion": "console-component-events/v1",
        "observedAt": source["observedAt"],
        "validUntil": source["validUntil"],
        "streams": streams,
    })
