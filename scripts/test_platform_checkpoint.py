import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import platform_checkpoint as b
from restore_checkpoint_source import restore


class Checkpoint(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        state = patch.object(b, "STATE", self.root)
        state.start()
        self.addCleanup(state.stop)

    def test_recovery_layout_and_report(self):
        roots = [self.root/name for name in ("primary","mirror")]
        repos = [p/"Backups/Automatic" for p in roots]
        for root,repo in zip(roots, repos):
            (root/"System/Logs").mkdir(parents=True)
            repo.mkdir(parents=True)
            (repo/"config").write_text(root.name)
        config = dict(repos=list(map(str, repos)), identities=[b.sha(r/"config") for r in repos])
        now = int(b.time.time())
        state = dict(history={"one":dict(kind="full", at=now, id="primary-hash", mirror="mirror-hash")},
                     times=dict(work=now, data=now, full=now), upstream="checked today")
        (roots[0]/"Archive").mkdir()
        b.status(config, state, "Last check succeeded")
        self.assertIn('href="Archive/"', (roots[0]/"START-HERE.html").read_text())
        mirror = (roots[1]/"START-HERE.html").read_text()
        self.assertNotIn("Previous backups", mirror)
        self.assertIn('href="Recovery-Tools/"', mirror)
        (roots[0]/"Archive").rmdir()
        b.status(config, state, "Last check succeeded")
        for root in roots:
            self.assertFalse((root/"Archive").exists())
            self.assertNotIn('href="Archive/"', (root/"START-HERE.html").read_text())
            self.assertTrue((root/"System/Logs/AUTOMATIC-STATUS.txt").exists())
            self.assertEqual(list((root/"Backups").iterdir()), [root/"Backups/Automatic"])
            page = (root/"START-HERE.html").read_text()
            self.assertIn(root.name+"-hash", page)
            self.assertIn("Last check passed", page)
            self.assertIn("Report out of date", page)
            self.assertIn("Recovery-Tools/RESTORE.txt", page)
        (repos[0]/"config").write_text("other")
        b.status(config, state, "Deferred or failed  <sensitive>")
        self.assertIn("Last check passed", (roots[0]/"START-HERE.html").read_text())
        page = (roots[1]/"START-HERE.html").read_text()
        self.assertNotIn("Last check passed", page)
        self.assertNotIn("sensitive", page)
        self.assertNotIn("primary-hash", page)
        self.assertIn("Backup overdue", b.recovery_page(state, "Last check succeeded", 0, now+7201))
        self.assertIn("Remote check pending", b.recovery_page(dict(state,upstream="offline"),
                      "Last check succeeded", 0, now))
        state["history"]["one"].pop("mirror")
        self.assertIn("Awaiting backup", b.recovery_page(state, "Last check succeeded", 1, now))

    def test_existing_layout_remains_usable(self):
        store = self.root/"05-Automatic"
        store.mkdir()
        (store/"config").write_text("existing")
        b.status(dict(repos=[str(store)],identities=[b.sha(store/"config")]),
                 dict(history={},times={}), "Verification pending")
        self.assertIn("pending", (self.root/"AUTOMATIC-STATUS.txt").read_text())
        self.assertFalse((self.root/"START-HERE.html").exists())

    def test_schedule(self):
        state = {"times": {"work": 100, "data": 100, "full": 100}, "deployment": "a"}
        for seconds, expected in ((800, None), (900, "work"), (3600, "data"), (86400, "full")):
            self.assertEqual(b.choose(100+seconds, state, False, "a", True), expected)
        self.assertEqual(b.choose(105, state, False, "b", True), "after-deploy")
        self.assertEqual(b.choose(105, state, True, None, False), "merge")
        self.assertEqual(b.choose(90001, state, False, None, False), "work")

    def test_verified_retention(self):
        rows = [{"id": i, "kind": "full", "at": 1700000000+86400*i} for i in range(60)]
        self.assertEqual(b.retain(rows, True), {58,59})
        self.assertTrue(set(range(53,60)) <= b.retain(rows, False))
        self.assertGreaterEqual(len(b.retain(rows, False)), 9)

    def test_completion_and_rollback_have_distinct_slots(self):
        rows = [dict(kind=kind, at=i, id=i) for i, kind in enumerate(
            ["before-deploy", "after-deploy", "after-deploy"])]
        self.assertEqual(b.retain(rows, True), {0, 2})
        rows.append(dict(kind="before-deploy", at=3, id=3))
        self.assertEqual(b.retain(rows, True), {2, 3})
        self.assertEqual(b.retain(rows[:1], True), {0})
        rows.extend(dict(kind="after-deploy", at=i, id=i) for i in range(4, 20))
        self.assertTrue({3, 19} <= b.retain(rows, False))
        self.assertEqual(b.retain(rows, True), {3, 19})

    def test_hook_precedes_fallback_even_when_daily_due(self):
        state = dict(times={}, deployment="old")
        self.assertEqual(b.choose(100000, state, False, "new", True), "after-deploy")
        self.assertTrue(b.wait_for_deploy_hook(state, "new", 100000))
        self.assertTrue(b.wait_for_deploy_hook(state, "new", 100119))
        self.assertFalse(b.wait_for_deploy_hook(state, "new", 100120))
        self.assertTrue(b.wait_for_deploy_hook(state, "next", 100121))
        self.assertFalse(b.wait_for_deploy_hook(state, "next", 100090))  # Clock rollback fails open to capture.

    def test_missing_never_propagates(self):
        state = {"history": {i:dict(id=i, mirror=i+9, kind="full", at=i) for i in range(3)}}
        with patch.object(b, "snapshots", return_value=[]), patch.object(b, "restic") as cmd:
            with self.assertRaisesRegex(RuntimeError, "missing backup"):
                b.rotate({},state)
            cmd.assert_not_called()

    def test_interrupted_mirror(self):
        state = dict(history={}, times={})
        state["pending"] = item = dict(id="primary", kind="work", at=70)
        with patch.object(b, "verify", side_effect=RuntimeError("corrupt")), patch.object(b, "restic") as cmd:
            with self.assertRaises(RuntimeError):
                b.complete({}, item, state, self.root)
            cmd.assert_not_called()
            self.assertIn("pending", state)
        with patch.object(b, "verify") as verify, patch.object(b, "restic") as cmd, patch.object(
                b,"snapshots",return_value=[dict(original="primary",id="mirror")]):
            b.complete({},item,state,self.root)
            self.assertEqual(verify.call_count,2)
            cmd.assert_not_called()
            self.assertNotIn("pending",state)

    def test_hook(self):
        b.save(self.root/"config.json",dict(sources={"demo":"url"}))
        (self.root/"events").mkdir()
        for phase in ["aborted","prepared","committed"]:
            with patch("sys.stdin",io.StringIO("a"*40+" "+"b"*40+" refs/heads/main\n")):
                b.notify("demo",phase)
            self.assertEqual(len(b.queued()), int(phase=="committed"))

    def test_restore_overlay(self):
        repo = self.root/"repo"
        repo.mkdir()
        def git(*args):
            return b.git(repo,*args)
        git("init","-b","main")
        for f in ["edit","gone","index-only"]:
            (repo/f).write_text("base")
        git("add",".")
        git("-c","user.name=Test","-c","user.email=test@example.invalid","commit","-m","base")
        for f in ["edit","index-only"]:
            (repo/f).write_text("staged")
        git("add",".")
        (repo/"edit").write_text("working")
        (repo/"index-only").write_text("base")
        (repo/"gone").unlink()
        (repo/"new file").write_bytes(b"\x00data")
        (repo/"link").symlink_to("edit")
        dest = self.root/"snapshot"
        dest.mkdir()
        info = b.changes(repo,dest/"main")
        b.pack(repo,{info["head"]},dest/"history.pack")
        b.save(dest/"worktrees.json",dict(trees=dict(main=info),included=[info["head"]]))
        out = self.root/"new"
        restore(dest,"main",out)
        for args in [["status","--porcelain"],["diff","--cached"],["diff"]]:
            self.assertEqual(b.git(out,*args),git(*args))
        self.assertEqual((out/"new file").read_bytes(),b"\x00data")
        self.assertEqual(os.readlink(out/"link"),"edit")
        with self.assertRaises(ValueError):
            restore(dest,"main",out)


if __name__ == "__main__":
    unittest.main()
