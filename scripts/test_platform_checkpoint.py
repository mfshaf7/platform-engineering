import io
import json
import os
import sqlite3
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

import platform_checkpoint as b
import local_recovery as local
from restore_checkpoint_source import restore


class Checkpoint(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        state = patch.object(b, "STATE", self.root)
        state.start()
        self.addCleanup(state.stop)

    def test_intake_snapshots_only_committed_state_during_decision(self):
        src = self.root / "delivery-work-session-state"
        dst = self.root / "restored"
        store = src / "delivery-intake-requests"
        store.mkdir(parents=True, mode=0o700)
        (store / "locks").mkdir()
        (store / "locks" / "item.flock").touch()
        (src / "evidence").write_text("original")
        db = store / "requests.sqlite"
        db.touch(mode=0o600)
        live = sqlite3.connect(db)
        self.addCleanup(live.close)
        live.execute("CREATE TABLE requests(id, source, status, reviewer)")
        live.execute("INSERT INTO requests VALUES (1, 'proposal', 'pending', NULL)")
        live.commit()
        live.execute("UPDATE requests SET status='accepted', reviewer='operator'")
        self.assertTrue(Path(str(db) + "-journal").exists())
        b.tree(src, dst)
        live.commit()
        copy = dst / store.name / db.name
        self.assertEqual(list(copy.parent.iterdir()), [copy])
        self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
        self.assertEqual(copy.parent.stat().st_mode & 0o777, 0o700)
        restored = sqlite3.connect(copy)
        self.addCleanup(restored.close)
        self.assertEqual(restored.execute("SELECT * FROM requests").fetchall(), [(1, "proposal", "pending", None)])
        self.assertEqual((dst / "evidence").read_text(), "original")
        b.tree(src, self.root / "later")
        later = sqlite3.connect(self.root / "later" / store.name / db.name)
        self.addCleanup(later.close)
        self.assertEqual(later.execute("SELECT status, reviewer FROM requests").fetchone(), ("accepted", "operator"))

    def test_intake_refuses_damaged_or_redirected_source(self):
        src = self.root / "delivery-work-session-state"
        store = src / "delivery-intake-requests"
        store.mkdir(parents=True, mode=0o700)
        db = store / "requests.sqlite"
        db.write_bytes(b"invalid database")
        db.chmod(0o600)
        with self.assertRaises(sqlite3.DatabaseError):
            b.tree(src, self.root / "corrupt")
        db.unlink()
        db.symlink_to(self.root / "outside")
        with self.assertRaisesRegex(RuntimeError, "unsafe Intake"):
            b.tree(src, self.root / "redirected")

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



class CheckpointRecovery(unittest.TestCase):
    """Only recognize an independently reviewed, fully recovered Docker disk."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        for k in ("STATE", "BLOCKS", "EXT4", "UUIDS", "BOOT", "MOUNTS"):
            ctx = patch.object(b, k, root/k)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.addCleanup(os.umask, os.umask(0o077))
        b.BOOT.write_text('this boot')
        b.MOUNTS.write_text('1 2 7:3 / /mnt/wsl/docker-desktop/cli-tools ro - iso9660 /dev/loop3 ro')
        b.STATE.mkdir()
        b.UUIDS.mkdir()
        self.uuid = '22340000-1111-2222-3333-444444444444'
        for path, value in {
            b.BLOCKS/'sdj/ro': '0', b.BLOCKS/'loop3/ro': '1',
            b.BLOCKS/'loop3/loop/backing_file':
            '/mnt/docker-desktop-disk/isocache/entries/docker-wsl-cli.iso/' + '2'*64,
            b.EXT4/'sdj/errors_count': '0', b.EXT4/'sda/errors_count': '0'
        }.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        (b.UUIDS/self.uuid).symlink_to(b.BLOCKS/'sdj')
        self.log = f"""[1.000] device offline error, dev sdh, sector 0 op 0x1:(WRITE) flags 0
[1.001] Aborting journal on device sdh-8.
[1.002] Buffer I/O error on dev sdh, logical block 8, lost sync page write
[1.003] JBD2: I/O error when updating journal superblock for sdh-8.
[1.004] I/O error, dev loop3, sector 5 op 0x0:(READ) flags 0
[6.717] EXT4-fs (sdh): unmounting filesystem {self.uuid}.
[6.818] EXT4-fs (sdj): recovery complete
[6.889] EXT4-fs (sdj): mounted filesystem {self.uuid} r/w with ordered data mode
[6.890] loop3: detected capacity change from 0 to 23
"""
        self.receipt = b.STATE/'reviewed-docker-recovery'

    def confirm(self):
        with patch.object(b, 'run', return_value=self.log.encode()):
            b.review_recovery('resume-docker-recovery', [b.reviewed_incident(self.log)])

    def test_exact_acknowledgement_and_only_for_checkpoints(self):
        b.check_kernel("healthy")
        with self.assertRaisesRegex(RuntimeError, "paused"):
            b.check_kernel(self.log, checkpoint=True)
        with patch.object(b, "run", return_value=self.log.encode()):
            with self.assertRaisesRegex(RuntimeError, "incident changed"):
                b.review_recovery('resume-docker-recovery', ['stale'])
        self.assertFalse(self.receipt.exists())
        self.confirm()
        b.check_kernel(self.log + "unrelated information", checkpoint=True)
        with self.assertRaisesRegex(RuntimeError, "paused"):
            b.check_kernel(self.log)
        with self.assertRaisesRegex(RuntimeError, "paused"):
            b.check_kernel(self.log.replace('[1.001]', '[1.111]'), checkpoint=True)
        b.BOOT.write_text('another boot')
        with self.assertRaisesRegex(RuntimeError, "paused"):
            b.check_kernel(self.log, checkpoint=True)

    def test_unrelated_fault_before_or_after_recovery_blocks_capture(self):
        self.confirm()
        for error in ('segfault', 'I/O error, dev sda', 'general protection fault',
                      'EXT4-fs error', 'Out of memory', 'hardware error', 'BUG: new'):
            with self.subTest(error=error):
                for raw in (self.log + error, error + '\n' + self.log):
                    with self.assertRaisesRegex(RuntimeError, 'paused'):
                        b.check_kernel(raw, checkpoint=True)
        with patch.object(b,'run',return_value=(self.log+'segfault').encode()), \
                patch.object(b,'restic') as write, self.assertRaisesRegex(RuntimeError,'paused'):
            b.tick({}, {}, 'tick')
        write.assert_not_called()

    def test_requires_complete_evidence_and_current_healthy_devices(self):
        self.confirm()
        for wrong in (self.log.replace('r/w ', 'r/o '), self.log.replace('recovery complete', 'waiting'),
                      self.log.replace('loop3: detected', 'loop4: detected'),
                      self.log.replace('sdh): unmounting', 'sdz): unmounting'),
                      self.log.replace('mounted filesystem '+self.uuid+' r/w', 'mounted filesystem other r/w')):
            with self.assertRaisesRegex(RuntimeError, 'paused'):
                b.check_kernel(wrong, checkpoint=True)
        for path, bad in ((b.BLOCKS/'loop3/ro', '0'), (b.BLOCKS/'sdj/ro','1'),
                          (b.BLOCKS/'loop3/loop/backing_file','/other/cli.iso'),
                          (b.EXT4/'sda/errors_count','1'), (b.EXT4/'sdj/errors_count','1')):
            with self.subTest(path=path):
                previous = path.read_text()
                path.write_text(bad)
                with self.assertRaisesRegex(RuntimeError, 'paused'):
                    b.check_kernel(self.log, checkpoint=True)
                path.write_text(previous)
        with patch.object(b, 'MOUNTS', b.STATE/'absent'):
            with self.assertRaisesRegex(RuntimeError, 'device evidence unavailable'):
                b.check_kernel(self.log, checkpoint=True)
        (b.BLOCKS/'sdh').mkdir()
        with self.assertRaisesRegex(RuntimeError, 'paused'):
            b.check_kernel(self.log, checkpoint=True)


class VolumeExport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.storage = self.root/"store"
        self.storage.mkdir()
        self.enterContext(patch.object(local, 'STORAGE', self.storage))
        # The build host need not have the root installation or any substitute
        # system binary with the same owner and mode. Exercise the real guards.
        self.client = Mock(spec=Path)
        self.client.lstat.return_value = os.stat_result((0o100644, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        self.enterContext(patch.object(b, "CLIENT", self.client))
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

    def test_unsafe_client_cannot_export(self):
        for uid, mode in ((1000, 0o100644), (0, 0o100664), (0, 0o100646), (0, 0o120777), (0, 0o040755)):
            with self.subTest(uid=uid, mode=mode), patch.object(b, "run") as run:
                self.client.lstat.return_value = os.stat_result((mode, 0, 0, 1, uid, 0, 0, 0, 0, 0))
                with self.assertRaisesRegex(RuntimeError, "unsafe local recovery client"):
                    b.export_volumes(self.c, self.plan, self.root)
                run.assert_not_called()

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
            if cmd[0] == "/usr/bin/python3":
                calls.append(cmd)
                self.assertEqual(cmd[:4], ("/usr/bin/python3", "-IB", b.CLIENT, "--export"))
                cmd = local.volume_command(list(self.plan), cmd[4])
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
            exports = []
            def simulate(*cmd, **options):
                if cmd[0] == "kubectl":
                    return json.dumps(dict(items=self.pvs if cmd[2] == "pv" else [])).encode()
                if cmd[0] == "/usr/bin/python3":
                    exports.append(cmd)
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
                self.assertEqual(len(exports), 1)
                restic.assert_not_called()
                self.assertEqual(state, {"deployment": "last-verified"})
                self.assertFalse((Path(stage)/"data/inventory.json").exists())


if __name__ == "__main__":
    unittest.main()
