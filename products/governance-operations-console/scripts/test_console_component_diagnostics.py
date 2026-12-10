from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from console_component_diagnostics import collect


class ComponentDiagnosticsTests(unittest.TestCase):
    def test_scope_retention_and_redaction(self):
        component = SimpleNamespace(
            id="oos-api", namespace_template="test-{operator}", kind="deployment",
            name="workflow",
        )
        checked = datetime(2026, 12, 2, 4, tzinfo=UTC)
        now = checked.isoformat()
        scope = {"name": "workflow", "kind": "Deployment", "namespace": "test-operator"}
        native = {
            "kind": "EventList",
            "items": [
                {"involvedObject": scope, "lastTimestamp": now, "reason": "ScalingReplicaSet", "message": "secret stdout"},
                {"involvedObject": {**scope, "name": "another"}, "lastTimestamp": now, "reason": "SuccessfulCreate"},
                {"involvedObject": scope, "lastTimestamp": now, "reason": "private value"},
            ],
        }
        commands = []

        def run(command):
            commands.append(command)
            return CompletedProcess(command, 0, json.dumps(native), "")

        def runtime(when, state):
            return {
                "source": {"observedAt": when.isoformat(), "validUntil": (when + timedelta(minutes=2)).isoformat()},
                "components": [{"runtime": {"state": state}}],
            }

        with TemporaryDirectory() as directory:
            target = Path(directory) / "component-events.json"
            inputs = {"policy": SimpleNamespace(components=[component]), "operator": "operator"}
            collect(target, runtime=runtime(checked, "available"), runner=run, **inputs)
            self.assertIn("limit=40", commands[0][-1])
            self.assertIn("involvedObject.name%3Dworkflow", commands[0][-1])
            self.assertNotIn("secret", target.read_text())
            stream = json.loads(target.read_text())["streams"][component.id]
            self.assertTrue(stream["workloadEventsAvailable"])
            self.assertEqual({row["code"] for row in stream["events"]}, {"replicas-adjusted", "instances-ready"})

            def offline(command):
                return CompletedProcess(command, 1, "", "private error")

            collect(target, runtime=runtime(checked + timedelta(minutes=1), "degraded"), runner=offline, **inputs)
            self.assertNotIn("private error", target.read_text())
            stream = json.loads(target.read_text())["streams"][component.id]
            self.assertFalse(stream["workloadEventsAvailable"])
            self.assertEqual(stream["events"][0]["code"], "instances-partly-ready")
            self.assertIn("replicas-adjusted", {row["code"] for row in stream["events"]})

            collect(target, runtime=runtime(checked + timedelta(days=2), "available"), runner=offline, **inputs)
            stream = json.loads(target.read_text())["streams"][component.id]
            self.assertEqual([row["code"] for row in stream["events"]], ["instances-ready"])
