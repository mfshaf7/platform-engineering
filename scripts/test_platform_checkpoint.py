import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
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
            with self.assertRaisesRegex(RuntimeError, "corrupt"):
                b.complete({}, item, state, self.root)
            cmd.assert_not_called()
            self.assertIn("pending", state)
        with patch.object(b, "verify") as verify, patch.object(b, "restic") as cmd, patch.object(
                b,"snapshots",return_value=[dict(original="primary",id="mirror")]):
            b.complete({},item,state,self.root)
            self.assertEqual(verify.call_count,2)
            cmd.assert_not_called()
            self.assertNotIn("pending",state)

    def test_notify_only_after_new_verified_deployment_and_matching_install(self):
        state = dict(history={}, times={})
        item = dict(id="primary", kind="after-deploy", at=100, deployment="active")
        state["pending"] = item
        with patch.object(b, "verify", side_effect=[None, RuntimeError("missing mirror")]), \
             patch.object(b, "snapshots", return_value=[dict(original="primary", id="mirror")]):
            with self.assertRaisesRegex(RuntimeError, "missing mirror"):
                b.complete({}, item, state, self.root)
        self.assertNotIn("last_verified_deployment", state)
        with patch.object(b, "verify"), patch.object(b, "snapshots", return_value=[
                dict(original="primary", id="mirror")]):
            b.complete({}, item, state, self.root)
        with patch.object(b, "HOME", self.root), patch.object(b, "run") as run:
            unit = self.root / ".config/systemd/user/platform-dev-storage.service"
            unit.parent.mkdir(parents=True)
            unit.write_text("# Platform dev storage v1\n")
            b.notify_storage(None, state)
            unit.write_text("# Platform dev storage v2\n")
            b.notify_storage("primary", state)
            run.assert_not_called()
            b.notify_storage(None, state)
            run.assert_called_once_with("systemctl", "--user", "start", "--no-block",
                                        unit.name, timeout=10)
            run.side_effect = RuntimeError("unit unavailable")
            with patch("sys.stderr", new_callable=io.StringIO) as report:
                b.notify_storage(None, state)
                self.assertIn("deferred", report.getvalue())
            self.assertEqual(state["last_verified_deployment"], "primary")

    def test_old_job_prefix_is_not_a_release(self):
        scratch = self.root / "scratch"
        scratch.mkdir(mode=0o700)
        job = scratch / "job-abcdefgh"
        job.mkdir()
        (job / "data").write_text("unverified")
        with patch.object(b, "healthy"), patch.object(b, "restic", side_effect=RuntimeError("stop")), \
                patch("sys.stderr", new_callable=io.StringIO) as report:
            with self.assertRaisesRegex(RuntimeError, "stop"):
                b.tick({}, {}, "tick")
            self.assertIn("private review", report.getvalue())
        self.assertEqual((job / "data").read_text(), "unverified")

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
        with self.assertRaisesRegex(ValueError, "destination must be new"):
            restore(dest,"main",out)


class VolumeExport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.storage = self.root/"store"
        self.storage.mkdir()
        self.enterContext(patch.object(b, "VOLUME_ROOT", str(self.storage)))
        self.c = dict(distro="Test", db={}, volumes=[])
        self.pvs = []
        for n in range(9):
            ns, claim = "demo", f"files-{n}"
            if n == 8:
                ns, claim = "large-" + "a"*40, "files-" + "b"*48 + ".lock"
            volume = self.storage/("pvc-" + str(n)*36 + "_" + ns + "_" + claim)
            volume.mkdir()
            self.c["volumes"].append([ns, claim])
            self.pvs.append(dict(status=dict(phase="Bound"), spec=dict(
                claimRef=dict(namespace=ns, name=claim), local=dict(path=str(volume)))))
        self.plan = b.volume_plan(self.c, [], self.pvs)

    def test_nine_exports_one_call_and_independent_restores(self):
        def contents(path):
            with tarfile.open(path) as archive:
                return {item.name: (item.type, item.mode, item.mtime, item.uid, item.gid,
                                    archive.extractfile(item).read() if item.isfile() else None)
                        for item in archive}

        for i, root in enumerate(self.plan):
            if i == 7:
                continue  # An empty volume must still have a restorable root.
            for name in ("a file", "nested/"+("x"*170), "ignore.lock", "dir/a.lock",
                         "model-management/logins/id", ".minio.sys/tmp/x", ".minio.sys/multipart/x",
                         "nested/model-management/logins/keep", ".minio.sys/tmp-other/log"):
                path = self.storage/root/name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(bytes([i])*513)
                path.chmod(0o640)
        (self.storage/"unrelated").mkdir()
        (self.storage/"unrelated"/"secret").touch()
        calls = []
        real_run = b.run

        def local_run(*cmd, **kw):
            if cmd[0] == b.WSL:
                calls.append(cmd)
                self.assertEqual(cmd[:7], (b.WSL, "-d", "Test", "-u", "root", "--exec", "/usr/bin/tar"))
                self.assertEqual(cmd[cmd.index("--")+1:], tuple(self.plan))
                cmd = cmd[6:]  # Run the same tar as the test user.
            return real_run(*cmd, **kw)

        with patch.object(b, "run", local_run):
            b.export_volumes(self.c, self.plan, self.root)
        self.assertEqual(len(calls), 1)
        for root, entry in self.plan.items():
            archive = self.root/entry["file"]
            reference = self.root/"reference.tgz"
            real_run("/usr/bin/tar", "-C", self.storage/root, "--one-file-system", "--exclude=*.lock",
                     "--exclude=./model-management/logins", "--exclude=./.minio.sys/tmp",
                     "--exclude=./.minio.sys/multipart", "-czf", reference, ".")
            self.assertEqual(contents(archive), contents(reference))
            restored = self.root/root
            restored.mkdir()
            real_run("/usr/bin/tar", "-xzf", archive, "-C", restored)
            self.assertEqual({p.relative_to(restored).as_posix(): p.read_bytes()
                              for p in restored.rglob("*") if p.is_file()},
                             {name[2:]: attrs[-1] for name, attrs in contents(reference).items()
                              if attrs[-1] is not None})

    def test_invalid_volume_never_starts_export(self):
        unlisted = [dict(metadata=dict(namespace="demo"), spec=dict(
            volumes=[dict(persistentVolumeClaim=dict(claimName="new"))]))]
        for pods, pvs, reason in [
            (unlisted, self.pvs, "needs backup enrollment"),
            ([], self.pvs[:-1], "invalid or missing local volume"),
            ([], self.pvs + self.pvs[-1:], "invalid or missing local volume"),
        ]:
            with self.assertRaisesRegex(RuntimeError, reason):
                b.volume_plan(self.c, pods, pvs)
        with self.assertRaisesRegex(RuntimeError, "duplicate volume enrollment"):
            b.volume_plan(dict(self.c, volumes=self.c["volumes"]*2), [], self.pvs)
        self.pvs[-1]["spec"]["local"]["path"] += "/../elsewhere"
        with self.assertRaisesRegex(RuntimeError, "invalid or missing local volume"):
            b.volume_plan(self.c, [], self.pvs)
        with patch.object(b, "run") as call:
            b.export_volumes(self.c, {}, self.root)
            call.assert_not_called()

    def test_bad_stream_never_publishes_or_replaces_prior_snapshot(self):
        def batch(names):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT) as out:
                for name in names:
                    member = tarfile.TarInfo(name)
                    member.type = tarfile.SYMTYPE if name.endswith("/link") else tarfile.DIRTYPE
                    out.addfile(member)
            return buf.getvalue()

        roots = list(self.plan)
        valid = batch(roots)
        inputs = [None, valid[:-4], valid+b"corrupt", batch(roots[:-1]), batch(roots[::-1]),
                  batch(roots+[roots[-1]]), batch(roots+["other"]), batch(roots+[roots[-1]+"/link"]),
                  batch(roots+[roots[-1]+"/../outside"]), b.gzip.compress(b.gzip.decompress(valid)[:512*9])]
        for data in inputs:
            def simulate(*cmd, **options):
                if cmd[0] == "kubectl":
                    return json.dumps(dict(items=self.pvs if cmd[2] == "pv" else [])).encode()
                if cmd[0] == b.WSL:
                    if data is None:
                        raise RuntimeError("transfer interrupted")
                    options["out"].write(data)
                else:
                    self.assertEqual(cmd[0], "gzip")

            state = {"deployment": "last-verified"}
            with (
                self.subTest(case=inputs.index(data)),
                tempfile.TemporaryDirectory(dir=self.root) as stage,
                patch.object(b, "healthy"),
                patch.object(b, "deployment", return_value="active"),
                patch.object(b, "capture_pg", return_value=[]),
                patch.object(b, "run", simulate),
                patch.object(b, "restic") as restic,
            ):
                with self.assertRaises((RuntimeError, EOFError, OSError, tarfile.TarError)):
                    b.publish(self.c, state, Path(stage), "data", {}, "test")
                restic.assert_not_called()
                self.assertEqual(state, {"deployment": "last-verified"})
                self.assertFalse((Path(stage)/"data/inventory.json").exists())


if __name__ == "__main__":
    unittest.main()
