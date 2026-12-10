"""Publish the Console-safe part of the existing Platform startup journal."""
from contextlib import contextmanager
from datetime import UTC, datetime
import os
from pathlib import Path

from console_artifact_recovery import RecoveryDeferred, RecoveryError
from console_observation_refresh import paths
from console_runtime_observations import ObservationError, write_private_json

PHASES = {
    "prerequisites": "checking startup prerequisites",
    "integrity": "checking runtime artifact integrity",
    "repair": "recovering runtime artifacts",
    "models-and-workflows": "preparing model and workflow runtime",
    "services": "starting composition participants",
    "connections": "renewing scoped identities",
    "bindings": "checking consumed owner bindings",
    "frontend": "preparing and starting accepted frontend",
    "readiness": "verifying complete runtime readiness",
}
OUTCOMES = {"running", "ready", "deferred", "failed", "inspection-required"}


def projection_path(root):
    return paths(root)[0] / "startup.json"


def withdraw(root):
    try:
        projection_path(root).unlink(missing_ok=True)
    except OSError:
        print("Console startup: status projection could not be withdrawn", flush=True)


def process_generation():
    stat_line = Path("/proc/self/stat").read_text()
    return {
        "bootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "pid": os.getpid(),
        "startTicks": stat_line.rsplit(")", 1)[1].split()[19],
    }


class StartupLog:
    def __init__(self, root, operation):
        self.path = projection_path(root)
        self.operation = operation
        self.events = []
        self.generation = None

    def record(self, phase, outcome="running", *, at=None, revision=None):
        if phase not in PHASES or outcome not in OUTCOMES:
            raise ValueError("Unknown startup journal event")
        self.events.append({
            "at": at or datetime.now(UTC).isoformat(timespec="milliseconds"),
            "phase": phase,
            "outcome": outcome,
        })
        try:
            if self.generation is None:
                self.generation = process_generation()
            write_private_json(self.path, {
                "schemaVersion": "console-startup-log/v1",
                "authority": "platform-engineering",
                "operation": self.operation,
                "generation": self.generation,
                "release": revision if outcome == "ready" else None,
                "events": self.events,
            })
        except (OSError, ObservationError):
            # Startup acceptance is still performed by the lifecycle owner.
            print("Console startup: status projection could not be recorded", flush=True)

    def phase(self, phase):
        print(f"Console startup: {PHASES[phase]}", flush=True)
        self.record(phase)

    def finish(self, outcome, *, revision=None):
        self.record(self.events[-1]["phase"], outcome, revision=revision)


@contextmanager
def track(root, operation):
    journal = StartupLog(root, operation)
    journal.phase("prerequisites")
    try:
        yield journal
    except RecoveryDeferred:
        journal.finish("deferred")
        raise
    except RecoveryError:
        journal.finish("inspection-required")
        raise
    except Exception:
        journal.finish("failed")
        raise
