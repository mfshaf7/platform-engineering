import io
import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] /
                       "products/governance-operations-console/scripts"))
import console_frontend_artifact as build
import dev_storage as host
import dev_storage_images as image
import runtime_artifact_integrity as integrity


class Retention(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(id='sha256:'+str(n)*64, pinned=False,
                          repoTags=['ghcr.io/mfshaf7/governed-ai-runtime:sha-'+str(n)*7],
                          repoDigests=['ghcr.io/mfshaf7/governed-ai-runtime@sha256:'+str(n+4)*64])
                     for n in range(1, 5)]
        self.ages = {r['id']: i for i, r in enumerate(self.rows)}

    def plan(self, refs='', pins=()):
        return image.candidates(self.rows, refs, pins, self.ages, 20*image.DAY)

    def test_live_stopped_rollback_tag_and_release_exclusions(self):
        one, two, three, four = self.rows
        self.assertEqual(set(self.plan()), {one['id'], two['id']})
        for ref in (one['id'], one['repoTags'][0], one['repoDigests'][0]):
            self.assertFalse(self.plan(ref, {two['repoDigests'][0].split('@')[1]}))
        self.ages[one['id']] = 19*image.DAY
        self.assertNotIn(one['id'], self.plan())
        two['pinned'] = True
        self.assertNotIn(two['id'], self.plan())

    def test_ambiguous_local_custom_and_unknown_images(self):
        a,b,c,d = self.rows
        a['repoDigests'] *= 2
        b['repoTags'].append('local/keep:stable')
        c['repoDigests'] = []
        d['repoDigests'][0] = d['repoDigests'][0].replace('mfshaf7','foreign')
        self.assertFalse(self.plan())

    def test_activity_detects_open_files_without_holding_every_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            self.assertFalse(host.mounted_or_busy(path))
            with (path/'active').open('x'):
                self.assertTrue(host.mounted_or_busy(path))
            self.assertFalse(host.mounted_or_busy(path))

    def test_exact_job_and_no_other_worktree_or_sibling(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(host, 'mounted_or_busy', return_value=False):
            root = Path(tmp)
            other = root/'scratch/job-abcdefgh'
            other.mkdir(mode=0o700, parents=True)
            (root/'.worktrees/empty').mkdir(parents=True)
            job = root/'scratch/job-12345678'
            job.mkdir(mode=0o700)
            marker = job/'released'
            marker.write_text(job.name)
            with patch.object(host, 'STATE', root), patch.object(host,'PROJECTS',root):
                with self.assertRaisesRegex(RuntimeError,'recent'):
                    host.released_job(job.name, True)
                with patch.object(host.time,'time',return_value=host.time.time()+5*host.DAY):
                    for bad in ['job-../bad', '../other', 'job-*']:
                        with self.assertRaisesRegex(RuntimeError, 'expected one job identifier'):
                            host.released_job(bad, True)
                    with self.assertRaisesRegex(RuntimeError, 'release missing'):
                        host.released_job(other.name, True)
                    for name in ('.git', '.env', 'link'):
                        path = job / name
                        if name == 'link':
                            path.symlink_to(other)
                        else:
                            path.write_text("new work")
                        # Mark the folder after the file exists to exercise the content rule.
                        marker.write_text(job.name)
                        with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'linked or unclassified'):
                            host.released_job(job.name, True)
                        self.assertTrue(path.exists())
                        path.unlink()
                    marker.write_text(job.name)
                    later = job / 'later'
                    later.write_text("new work")
                    os.utime(later, (1, 1))
                    with self.assertRaisesRegex(RuntimeError, 'changed after release|changed, linked'):
                        host.released_job(job.name, True)
                    self.assertEqual(later.read_text(), "new work")
                    later.unlink()
                    marker.write_text(job.name)
                    self.assertEqual(host.released_job(job.name, False), {'eligible': job.name})
                    self.assertTrue(job.exists())
                    self.assertEqual(host.released_job(job.name, True), {'removed': job.name})
                    self.assertEqual(host.released_job(job.name, True), {'absent': job.name})
                    self.assertTrue(other.exists() and (root/'.worktrees/empty').exists())

    def test_renewal_busy_releases_locks_before_bounded_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            storage, backup, runtime = home/'storage', home/'backup', home/'runtime'
            for path in (storage, backup, runtime/'provider'):
                path.mkdir(mode=0o700, parents=True)
            with patch.multiple(host, HOME=home, STATE=storage, RUNTIME=runtime), \
                 patch.object(host.backup, 'STATE', backup), patch.object(host, 'maintain',return_value={}) as effect, \
                 patch.object(host.time, 'sleep') as sleep, patch.object(sys,'argv',['test','completed']), \
                 patch.object(host.os,'umask'), patch.object(host.os,'getuid',return_value=storage.stat().st_uid), \
                 patch('sys.stdout',new_callable=io.StringIO) as output, (runtime/'verify-operating.lock').open('a') as held:
                host.fcntl.flock(held, host.fcntl.LOCK_EX)
                def free_backup(_):
                    for root in (storage,backup):
                        with (root/'lock').open('a') as f:
                            host.fcntl.flock(f,host.fcntl.LOCK_EX | host.fcntl.LOCK_NB)
                sleep.side_effect = free_backup
                host.main()
                self.assertEqual(sleep.call_count,2)
                effect.assert_not_called()
                self.assertIn('verify-operating.lock',output.getvalue())
                host.fcntl.flock(held,host.fcntl.LOCK_UN)
                host.main()
                effect.assert_called_once_with('completed',None)

    def test_first_install_requires_verified_event(self):
        with patch.object(host,'guard',return_value={'deployment':'prior'}), \
                patch.object(host,'frontend') as effect:
            self.assertIn('deferred',host.maintain('completed'))
            effect.assert_not_called()

    def test_retired_global_commands_cannot_reach_cleanup(self):
        for action in ('tick', 'apply'):
            with self.subTest(action=action), patch.object(sys, 'argv', ['dev_storage.py', action]), \
                    patch.object(sys, 'stderr', io.StringIO()) as errors, \
                    patch.object(host, 'maintain') as effect:
                with self.assertRaises(SystemExit) as rejected:
                    host.main()
                self.assertEqual(rejected.exception.code, 2)
                self.assertIn('invalid choice', errors.getvalue())
                effect.assert_not_called()

    def test_automatic_action_never_prunes_shared_caches_or_scratch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(host, 'STATE', Path(tmp)), \
             patch.object(host, 'images') as images, patch.object(host,'released_job') as scratch, \
             patch.object(host, 'frontend', return_value={}) as frontend, \
             patch.object(host.sp, 'Popen', side_effect=AssertionError('unexpected command')) as command, \
             patch.object(host, 'guard', side_effect=RuntimeError('busy')):
            with self.assertRaisesRegex(RuntimeError, 'busy'):
                host.maintain('completed')
            key = 'a'*64
            row = dict(id=key, deployment='current', at=10, kind='after-deploy')
            state = dict(deployment='current', times={'after-deploy':10},
                         last_verified_deployment=key, history={key:row})
            with patch.object(host, 'guard', return_value=state):
                with self.assertRaisesRegex(RuntimeError, 'mismatch'):
                    host.maintain('completed')
                row['mirror'] = 'b'*64
                row['kind'] = 'full'
                with self.assertRaisesRegex(RuntimeError, 'mismatch'):
                    host.maintain('completed')
                row['kind'] = 'after-deploy'
                host.maintain('completed')
                host.save(Path(tmp)/'serving.json', dict(checkpoint=key))
                self.assertIn('already_processed',host.maintain('completed'))
                frontend.assert_called_once_with(True, key)
                images.assert_not_called()
                scratch.assert_not_called()
                command.assert_not_called()


class ImageRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.attempt = self.root/'dev-storage-removal.json'
        self.key = 'sha256:'+'a'*64
        self.digest = 'sha256:'+'b'*64
        self.repo = 'ghcr.io/mfshaf7/openclaw-gateway'
        self.ref = self.repo+'@'+self.digest
        self.tag = self.repo+':sha-abcdef0'
        self.names = [self.key, self.ref, self.tag]
        self.row = dict(id=self.key, repoTags=[self.tag],repoDigests=[self.ref], pinned=False)
        self.keep = dict(id='sha256:'+'e'*64,repoTags=[],repoDigests=[])
        self.aliases = {self.keep['id']: 'sha256:'+'f'*64}
        for context in (patch.object(image,'STATE',self.root), patch('sys.stdout',new_callable=io.StringIO)):
            context.start()
            self.addCleanup(context.stop)

    def test_both_inventories_must_agree(self):
        record = dict(key=self.key,ref=self.ref,names=self.names)
        self.assertTrue(image.absent(record,[self.keep],self.aliases))
        for rows, aliases in [
                ([],self.aliases), ([self.keep],{}), ([self.keep,self.row],self.aliases),
                ([self.keep],{'different': self.digest}), ([self.keep],{self.tag:'different'}),
                ([dict(self.keep,repoTags=[self.tag])],self.aliases)]:
            self.assertFalse(image.absent(record,rows,aliases))
        names = dict.fromkeys(self.names,self.digest)
        with patch.object(image, 'inventory', return_value=([self.row],names)):
            self.assertEqual(image.exact_aliases(self.key,self.ref),sorted(self.names))
            names['foreign:alias'] = self.digest
            self.assertIsNone(image.exact_aliases(self.key,self.ref))

    def test_real_runner_table_format_and_truncation(self):
        cri = json.dumps(dict(images=[self.row])).encode()
        header = 'REF TYPE DIGEST SIZE PLATFORMS LABELS\n'
        row = f'{self.key} type {self.digest} 1KiB linux/amd64 -\n'
        with patch.object(image,'native',side_effect=[cri,(header+row).encode()]):
            self.assertEqual(image.inventory()[1],{self.key:self.digest})
        for data, reason in [
            ('', 'missing image inventory'),
            (header, 'invalid inventory'),
            (header + 'truncated', 'incomplete or ambiguous'),
            (header + row + row, 'incomplete or ambiguous'),
        ]:
            with self.subTest(data=data), patch.object(image, 'native', side_effect=[cri, data.encode()]):
                with self.assertRaisesRegex(RuntimeError, reason):
                    image.inventory()

    def test_timeout_after_actual_removal(self):
        with patch.object(image,'native',side_effect=subprocess.TimeoutExpired('crictl',45)) as remove, \
                patch.object(image,'inventory',return_value=([self.keep],self.aliases)):
            image.retire(integrity,self.attempt,self.key,self.ref,self.names)
            remove.assert_called_once_with('crictl','rmi',self.key)
        self.assertEqual(host.read(self.attempt)['phase'],'confirmed')

    def test_unresolved_timeout_or_interruption_only_reconciles(self):
        with patch.object(image,'native',side_effect=subprocess.CalledProcessError(1,'crictl')) as remove, \
                patch.object(image,'inventory',return_value=([self.row],self.aliases)) as snapshot, \
                patch.object(image,'scan') as scan:
            with self.assertRaisesRegex(RuntimeError,'unresolved'):
                image.retire(integrity,self.attempt,self.key,self.ref,self.names)
            before = self.attempt.read_bytes()
            image.batch(integrity,set(),False)
            self.assertEqual(self.attempt.read_bytes(),before)
            with self.assertRaisesRegex(RuntimeError,'unresolved'):
                image.batch(integrity,set(),True)
            snapshot.return_value = ([self.keep],self.aliases)
            image.batch(integrity,set(),True)
            self.assertEqual(host.read(self.attempt)['phase'],'confirmed')
            scan.assert_not_called()
            remove.assert_called_once()

    def test_registry_index_requires_single_linux_amd64_config(self):
        variant = dict(digest=self.digest,platform=dict(architecture='amd64',os='linux'))
        responses = iter([dict(manifests=[variant]),dict(config=dict(digest=self.key)),
                          dict(manifests=[variant,variant])])
        def reply(ref,digest,dest,manifest):
            self.assertTrue(manifest)
            dest.write_text(json.dumps(next(responses)))
        with patch.object(integrity,'registry_blob',side_effect=reply):
            self.assertEqual(image.published_config(integrity,self.ref,self.root),self.key)
            self.assertIsNone(image.published_config(integrity,self.ref,self.root))

    def test_manifest_mismatch_references_and_alias_changes_preserve_image(self):
        for config, new_scan, aliases in [(None,{self.key:self.ref},self.names),
                                        (self.key,{},self.names),(self.key,{self.key:self.ref},None)]:
            with patch.object(image,'scan',side_effect=[{self.key:self.ref},new_scan]), \
                 patch.object(image,'published_config',return_value=config), \
                 patch.object(image,'exact_aliases',side_effect=[self.names,aliases]), \
                 patch.object(image,'retire') as remove:
                image.batch(integrity,set(),True)
                remove.assert_not_called()

    def test_offline_inventory_and_incident_hold(self):
        def native(*args):
            if args[0] == 'kubectl':
                return b'{"items":[{"kind":"Pod"}]}'
            return b'{"containers":[{"state":"CONTAINER_RUNNING"}]}'
        with patch.object(image, 'native',side_effect=native):
            with self.assertRaisesRegex(RuntimeError, 'missing recovery'):
                image.references()
            host.save(self.root/'inventory.json',[self.ref])
            self.assertIn(self.digest,image.references())
            host.save(self.root/'active.incident.json',dict(phase='attempted'))
            with self.assertRaisesRegex(RuntimeError,'incident'):
                image.references()


class BuildRetention(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.front = self.root/'frontend'
        self.front.mkdir()
        self.receipt = self.root/'receipts/core'
        self.receipt.parent.mkdir()
        host.save(self.root/'core-online.json', dict(core_receipt=str(self.receipt)))
        self.now = 100
        self.selected = None
        self.busy = set()
        for context in [patch.multiple(host, FRONT=self.front, RUNTIME=self.root, STATE=self.root),
                        patch.object(host, 'active', side_effect=lambda:self.selected),
                        patch.object(host, 'run', side_effect=lambda *cmd: self.revision
                                     if cmd[-1]=='main' else 'f'*40),
                        patch.object(host.time, 'time', side_effect=lambda:self.now),
                        patch.object(host, 'mounted_or_busy', side_effect=lambda d:d in self.busy)]:
            context.start()
            self.addCleanup(context.stop)

    def select(self, code):
        self.revision = code*40
        self.selected = root = build.artifact_path(self.revision, 'v22.0.0', self.front)
        if not root.exists():
            (root/'.next/static').mkdir(parents=True)
            for name in ('server.js','package.json','.next/BUILD_ID'):
                (root/name).write_text('fixture')
            host.save(root/build.MANIFEST, dict(schema_version=1, source_revision=self.revision,
                                              node_version='v22.0.0', files=build.inventory(root)))
        host.save(self.receipt, dict(security=dict(reviewed_revisions={
            'governance-operations-console': self.revision})))
        return root

    def history(self):
        unknown = self.select('e')
        old = self.select('a')
        host.frontend(True, 'first')
        previous = self.select('b')
        host.frontend(True, 'second')
        current = self.select('c')
        host.frontend(True, 'third')
        self.now += 4 * host.DAY
        return old, previous, current, unknown

    def test_completion_retains_current_actual_rollback_and_unproven_builds(self):
        old, previous, current, unknown = self.history()
        failed = self.front/'.building-abcdefgh'
        (failed/'source/node_modules').mkdir(parents=True)
        (failed/'diagnosed').write_text(failed.name)
        routes = old/'.next/server/route-cache'
        routes.mkdir(parents=True)
        (routes/'body.html').write_text('cached response')
        (routes/'extra.js').touch()
        self.assertEqual(host.frontend(False, 'fourth')['eligible'], [])
        (routes/'extra.js').unlink()
        self.assertEqual(host.frontend(False, 'fourth')['eligible'], [old.name])
        self.assertTrue(old.exists())
        self.assertEqual(host.frontend(True, 'fourth')['removed'], [old.name])
        self.assertFalse(old.exists())
        self.assertTrue(all(p.exists() for p in [previous, current, unknown, failed/'source/node_modules']))
        self.assertEqual(host.frontend(True, 'fourth')['removed'], [])

    def test_replacement_activity_rollback_recovery_and_changed_bytes(self):
        old, previous, current, unknown = self.history()
        self.busy.add(old)
        self.assertEqual(host.frontend(True, 'fourth')['removed'], [])
        self.busy.clear()
        incident = self.front/('.recovery-'+old.name+'.json')
        incident.touch()
        self.assertEqual(host.frontend(True, 'fifth')['removed'], [])
        incident.unlink()
        (old/'server.js').write_text('extra')
        self.assertEqual(host.frontend(True, 'sixth')['removed'], [])
        old.rename(self.root/'original')
        self.select('a')
        self.select('c')
        self.assertEqual(host.frontend(True, 'seventh')['removed'], [])
        self.select('b')
        self.assertIn(current.name, host.frontend(True, 'rollback')['retained'])
        self.assertTrue(old.exists() and previous.exists() and current.exists())

    def test_interrupted_removal_cannot_repeat_even_after_recreation(self):
        old, *_ = self.history()
        with patch.object(host.shutil, 'rmtree', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                host.frontend(True, 'fourth')
        with self.assertRaisesRegex(RuntimeError, 'inspection'):
            host.frontend(True, 'fourth')
        old.rename(self.root/'out-of-place')
        self.assertEqual(host.frontend(True, 'fourth')['removed'], [])
        self.select('a')
        self.select('c')
        self.assertEqual(host.frontend(True, 'fifth')['removed'], [])
        self.assertTrue(old.exists())


if __name__ == '__main__':
    unittest.main()
