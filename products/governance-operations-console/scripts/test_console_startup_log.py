import json
import stat
import tempfile
import unittest
from pathlib import Path

from console_startup_log import projection_path, track
from console_artifact_recovery import RecoveryDeferred, RecoveryError


class StartupLogTests(unittest.TestCase):
    def test_emits_running_and_verified_events_to_private_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with track(root, "activate") as journal:
                journal.phase("integrity")
                self.assertEqual(json.loads(projection_path(root).read_text())["events"][-1]["outcome"], "running")
                journal.phase("readiness")
                journal.finish("ready", revision="a" * 40)
            path = projection_path(root)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            document = json.loads(path.read_text())
            self.assertEqual(document["release"], "a" * 40)
            self.assertEqual([event["phase"] for event in document["events"]],
                             ["prerequisites", "integrity", "readiness", "readiness"])

    def test_failure_publication_contains_only_bounded_outcomes(self):
        for error, outcome in (
            (RecoveryDeferred, "deferred"),
            (RecoveryError, "inspection-required"),
            (RuntimeError, "failed"),
        ):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with self.assertRaises(error), track(root, "activate"):
                    raise error("sentinel raw output /private/path")
                text = projection_path(root).read_text()
                self.assertNotIn("sentinel", text)
                self.assertEqual(json.loads(text)["events"][-1]["outcome"], outcome)
